// Progressive enhancement only: mobile menu, keyboard dropdowns, duplicate-submit guard, destructive confirms.
(function () {
  var toggle = document.querySelector('.nav-toggle'), nav = document.getElementById('site-nav');
  if (toggle && nav) {
    toggle.addEventListener('click', function () {
      var open = nav.classList.toggle('open');
      toggle.setAttribute('aria-expanded', open ? 'true' : 'false');
    });
  }
  document.querySelectorAll('.nav li.has-sub > button').forEach(function (btn) {
    btn.addEventListener('click', function (e) {
      var li = btn.parentElement, open = li.classList.toggle('open');
      btn.setAttribute('aria-expanded', open ? 'true' : 'false');
      e.stopPropagation();
    });
  });
  document.addEventListener('keydown', function (e) {
    if (e.key === 'Escape') document.querySelectorAll('.nav li.open').forEach(function (li) {
      li.classList.remove('open');
      var b = li.querySelector(':scope > button'); if (b) { b.setAttribute('aria-expanded', 'false'); b.focus(); }
    });
  });
  document.addEventListener('click', function () {
    document.querySelectorAll('.nav li.has-sub.open').forEach(function (li) { li.classList.remove('open'); });
  });
  document.querySelectorAll('form').forEach(function (f) {
    f.addEventListener('submit', function (e) {
      var msg = f.getAttribute('data-confirm');
      if (msg && !window.confirm(msg)) { e.preventDefault(); return; }
      if (f.dataset.busy) { e.preventDefault(); return; }
      f.dataset.busy = '1';
      f.querySelectorAll('button[type=submit], input[type=submit]').forEach(function (b) { b.classList.add('busy'); b.setAttribute('aria-busy', 'true'); });
      setTimeout(function () { delete f.dataset.busy; f.querySelectorAll('.busy').forEach(function (b) { b.classList.remove('busy'); b.removeAttribute('aria-busy'); }); }, 8000);
    });
  });
  window.addEventListener('pageshow', function () {
    document.querySelectorAll('form').forEach(function (f) { delete f.dataset.busy; });
    document.querySelectorAll('.busy').forEach(function (b) { b.classList.remove('busy'); });
  });
})();
