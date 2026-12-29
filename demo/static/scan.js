// Scan page: send a photo as soon as it is taken, and read QR codes live from
// the camera where the browser can (BarcodeDetector). Elsewhere the photo and
// typed code still work.
(function () {
  "use strict";
  document.querySelectorAll("input[type=file][data-autosubmit]").forEach(function (input) {
    input.addEventListener("change", function () { if (input.files.length) input.form.submit(); });
  });
  var box = document.getElementById("live");
  if (!box || !("BarcodeDetector" in window) || !navigator.mediaDevices || !window.isSecureContext) return;
  box.hidden = false;
  var start = document.getElementById("live-start");
  var video = document.getElementById("live-video");
  var msg = document.getElementById("live-msg");
  var code = document.getElementById("s-code");
  start.addEventListener("click", function () {
    var detector;
    try { detector = new window.BarcodeDetector({ formats: ["qr_code"] }); }
    catch (e) { msg.textContent = "This browser can't read QR codes live. Take a photo instead."; return; }
    navigator.mediaDevices.getUserMedia({ video: { facingMode: "environment" } }).then(function (stream) {
      video.srcObject = stream;
      video.hidden = false;
      start.hidden = true;
      msg.textContent = "Point the camera at a label.";
      return video.play().then(function () {
        var busy = false;
        var timer = setInterval(function () {
          if (busy) return;
          busy = true;
          detector.detect(video).then(function (codes) {
            busy = false;
            if (codes.length && codes[0].rawValue) {
              clearInterval(timer);
              stream.getTracks().forEach(function (t) { t.stop(); });
              code.value = codes[0].rawValue;
              msg.textContent = "Read " + codes[0].rawValue;
              code.form.submit();
            }
          }).catch(function () { busy = false; });
        }, 300);
      });
    }).catch(function () {
      msg.textContent = "The camera could not be opened. Allow camera access, or take a photo instead.";
    });
  });
})();
