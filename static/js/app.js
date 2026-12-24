// Shows what is already booked on the chosen day while filling in the event form.
(function () {
  var input = document.querySelector('input[data-day-check]');
  var box = document.getElementById('day-check');
  if (!input || !box) return;
  var url = box.dataset.url;
  var exclude = box.dataset.exclude || '';
  var t = JSON.parse(document.getElementById('day-check-text').textContent);

  function render(data) {
    if (!data.ok) { box.innerHTML = ''; return; }
    var list = data.events.map(function (e) {
      return '<li>' + e.time + ' — ' + escapeHtml(e.title) + ' (' + escapeHtml(e.church) + ')</li>';
    }).join('');
    if (data.others && data.others.length) {
      list += data.others.map(function (e) { return '<li class="muted">' + (e.time ? e.time + ' — ' : '') + escapeHtml(e.title) + '</li>'; }).join('');
    }
    var exception = document.querySelector('.exception');
    if (exception) exception.hidden = !data.full;
    var cls = data.full ? 'error' : (data.count ? 'warning' : 'success');
    var head = data.blocked ? t.blocked + " " + escapeHtml(data.blocked) : data.full ? t.full : (data.count ? t.some.replace('{n}', data.count).replace('{limit}', data.limit) : t.free);
    box.innerHTML = '<div class="msg ' + cls + '"><strong>' + head + '</strong>' + (list ? '<ul>' + list + '</ul>' : '') + '</div>';
  }
  function escapeHtml(s) {
    return String(s).replace(/[&<>"']/g, function (c) {
      return { '&': '&amp;', '<': '&lt;', '>': '&gt;', '"': '&quot;', "'": '&#39;' }[c];
    });
  }
  function check() {
    if (!input.value) { box.innerHTML = ''; return; }
    fetch(url + '?date=' + encodeURIComponent(input.value) + '&exclude=' + exclude, { credentials: 'same-origin' })
      .then(function (r) { return r.json(); }).then(render).catch(function () { box.innerHTML = ''; });
  }
  input.addEventListener('change', check);
  check();
})();

// "Are you sure?" on buttons marked data-confirm.
document.addEventListener('submit', function (e) {
  var btn = e.submitter;
  var msg = (btn && btn.dataset.confirm) || e.target.dataset.confirm;
  if (msg && !window.confirm(msg)) e.preventDefault();
});

// Picking a kind of event fills in what it usually needs, without touching what the person already changed.
(function () {
  var data = document.getElementById('recipes');
  if (!data) return;
  var recipes = JSON.parse(data.textContent), touched = {};
  var all = function (name) { return [].slice.call(document.querySelectorAll('[name="' + name + '"]')); };
  document.addEventListener('change', function (e) {
    if (e.isTrusted && e.target.name) touched[e.target.name] = true;
    if (e.target.name === 'event_type') { needs(recipes[e.target.value]); ending(); }
    if (e.target.name === 'start_time') ending();
  });
  function needs(r) {
    if (!r) return;
    if (!touched.flyer_plan) all('flyer_plan').forEach(function (i) { i.checked = i.value === r.flyer; });
    if (!touched.needs_media && !touched.media_services) {
      all('needs_media')[0].checked = r.media.length > 0;
      all('media_services').forEach(function (i) { i.checked = r.media.indexOf(i.value) >= 0; });
    }
    if (!touched.needs_funds) all('needs_funds')[0].checked = r.funds;
  }
  function ending() {
    var picked = document.querySelector('[name="event_type"]:checked');
    var r = picked && recipes[picked.value], start = all('start_time')[0].value, end = all('end_time')[0];
    if (!r || !r.minutes || !start || touched.end_time) return;
    var m = Number(start.slice(0, 2)) * 60 + Number(start.slice(3, 5)) + r.minutes;
    if (m < 24 * 60) end.value = ('0' + Math.floor(m / 60)).slice(-2) + ':' + ('0' + m % 60).slice(-2);
  }
})();

