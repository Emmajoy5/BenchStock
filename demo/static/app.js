/* Small behaviours that used to be inline onclick/onsubmit attributes. Kept in
   a file so the Content-Security-Policy can refuse every inline script that the
   server did not mark with its per-request nonce. */
(function () {
  "use strict";
  // <form data-confirm="Question?"> asks before submitting.
  document.addEventListener("submit", function (e) {
    var msg = e.target && e.target.getAttribute && e.target.getAttribute("data-confirm");
    if (msg && !window.confirm(msg)) { e.preventDefault(); }
  }, true);
  document.addEventListener("click", function (e) {
    var el = e.target.closest ? e.target.closest("[data-action]") : null;
    if (!el) { return; }
    var action = el.getAttribute("data-action");
    if (action === "print") { e.preventDefault(); window.print(); }
    else if (action === "back") { e.preventDefault(); window.history.back(); }
    else if (action === "show") {
      e.preventDefault();
      var target = document.getElementById(el.getAttribute("data-target"));
      if (target) { target.style.display = el.getAttribute("data-display") || "block"; }
    }
    else if (action === "copy") {
      e.preventDefault();
      var src = document.getElementById(el.getAttribute("data-target"));
      if (!src) { return; }
      src.select();
      var done = function () { el.textContent = "Copied"; };
      if (navigator.clipboard && window.isSecureContext) {
        navigator.clipboard.writeText(src.value).then(done, function () { document.execCommand("copy"); done(); });
      } else { document.execCommand("copy"); done(); }
    }
  });
  // <select data-autosubmit> submits its form when changed.
  document.addEventListener("change", function (e) {
    if (e.target && e.target.hasAttribute && e.target.hasAttribute("data-autosubmit") && e.target.form) {
      e.target.form.submit();
    }
  });
})();
