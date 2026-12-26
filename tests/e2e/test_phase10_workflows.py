"""V2 Phase 10 workflows through the browser (addendum §6.6; CSP-D-173, CSP-D-174, CSP-D-176, CSP-D-188).

The first two tests run against the CSP alone (fake CRM), locally, in CI and against a rehearsal. The last runs the
real Fake-CRM app as well (`crm_pair`) and follows a result from the respondent's form to the CRM's read-only pages.
"""
import re
import secrets
import time
from urllib.parse import urlparse

NAMED = "Named: responses show who answered"
SURVEY_TAB = "section.card:has(h2:text-is('Survey results'))"  # the CRM account page's Surveys tab
NOTICE = "Please do not include personal details such as health, payment or identity information."


def _body(page) -> str:
    return page.locator("body").inner_text()


def _named_survey(page) -> str:
    """The address of a published survey whose responses are named (so its results go to the CRM at once)."""
    page.goto("/surveys?status=published")
    hrefs = []
    for a in page.locator("a[href^='/surveys/srv_']").all():
        href = (a.get_attribute("href") or "").split("?")[0]
        if re.fullmatch(r"/surveys/srv_[A-Za-z0-9_]+", href) and href not in hrefs:
            hrefs.append(href)
    for href in hrefs:
        page.goto(href)
        if page.locator("a.btn", has_text="Send").count() and NAMED in _body(page):
            return href
    raise AssertionError(f"no published named survey this person can send ({page.url}): {_body(page)[:600]}")


def _sent(page, survey_href: str) -> int:
    page.goto(survey_href)
    m = re.search(r"Sent (\d+)", _body(page))
    return int(m.group(1)) if m else 0


def _contact_link(page, survey_href: str) -> tuple[str, str, str]:
    """Create a one-contact link on the first account with contacts. Returns (link path, account id, contact name)."""
    page.goto(f"{survey_href}/send")
    accounts = [o.get_attribute("value") for o in page.locator("#sl-pick option").all() if o.get_attribute("value")]
    for account in accounts[:15]:
        page.goto(f"{survey_href}/send?account={account}")
        if page.locator("#la-c option").count():
            break
    else:
        raise AssertionError("no account with contacts to send a link to")
    page.check("#la-contact")
    contact = page.locator("#la-c option").first.inner_text().split(" · ")[0].strip()
    page.locator(f"form[action='{survey_href}/send/link'] button[type=submit]").click()
    page.wait_for_load_state()
    link = page.locator("#the-link").input_value()
    return urlparse(link).path, account, contact


def _answer(browser, base_url: str, path: str, comment: str, ignore_https: bool = False) -> None:
    """Answer as the respondent, in a separate browser with no sign-in."""
    ctx = browser.new_context(base_url=base_url, ignore_https_errors=ignore_https)
    try:
        page = ctx.new_page()
        page.set_default_timeout(60_000)
        page.goto(path)
        assert NOTICE in _body(page)  # CSP-D-174: respondents are told not to include health information
        for q in page.locator(".survey-q").all():
            kind = q.get_attribute("data-kind")
            if kind == "rating":
                q.locator("input[type=radio]").last.check()
            elif kind in ("single", "multiple"):
                q.locator("input").first.check()
            else:
                q.locator("textarea").fill(comment)
        page.locator("form[data-survey-form] button[type=submit]").click()
        page.wait_for_load_state()
        assert page.locator("form[data-survey-form]").count() == 0, _body(page)[:500]
    finally:
        ctx.close()


def _deliver(page, survey_href: str, before: int, tries: int = 6) -> int:
    """Run the projection and delivery jobs (a rehearsal's worker may run them first) until a new result is sent."""
    for _ in range(tries):
        for job in ("survey_projection", "outbox"):
            page.goto("/integration-health")
            page.locator(f"form[action='/integration-health/jobs/{job}'] button").click()
            page.wait_for_load_state()
        now = _sent(page, survey_href)
        if now > before:
            return now
        time.sleep(5)
    raise AssertionError(f"no new result reached the CRM (sent stayed at {before})")


def test_a_contact_answers_and_the_result_reaches_the_crm(sign_in, browser, base_url):
    """CS Leader: send a one-contact link, the contact answers, and the survey page shows the result as sent."""
    page = sign_in("Elena Petrova")
    survey = _named_survey(page)
    before = _sent(page, survey)
    path, _account, _contact = _contact_link(page, survey)
    _answer(browser, base_url, path, f"E2E synthetic comment {secrets.token_hex(3)}",
            ignore_https=base_url.startswith("https://"))
    _deliver(page, survey, before)
    page.goto(survey)
    card = page.locator("section:has(#crm-sync-h)")
    assert "Results in the CRM" in card.inner_text()
    assert "Fully anonymous responses are never sent." in card.inner_text()
    assert "✓ Sent" in card.inner_text()  # status carries an icon and a word, not colour alone
    assert "Failed" not in card.inner_text()


def test_a_csm_sees_the_crm_status_but_cannot_run_or_retry_deliveries(sign_in):
    page = sign_in("Sam Patel")
    survey = _named_survey(page)
    page.goto(survey)
    assert page.locator("form[action*='/integration-health/outbox/']").count() == 0
    response = page.goto("/integration-health")
    assert response.status == 403


def test_survey_results_are_read_only_in_the_real_crm(sign_in, crm_sign_in, browser, crm_pair):
    """The whole path between the two apps: a named answer in the CSP, delivered over the contract, shown on the
    CRM account page with its contact to a VP of CX, without the contact to a CSM, and with nothing to change."""
    csp_url, crm_url = crm_pair
    lead = sign_in("Elena Petrova", at=csp_url)  # a CS Leader runs the jobs (this server's worker is off)
    for job in ("sync", "reconcile"):  # load contacts from the real CRM
        lead.goto("/integration-health")
        lead.locator(f"form[action='/integration-health/jobs/{job}'] button").click()
        lead.wait_for_load_state()
    page = sign_in("Sam Patel", at=csp_url)  # a CSM sends to an account of their own
    survey = _named_survey(page)
    before = _sent(lead, survey)
    path, account, contact = _contact_link(page, survey)
    comment = f"E2E synthetic comment {secrets.token_hex(3)}"
    _answer(browser, csp_url, path, comment)
    _deliver(lead, survey, before)

    vp = crm_sign_in(crm_url, "Elena Petrova")
    vp.goto(f"/accounts/{account}?tab=surveys")
    tab = vp.locator(SURVEY_TAB)
    assert "Managed by Fake CSP" in tab.inner_text()
    assert comment in tab.inner_text()
    assert contact in tab.inner_text()  # VP of CX may see the respondent (D-20)
    assert tab.locator("form, input, textarea, select, button").count() == 0  # nothing to change a result with

    csm = crm_sign_in(crm_url, "Sam Patel")
    csm.goto(f"/accounts/{account}?tab=surveys")
    tab = csm.locator(SURVEY_TAB)
    assert comment in tab.inner_text()  # anyone who sees the account sees results and free text
    assert contact not in tab.inner_text()  # never the respondent for a CSM
    assert tab.locator("form, input, textarea, select, button").count() == 0

    # the CRM's own API refuses changes to survey data for every role
    refused = csm.request.delete(f"/api/v1/accounts/{account}/survey-results")
    assert refused.status == 403