// Boxes that only matter for one answer: <div data-when="needs_media"> or data-when="flyer_plan=design".
(function () {
  var boxes = document.querySelectorAll('[data-when]');
  function sync() {
    boxes.forEach(function (box) {
      var rule = box.dataset.when.split('=');
      var picked = document.querySelector('[name="' + rule[0] + '"]:checked');
      box.hidden = !picked || (rule.length > 1 && picked.value !== rule[1]);
    });
  }
  if (!boxes.length) return;
  document.addEventListener('change', sync);
  sync();
})();

// "Add another date" for events that repeat: a week after the last date, ready to change.
(function () {
  var btn = document.querySelector('[data-add-date]');
  if (!btn) return;
  var box = document.querySelector('#extra-dates .dates');
  btn.addEventListener('click', function () {
    var all = [document.getElementById('id_date')].concat([].slice.call(box.querySelectorAll('input')));
    var last = all.map(function (i) { return i.value; }).filter(Boolean).sort().pop();
    var input = document.createElement('input');
    input.type = 'date';
    input.name = 'extra_dates';
    input.setAttribute('aria-label', btn.textContent.trim());
    if (last) {
      var d = new Date(last + 'T12:00:00');
      d.setDate(d.getDate() + 7);
      input.value = d.toISOString().slice(0, 10);
    }
    box.appendChild(input);
    input.focus();
  });
})();

// The new-event form, one step at a time. Without JavaScript it is simply one long form.
(function () {
  var form = document.querySelector('form[data-wizard]');
  if (!form) return;
  var steps = [].slice.call(form.querySelectorAll('.step'));
  var bar = document.createElement('ol');
  bar.className = 'wizard-bar';
  steps.forEach(function (s, i) {
    var li = document.createElement('li');
    var b = document.createElement('button');
    b.type = 'button';
    b.textContent = s.dataset.title;
    b.addEventListener('click', function () { if (i <= now || ready(now)) show(i); });
    li.appendChild(b);
    bar.appendChild(li);
    var nav = document.createElement('div');
    nav.className = 'wizard-nav';
    if (i > 0) nav.appendChild(button(form.dataset.back, 'btn ghost', function () { show(i - 1); }));
    if (i < steps.length - 1) nav.appendChild(button(form.dataset.next, 'btn big', function () { if (ready(i)) show(i + 1); }));
    s.appendChild(nav);
  });
  form.insertBefore(bar, steps[0]);
  var now = 0;

  function button(text, cls, fn) {
    var b = document.createElement('button');
    b.type = 'button'; b.className = cls; b.textContent = text;
    b.addEventListener('click', fn);
    return b;
  }
  // Point at the first thing missing in this step.
  function ready(i) {
    var fields = [].slice.call(steps[i].querySelectorAll('input, select, textarea'));
    return fields.every(function (f) { return f.closest('[hidden]') || f.reportValidity(); });
  }
  function show(i) {
    now = i;
    steps.forEach(function (s, n) { s.hidden = n !== i; });
    var start = document.querySelector('[data-first-step]');
    if (start) start.hidden = i > 0;
    [].forEach.call(bar.children, function (li, n) {
      li.className = n === i ? 'now' : n < i ? 'done' : '';
    });
    bar.scrollIntoView({ block: 'nearest' });
  }
  // Enter goes to the next step instead of sending the event by accident.
  form.addEventListener('keydown', function (e) {
    if (e.key === 'Enter' && e.target.matches('input:not([type=checkbox]):not([type=radio]):not([type=file])')) {
      e.preventDefault();
      if (now < steps.length - 1 && ready(now)) show(now + 1);
    }
  });
  // The last buttons check every step, and open the one with something missing.
  form.addEventListener('submit', function (e) {
    for (var i = 0; i < steps.length; i++) {
      var bad = [].slice.call(steps[i].querySelectorAll('input, select, textarea')).some(function (f) {
        return !f.closest('[data-when][hidden]') && !f.checkValidity();
      });
      if (bad) { e.preventDefault(); show(i); ready(i); return; }
    }
  });
  var wrong = steps.findIndex(function (s) { return s.querySelector('.error'); });
  show(wrong >= 0 ? wrong : Number(form.dataset.start || 0));
})();


