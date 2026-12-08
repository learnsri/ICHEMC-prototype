// Staff check-in: camera scan, QR image decode and manual entry all POST to the same server validator.
(function () {
  var root = document.getElementById('checkin');
  if (!root) return;
  var csrf = document.querySelector('meta[name=csrf-token]').content;
  var out = document.getElementById('scan-result'), sel = document.getElementById('event_id'), scanner = null, busy = false;

  function show(res, httpOk) {
    out.className = 'result ' + res.status;
    out.textContent = '';
    var line = document.createElement('div');
    line.textContent = res.message || res.error || 'Unexpected response';
    out.appendChild(line);
    if (res.attendee) {
      var d = document.createElement('div');
      d.textContent = res.attendee + ' — ' + res.event + (res.at_display ? ' — first check-in ' + res.at_display : '');
      out.appendChild(d);
    }
  }
  function send(token) {
    if (busy) return Promise.resolve();
    busy = true;
    out.className = 'result'; out.textContent = 'Checking…';
    return fetch(root.dataset.url, {
      method: 'POST', credentials: 'same-origin',
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf, 'X-Requested-With': 'fetch' },
      body: JSON.stringify({ token: token, event_id: sel.value })
    }).then(function (r) { return r.json(); }).then(show)
      .catch(function () { show({ status: 'invalid', message: 'Network or server error. Nothing was recorded; try manual entry.' }); })
      .then(function () { setTimeout(function () { busy = false; }, 1500); });
  }
  function fail(msg) { show({ status: 'invalid', message: msg }); }
  function lib() { if (typeof Html5Qrcode === 'undefined') { fail('The scanner library did not load. Use manual entry.'); return false; } return true; }

  var start = document.getElementById('cam-start'), stop = document.getElementById('cam-stop');
  if (start) start.addEventListener('click', function () {
    if (!lib()) return;
    scanner = scanner || new Html5Qrcode('reader');
    scanner.start({ facingMode: 'environment' }, { fps: 8, qrbox: 220 }, function (text) { send(text); }, function () {})
      .then(function () { start.hidden = true; stop.hidden = false; })
      .catch(function (e) { fail('Camera unavailable or permission denied (' + (e && e.name ? e.name : 'error') + '). Upload a QR image or enter the code manually.'); });
  });
  if (stop) stop.addEventListener('click', function () {
    if (scanner) scanner.stop().then(function () { start.hidden = false; stop.hidden = true; }).catch(function () {});
  });
  var file = document.getElementById('qr-file');
  if (file) file.addEventListener('change', function () {
    if (!file.files.length || !lib()) return;
    scanner = scanner || new Html5Qrcode('reader');
    scanner.scanFile(file.files[0], false).then(function (text) { send(text); })
      .catch(function () { fail('No QR code could be read from that image. Try a sharper image or enter the code manually.'); });
    file.value = '';
  });
})();
