// Confirmation for destructive or hard-to-reverse actions. CSP forbids inline handlers.
document.addEventListener("submit", function (event) {
  var form = event.target;
  var message = form.getAttribute("data-confirm");
  if (message && !window.confirm(message)) {
    event.preventDefault();
  }
});