// Upcoming-events slideshow: arrows, dots, auto-advance (pauses while someone is touching it).
(function () {
  var box = document.querySelector('.upcoming');
  if (!box) return;
  var track = box.querySelector('.slides');
  var slides = track ? track.querySelectorAll('.slide') : [];
  var dots = box.querySelectorAll('.slide-dots button');
  var index = 0, paused = false;

  function go(i) {
    if (!slides.length) return;
    index = (i + slides.length) % slides.length;
    track.scrollTo({ left: slides[index].offsetLeft - track.offsetLeft, behavior: 'smooth' });
    mark();
  }
  function mark() {
    dots.forEach(function (d, i) { d.classList.toggle('on', i === index); });
  }
  if (slides.length > 1) {
    box.querySelector('.slide-prev').addEventListener('click', function () { go(index - 1); });
    box.querySelector('.slide-next').addEventListener('click', function () { go(index + 1); });
    dots.forEach(function (d, i) { d.addEventListener('click', function () { go(i); }); });
    track.addEventListener('scroll', function () {
      var i = Math.round(track.scrollLeft / track.clientWidth);
      if (i !== index) { index = i; mark(); }
    }, { passive: true });
    ['mouseenter', 'touchstart', 'focusin'].forEach(function (ev) {
      track.addEventListener(ev, function () { paused = true; }, { passive: true });
    });
    ['mouseleave', 'touchend', 'focusout'].forEach(function (ev) {
      track.addEventListener(ev, function () { setTimeout(function () { paused = false; }, 4000); }, { passive: true });
    });
    setInterval(function () { if (!paused && !document.hidden) go(index + 1); }, 7000);
    mark();
  }

  // Reload now and then so statuses and new events show up without pressing refresh.
  var seconds = parseInt(box.dataset.autorefresh || '0', 10);
  if (seconds > 0) {
    setInterval(function () {
      if (!document.hidden && !paused) window.location.reload();
    }, seconds * 1000);
  }
})();

// Let phones install the app and open it from the home screen.
if ('serviceWorker' in navigator && window.isSecureContext) {
  window.addEventListener('load', function () {
    navigator.serviceWorker.register('/sw.js', { scope: '/' }).catch(function () {});
  });
}

// "Copy link" buttons.
document.addEventListener('click', function (e) {
  var btn = e.target.closest('[data-copy]');
  if (!btn) return;
  var text = btn.dataset.copy;
  var done = function () {
    var old = btn.innerHTML;
    btn.textContent = btn.dataset.copied || '✓';
    setTimeout(function () { btn.innerHTML = old; }, 2000);
  };
  if (navigator.clipboard && window.isSecureContext) {
    navigator.clipboard.writeText(text).then(done, function () { window.prompt('', text); });
  } else {
    window.prompt('', text);
  }
});

// How many events are ticked on the "approve events" page.
(function () {
  var form = document.querySelector('[data-approve]');
  if (!form) return;
  var button = form.querySelector('.sticky-bar .btn'), out = form.querySelector('[data-count]');
  function count() {
    var n = form.querySelectorAll('[name=event]:checked').length;
    out.textContent = '(' + n + ')';
    button.disabled = !n;
    // A ticked event needs its baptizer (or "none available") before it can be approved.
    form.querySelectorAll('[data-needs-baptizer]').forEach(function (row) {
      var pick = row.querySelector('select');
      if (pick) pick.required = row.querySelector('[name=event]').checked;
    });
  }
  form.addEventListener('change', count);
  count();
})();

// The name box only shows for "Someone else".
document.querySelectorAll('[data-baptizer]').forEach(function (box) {
  var pick = box.querySelector('select'), other = box.querySelector('[data-other]');
  function show() {
    other.hidden = pick.value !== 'other';
    other.querySelector('input').required = !other.hidden;
  }
  pick.addEventListener('change', show);
  show();
});

