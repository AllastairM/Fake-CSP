"""V2 Phase 9 workflows through the browser (addendum §3.1, §4.1, §2.2; CSP-D-176), for a CS Leader (Elena
Petrova), a CS Manager (Erik Lund) and a CS Ops user (Tessa Wright)."""
import re
import secrets

import pytest

FULL = ("Elena Petrova", "Erik Lund", "Tessa Wright")


def _flash(page) -> str:
    return page.locator("body").inner_text()


@pytest.mark.parametrize("name", FULL)
def test_automation_from_template_test_activate_archive(sign_in, name):
    page = sign_in(name)
    page.goto("/automation")
    page.locator("form[action='/automation/from-template/weekly_at_risk_review'] button").click()
    page.wait_for_url(re.compile(r"/automation/aut_"))
    assert "Draft created from the template" in _flash(page)
    assert page.locator("#f-trig").input_value() == "schedule"
    # a test run on an account this person can see: nothing outbound is sent
    page.locator("form[action$='/test-run'] button").click()
    page.wait_for_url(re.compile(r"/automation/runs/aur_"))
    assert "Test run of" in page.locator("h1").inner_text()
    page.go_back()
    page.reload()
    page.locator("form[action$='/activate'] button").click()
    page.wait_for_load_state()
    assert "Automation active" in _flash(page)
    page.locator("form[action$='/duplicate'] button").click()
    page.wait_for_load_state()
    assert "Copied into a new draft" in _flash(page)
    page.locator("form[action$='/archive'] button").click()
    page.wait_for_load_state()
    assert "Automation archived" in _flash(page)
    assert page.locator("form[action$='/restore'] button").is_visible()


@pytest.mark.parametrize("name", FULL)
def test_automation_with_schedule_and_otherwise_branch_from_the_editor(sign_in, name):
    page = sign_in(name)
    page.goto("/automation/new")
    page.evaluate("document.querySelectorAll('details').forEach(d => { d.open = true; })")
    # a fresh name each run: automation names are unique, and a rehearsal keeps earlier runs' data (CSP-D-175)
    page.fill("#f-name", f"E2E otherwise {name} {secrets.token_hex(3)}")
    page.select_option("#f-trig", "schedule")
    page.select_option("#s-freq", "daily")
    page.fill("#s-hour", "6")
    page.select_option("select[name='c_field_1']", "health.status")
    page.select_option("select[name='c_op_1']", "eq")
    page.fill("input[name='c_value_1']", "At Risk")
    for side, message in (("a", "Review the at-risk plan"), ("e", "Healthy today")):
        page.select_option(f"#{side}_type_1", "send_notification")
        page.select_option(f"select[name='{side}_1_send_notification_recipients']", "account_csm")
        page.fill(f"#{side}_1_send_notification_message", message)
    page.locator("form[action='/automation'] button[type=submit]", has_text="Save").click()
    page.wait_for_url(re.compile(r"/automation/aut_"))
    assert "Automation saved as a draft" in _flash(page)
    assert page.locator("#e_type_1").input_value() == "send_notification"
    assert page.locator("#s-freq").input_value() == "daily"
    page.locator("form[action$='/activate'] button").click()
    page.wait_for_load_state()
    assert "Automation active" in _flash(page)
    assert "Otherwise:" in _flash(page)


@pytest.mark.parametrize("name", FULL)
def test_playbook_duplicate_test_publish_launch_unpublish(sign_in, name, base_url):
    page = sign_in(name)
    page.goto("/playbooks?view=library")
    page.locator("a[href^='/playbooks/templates/pbt_']").first.click()
    page.wait_for_url(re.compile(r"/playbooks/templates/pbt_"))
    page.locator("form[action$='/duplicate'] button").click()
    page.wait_for_load_state()
    assert "Copied as a new draft" in _flash(page)
    template_url = page.url.split("?")[0]
    page.locator("form[action$='/test'] button").click()
    page.wait_for_url(re.compile(r"/playbooks/executions/"))
    assert "A test:" in _flash(page)
    page.goto(template_url)
    page.locator("form[action$='/publish'] button").click()
    page.wait_for_load_state()
    assert "Published as version 1" in _flash(page)
    name_of = page.locator("h1").inner_text().split("\n")[0].strip()
    account = page.locator("#pt-acc option").first.get_attribute("value")
    page.goto(f"/accounts/{account}?tab=playbooks")
    page.select_option("#l-tpl", label=re.sub(r"\s+(Published|Draft).*$", "", name_of))
    page.locator("form[action$='/playbooks'] button", has_text="Launch").click()
    page.wait_for_url(re.compile(r"/playbooks/executions/"))
    assert "launched" in _flash(page)
    page.goto(template_url)
    page.locator("form[action$='/unpublish'] button").click()
    page.wait_for_load_state()
    assert "Unpublished" in _flash(page)


@pytest.mark.parametrize("name", ("Sam Patel",) + FULL)
def test_survey_pause_and_resume(sign_in, name):
    page = sign_in(name)
    page.goto("/surveys?status=published")
    page.locator("a[href^='/surveys/srv_']").first.click()
    page.wait_for_url(re.compile(r"/surveys/srv_"))
    page.locator("form[action$='/pause'] button", has_text="Pause").click()
    page.wait_for_load_state()
    assert "Survey paused" in _flash(page)
    assert "Paused" in page.locator("h1").inner_text()
    page.locator("form[action$='/pause'] button", has_text="Resume").click()
    page.wait_for_load_state()
    assert "Survey resumed" in _flash(page)


def test_a_csm_cannot_open_automation_editing(sign_in):
    page = sign_in("Sam Patel")
    response = page.goto("/automation/new")
    assert response.status == 403
    assert "Access denied" in page.locator("h1").inner_text()