// Cards a person can hide for good on this phone.
document.querySelectorAll('[data-dismiss]').forEach(function (card) {
  var key = 'hide-' + card.dataset.dismiss;
  try { if (localStorage.getItem(key)) card.hidden = true; } catch (e) { /* private window */ }
  card.querySelector('button').addEventListener('click', function () {
    card.hidden = true;
    try { localStorage.setItem(key, '1'); } catch (e) { /* private window */ }
  });
});

// Turning on the phone's notifications.
(function () {
  var box = document.getElementById('push');
  if (!box) return;
  var csrf = document.querySelector('[name=csrfmiddlewaretoken]').value;
  var iphone = /iphone|ipad|ipod/i.test(navigator.userAgent) || (navigator.platform === 'MacIntel' && navigator.maxTouchPoints > 1);
  var able = 'serviceWorker' in navigator && 'PushManager' in window && 'Notification' in window && window.isSecureContext;

  function show(state) {
    box.querySelectorAll('[data-state]').forEach(function (d) { d.hidden = d.dataset.state !== state; });
  }
  function key() {
    var raw = atob(box.dataset.key.replace(/-/g, '+').replace(/_/g, '/'));
    return Uint8Array.from(raw, function (c) { return c.charCodeAt(0); });
  }
  function save(sub) {
    return fetch(box.dataset.on, { method: 'POST', credentials: 'same-origin', body: JSON.stringify(sub),
      headers: { 'Content-Type': 'application/json', 'X-CSRFToken': csrf } }).then(function (r) { if (!r.ok) throw r; });
  }
  if (!able) { show(iphone ? 'iphone' : 'none'); return; }
  if (Notification.permission === 'denied') { show('blocked'); return; }
  navigator.serviceWorker.register('/sw.js', { scope: '/' }).then(function () { return navigator.serviceWorker.ready; })
    .then(function (reg) { return reg.pushManager.getSubscription(); })
    .then(function (sub) { if (sub) return save(sub).then(function () { show('on'); }); }).catch(function () {});

  box.querySelector('[data-push-on]').addEventListener('click', function () {
    Notification.requestPermission().then(function (answer) {
      if (answer !== 'granted') { show(answer === 'denied' ? 'blocked' : 'ask'); return; }
      return navigator.serviceWorker.ready.then(function (reg) {
        return reg.pushManager.subscribe({ userVisibleOnly: true, applicationServerKey: key() });
      }).then(save).then(function () { show('on'); });
    }).catch(function () { show('failed'); });
  });
  box.querySelector('[data-push-off]').addEventListener('click', function () {
    navigator.serviceWorker.ready.then(function (reg) { return reg.pushManager.getSubscription(); }).then(function (sub) {
      if (!sub) return;
      var body = new URLSearchParams({ endpoint: sub.endpoint });
      return fetch(box.dataset.off, { method: 'POST', credentials: 'same-origin', body: body, headers: { 'X-CSRFToken': csrf } })
        .then(function () { return sub.unsubscribe(); });
    }).then(function () { show('ask'); });
  });
})();


// File boxes: the browser's own button can't be translated or styled, so draw ours over it.
(function () {
  var t = document.body.dataset;
  [].forEach.call(document.querySelectorAll('input[type=file]'), function (input) {
    var box = document.createElement('div');
    var pick = document.createElement('span');
    var name = document.createElement('span');
    box.className = 'file';
    pick.className = 'file-pick';
    name.className = 'file-name';
    pick.textContent = input.multiple ? t.picks : t.pick;
    input.parentNode.insertBefore(box, input);
    box.appendChild(pick);
    box.appendChild(name);
    box.appendChild(input);
    function show() {
      var n = input.files.length;
      box.classList.toggle('chosen', n > 0);
      name.textContent = n === 0 ? t.nofile : n === 1 ? input.files[0].name : n + ' ' + t.files;
    }
    input.addEventListener('change', show);
    show();
  });
})();
