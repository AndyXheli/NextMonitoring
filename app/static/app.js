'use strict';
const $ = s => document.querySelector(s), main = $('#main');
// h(tag, props, ...children) builds elements; text always goes in as text, never HTML
function h(tag, props, ...kids) {
  const svg = ['svg', 'path', 'line', 'text', 'circle', 'rect'].includes(tag);
  const el = svg ? document.createElementNS('http://www.w3.org/2000/svg', tag) : document.createElement(tag);
  for (const [k, v] of Object.entries(props || {})) {
    if (v == null || v === false) continue;
    if (k.startsWith('on')) el.addEventListener(k.slice(2), v);
    else if (k === 'value') el.value = v;
    else if (k === 'c') el.style.setProperty('--c', v);
    else el.setAttribute(k, v === true ? '' : v);
  }
  el.append(...kids.flat(3).filter(x => x != null && x !== false));
  return el;
}
async function api(path, method = 'GET', data) {
  const r = await fetch('/api' + path, {method, headers: {'X-Monitor': '1', ...(data && {'Content-Type': 'application/json'})}, body: data && JSON.stringify(data)});
  const j = await r.json().catch(() => ({}));
  if (!r.ok) throw Error(j.error || `Request failed (HTTP ${r.status})`);
  return j;
}
let toastTimer;
function toast(t) { $('#toast').textContent = t; clearTimeout(toastTimer); toastTimer = setTimeout(() => $('#toast').textContent = '', 5000); }
const act = fn => async e => { const b = e.currentTarget; b.disabled = true; try { await fn(e); } catch (x) { toast(x.message); } finally { b.disabled = false; } };

const none = v => v == null;
const count = v => none(v) ? '–' : Math.round(v).toLocaleString();
const dec = v => none(v) ? '–' : v.toFixed(2);
const pct = v => none(v) ? '–' : Math.round(v) + '%';
const ms = v => none(v) ? '–' : Math.round(v).toLocaleString() + ' ms';
const uptime = v => none(v) ? '–' : v === 100 ? '100%' : (Math.floor(v * 100) / 100).toFixed(2) + '%';
function size(v, base = 1000, digits) {
  if (none(v)) return '–';
  const u = ['B', 'KB', 'MB', 'GB', 'TB', 'PB']; let i = 0;
  while (v >= base && i < 5) { v /= base; i++; }
  return (i && v % 1 ? v.toFixed(digits ?? (v < 10 ? 2 : v < 100 ? 1 : 0)) : Math.round(v)) + ' ' + u[i];
}
const ram = v => size(v, 1024);
const when = t => none(t) ? 'never' : new Date(t * 1000).toLocaleString([], {month: 'short', day: 'numeric', hour: '2-digit', minute: '2-digit'});
function ago(t) { const s = Date.now() / 1000 - t; return s < 90 ? 'just now' : s < 5400 ? Math.round(s / 60) + ' min ago' : s < 129600 ? Math.round(s / 3600) + ' h ago' : Math.round(s / 86400) + ' days ago'; }
function lasted(s) { const m = Math.floor(s / 60); return m < 1 ? 'under a minute' : m < 60 ? m + ' min' : m < 1440 ? `${Math.floor(m / 60)} h ${m % 60} min` : `${Math.floor(m / 1440)} d ${Math.floor(m % 1440 / 60)} h`; }

const store = {get: k => { try { return localStorage[k]; } catch { return null; } }, set: (k, v) => { try { localStorage[k] = v; } catch {} }};
let hours = +store.get('hours') || 24, current = +store.get('server') || 0, timer, visit = 0;
const tables = new Set();  // charts switched to table view

const STATE = {up: 'Online', down: 'Offline', maintenance: 'Maintenance mode', auth: 'Token rejected'};

/* ---------- charts ---------- */
function chart(title, s, defs, fmt, opt = {}) {
  let W = 560;
  const H = 190, L = 62, R = 10, T = 10, B = 24, n = s.t.length;
  const vals = defs.flatMap(d => s[d.k]).filter(v => !none(v));
  const box = h('section', {class: 'panel chart'});
  const toggle = h('button', {class: 'link', onclick: () => { tables.has(title) ? tables.delete(title) : tables.add(title); draw(); }});
  const body = h('div');
  box.append(h('div', {class: 'row between'}, h('h3', null, title), h('div', {class: 'row'},
    defs.length > 1 && h('div', {class: 'legend'}, defs.map((d, i) => h('span', {c: `var(--s${i + 1})`}, d.n))), vals.length > 0 && toggle)), body);
  const label = t => new Date(t * 1000).toLocaleString([], hours <= 48 ? {hour: '2-digit', minute: '2-digit'} : {month: 'short', day: 'numeric'});
  function draw() {
    toggle.textContent = tables.has(title) ? 'Chart' : 'Table';
    if (!vals.length) return body.replaceChildren(h('p', {class: 'muted', style: 'margin:12px 0'}, 'No data in this period.'));
    if (tables.has(title)) {
      const rows = s.t.map((t, i) => [t, i]).filter(([, i]) => defs.some(d => !none(s[d.k][i]))).reverse();
      return body.replaceChildren(h('div', {class: 'scroll', tabindex: 0}, h('table', null, h('tr', null, h('th', null, 'Time'), defs.map(d => h('th', null, d.n))),
        rows.map(([t, i]) => h('tr', null, h('td', null, when(t)), defs.map(d => h('td', null, fmt(s[d.k][i]))))))));
    }
    W = Math.max(240, body.clientWidth || W);
    let hi = Math.max(...vals), lo = opt.fit ? Math.min(...vals) : 0;
    if (opt.max) hi = opt.max; else if (hi === lo) { hi += 1; lo = Math.max(0, lo - 1); } else { const p = (hi - lo) * .1; hi += p; if (opt.fit) lo = Math.max(0, lo - p); }
    if (opt.int) hi = Math.max(4, 2 * Math.ceil(hi / 2));
    const X = i => L + (W - L - R) * i / Math.max(1, n - 1), Y = v => T + (H - T - B) * (1 - (v - lo) / (hi - lo));
    const svg = h('svg', {viewBox: `0 0 ${W} ${H}`, role: 'img', 'aria-label': `${title}, latest ${fmt([...s[defs[0].k]].reverse().find(v => !none(v)))}`});
    const ticks = [lo, (lo + hi) / 2, hi];
    let names = ticks.map(v => fmt(v));
    // more decimals until the axis labels differ
    for (let dg = 2; opt.size && dg < 6 && new Set(names).size < 3; dg++) names = ticks.map(v => size(v, 1000, dg));
    ticks.forEach((v, i) => svg.append(h('line', {x1: L, x2: W - R, y1: Y(v), y2: Y(v), stroke: 'var(--grid)'}), h('text', {x: L - 8, y: Y(v) + 4, 'text-anchor': 'end'}, names[i])));
    for (const [f, a] of [[0, 'start'], [.5, 'middle'], [1, 'end']]) svg.append(h('text', {x: L + (W - L - R) * f, y: H - 5, 'text-anchor': a}, label(s.t[Math.round((n - 1) * f)])));
    defs.forEach((d, j) => {
      let p = '', pen = false;
      s[d.k].forEach((v, i) => {
        if (none(v)) { pen = false; return; }
        const alone = !pen && none(s[d.k][i + 1]);
        p += `${pen ? 'L' : 'M'}${X(i).toFixed(1)} ${Y(v).toFixed(1)}${alone ? 'h.01' : ''}`; pen = true;
      });
      svg.append(h('path', {d: p, fill: 'none', stroke: `var(--s${j + 1})`, 'stroke-width': 2, 'stroke-linejoin': 'round', 'stroke-linecap': 'round'}));
    });
    const cross = h('line', {y1: T, y2: H - B, stroke: 'var(--muted)', visibility: 'hidden'}), dots = defs.map((d, j) => h('circle', {r: 4, fill: `var(--s${j + 1})`, stroke: 'var(--surface)', 'stroke-width': 2, visibility: 'hidden'}));
    const tip = h('div', {class: 'tip', hidden: true});
    svg.append(cross, ...dots);
    svg.addEventListener('pointermove', e => {
      const r = svg.getBoundingClientRect(), i = Math.max(0, Math.min(n - 1, Math.round(((e.clientX - r.left) / r.width * W - L) / (W - L - R) * (n - 1))));
      cross.setAttribute('x1', X(i)); cross.setAttribute('x2', X(i)); cross.setAttribute('visibility', 'visible');
      dots.forEach((c, j) => { const v = s[defs[j].k][i]; c.setAttribute('visibility', none(v) ? 'hidden' : 'visible'); if (!none(v)) { c.setAttribute('cx', X(i)); c.setAttribute('cy', Y(v)); } });
      tip.replaceChildren(h('div', null, when(s.t[i])), ...defs.map(d => h('div', null, (defs.length > 1 ? d.n + ': ' : '') + (none(s[d.k][i]) ? 'no data' : fmt(s[d.k][i])))));
      tip.hidden = false;
      const x = X(i) / W * r.width; tip.style.left = (x > r.width / 2 ? x - tip.offsetWidth + 6 : x + 30) + 'px';
    });
    svg.addEventListener('pointerleave', () => { tip.hidden = true; for (const x of [cross, ...dots]) x.setAttribute('visibility', 'hidden'); });
    body.replaceChildren(svg, tip);
  }
  draw();
  new ResizeObserver(() => { if (body.clientWidth && Math.abs(body.clientWidth - W) > 1 && !tables.has(title)) draw(); }).observe(body);
  return box;
}

/* ---------- pages ---------- */
function setAlertCount(list) { const n = list.filter(a => a.severity !== 'info').length, el = $('#alert-count'); el.hidden = !n; el.textContent = n; el.setAttribute('aria-label', `${n} open`); }
const kv = (title, rows) => h('section', {class: 'panel'}, h('h3', null, title), h('table', {class: 'kv'}, rows.filter(r => r[1] != null).map(([k, v]) => h('tr', null, h('th', {scope: 'row'}, k), h('td', null, v)))));
const sev = s => h('span', {class: 'sev'}, h('i', {class: 'dot ' + s}), s[0].toUpperCase() + s.slice(1));

async function overview(id) {
  const st = await api('/status');
  if (id !== visit) return;
  setAlertCount(st.alerts);
  if (!st.servers.length) return main.replaceChildren(h('h1', null, 'Connect your Nextcloud'), h('p', {class: 'muted', style: 'margin-top:6px'}, 'Statistics start collecting as soon as the first server is added.'), serverForm());
  const s = st.servers.find(x => x.id === current) || st.servers[0];
  current = s.id;
  const hist = await api(`/servers/${s.id}/history?hours=${hours}`);
  if (id !== visit) return;
  const d = hist.series, L = s.latest, I = s.info, U = s.updates, live = s.state === 'up';
  const pick = (k, v) => { store.set(k, v); go(); };
  const ver = I.version ? 'Nextcloud ' + I.version : '';
  const open = st.alerts.filter(a => a.server_id === s.id);
  const statusText = !s.state ? 'Waiting for the first poll' : live ? [STATE.up, ms(L.latency), ver].filter(Boolean).join(', ') : `${STATE[s.state]}. ${s.error || ''}`;
  const per = Math.ceil(d.t.length / 80), bars = [];  // each bar shows the worst state in its slice
  for (let i = 0; i < d.t.length; i += per) { const c = ['down', 'auth', 'maintenance', 'up'].find(k => d[k].slice(i, i + per).some(n => n > 0)); bars.push(h('i', {class: c || '', title: `${when(d.t[i])}: ${c ? STATE[c] : 'No data'}`})); }
  const fact = (k, v, sub) => h('div', null, h('span', {class: 'k'}, k), h('b', null, v), h('small', null, sub || '\u00a0'));
  const C = I.shares || {}, S = I.storage || {}, os = I.os, yes = v => none(v) ? 'Unknown' : v ? 'Yes' : 'No';
  const cache = v => !v || v === 'none' ? 'None' : v.split('\\').pop();
  const appList = U && Object.entries(U.apps);
  const activeRows = [['last5minutes', '5 minutes'], ['last1hour', 'Hour'], ['last24hours', '24 hours'], ['last7days', '7 days'], ['last1month', 'Month'], ['last3months', '3 months'], ['last6months', '6 months'], ['lastyear', 'Year']];
  main.replaceChildren(
    h('div', {class: 'row between'},
      h('div', {class: 'state'}, h('i', {class: 'dot ' + (s.state || '')}), h('div', null, h('h1', null, s.name), h('div', {class: live || !s.state ? 'muted' : 'danger'}, statusText))),
      h('div', {class: 'row'},
        st.servers.length > 1 && h('select', {'aria-label': 'Server', onchange: e => { current = +e.target.value; pick('server', current); }}, st.servers.map(x => h('option', {value: x.id, selected: x.id === s.id}, x.name + (x.state && x.state !== 'up' ? ` (${STATE[x.state].toLowerCase()})` : '')))),
        h('div', {class: 'seg', role: 'group', 'aria-label': 'Time range'}, [[24, '24 h'], [168, '7 d'], [720, '30 d'], [2160, '90 d'], [8760, '1 y']].map(([v, t]) => h('button', {'aria-pressed': String(v === hours), onclick: () => { hours = v; pick('hours', v); }}, t))),
        h('button', {onclick: act(async () => { await api(`/servers/${s.id}/poll`, 'POST'); go(); })}, 'Poll now'))),
    open.length > 0 && h('section', {class: 'panel', style: 'margin-top:18px'}, h('table', null, open.map(a => h('tr', null, h('td', {style: 'width:1%'}, sev(a.severity)), h('td', null, a.message), h('td', {class: 'muted', style: 'text-align:right'}, ago(a.opened)))))),
    h('div', {class: 'facts'},
      fact('Free disk space', size(L.free_bytes), hist.days_left ? `Full in about ${Math.round(hist.days_left)} days at this rate` : null),
      fact('Memory used', pct(L.mem_pct), I.mem_total && 'of ' + ram(I.mem_total)),
      fact('CPU load', dec(L.load1), I.cores && `on ${I.cores} cores`),
      fact('Active users', count(L.active5), `${count(L.active24h)} in 24 hours`),
      fact('Files', count(L.files), `${count(L.users)} accounts`),
      fact('Database', size(L.db_bytes), [I.db_type, I.db_version].filter(Boolean).join(' ').slice(0, 28))),
    h('section', {class: 'panel', style: 'margin-bottom:16px'}, h('div', {class: 'row between'}, h('h3', null, 'Availability'), h('span', null, uptime(hist.uptime) + ' uptime')), h('div', {class: 'strip', role: 'img', 'aria-label': `Uptime ${uptime(hist.uptime)}`}, bars), h('div', {class: 'row between muted', style: 'font-size:13px'}, h('span', null, when(d.t[0])), h('span', null, 'Now'))),
    h('div', {class: 'charts'},
      chart('Active users', d, [{k: 'active1h', n: 'Last hour'}, {k: 'active24h', n: 'Last 24 hours'}], v => none(v) ? '–' : String(+v.toFixed(1)), {int: true}),
      chart('CPU load', d, [{k: 'load1', n: '1 min'}, {k: 'load15', n: '15 min'}], dec),
      chart('Memory', d, [{k: 'mem_pct', n: 'Memory'}, {k: 'swap_pct', n: 'Swap'}], pct, {max: 100}),
      chart('Response time', d, [{k: 'latency', n: 'Response'}], ms),
      chart('Free disk space', d, [{k: 'free_bytes', n: 'Free'}], v => size(v), {fit: true, size: true}),
      chart('Files', d, [{k: 'files', n: 'Files'}], count, {fit: true}),
      chart('Database size', d, [{k: 'db_bytes', n: 'Size'}], v => size(v), {fit: true, size: true}),
      chart('Shares', d, [{k: 'shares', n: 'All'}, {k: 'link_shares', n: 'Public links'}], count, {int: true})),
    h('h2', null, 'Details'),
    h('div', {class: 'details'},
      kv('Updates', [['Nextcloud', U ? (U.core ? U.core + ' available' : 'Up to date') : 'Not checked yet'], ['Installed apps', U && count(U.installed)], ['App updates', U && (appList.length ? count(appList.length) : 'None')], ...(appList || []).map(([k, v]) => [k, v]), ['Checked', U && ago(s.updates_at)]]),
      kv('Users active in the last', activeRows.map(([k, n]) => [n, none((I.active || {})[k]) ? null : count(I.active[k])])),
      kv('Shares', [['All', count(C.num_shares)], ['With users', count(C.num_shares_user)], ['With groups', count(C.num_shares_groups)], ['Public links', count(C.num_shares_link)], ['Links without password', count(C.num_shares_link_no_password)], ['By email', none(C.num_shares_mail) ? null : count(C.num_shares_mail)], ['Talk rooms', none(C.num_shares_room) ? null : count(C.num_shares_room)], ['Federated, sent', count(C.num_fed_shares_sent)], ['Federated, received', count(C.num_fed_shares_received)]]),
      kv('Storage', [['Accounts', count(S.num_users)], ['Disabled accounts', none(S.num_disabled_users) ? null : count(S.num_disabled_users)], ['Home storages', count(S.num_storages_home)], ['Local storages', count(S.num_storages_local)], ['Other storages', count(S.num_storages_other)], ['App data', S.size_appdata_storage ? size(S.size_appdata_storage) : null]]),
      kv('PHP and web server', [['PHP', I.php], ['Web server', I.webserver], ['Memory limit', I.php_memory_limit ? ram(I.php_memory_limit) : null], ['Upload limit', I.php_upload_max ? ram(I.php_upload_max) : null], ['Max run time', I.php_max_execution ? I.php_max_execution + ' s' : null], ['FPM processes', I.fpm_total ? `${count(L.fpm_active)} active of ${count(I.fpm_total)}` : null], ['FPM limit reached', I.fpm_total ? count(I.fpm_max_reached) + ' times' : null], ['Debug mode', I.debug === 'yes' ? 'On' : 'Off']]),
      kv('Caches', [['Local', cache(I.cache_local)], ['Distributed', cache(I.cache_distributed)], ['File locking', cache(I.cache_locking)], ['OPcache hit rate', none(L.opcache_hit) ? null : L.opcache_hit.toFixed(1) + '%'], ['OPcache memory', none(L.opcache_pct) ? null : pct(L.opcache_pct)], ['APCu memory', none(L.apcu_pct) ? null : pct(L.apcu_pct)]]),
      os && os.state === 'ok' && kv('Operating system', [['System', os.name], ['Pending updates', count(os.updates?.total)], ['Security updates', none(os.updates?.security) ? 'Unknown' : count(os.updates.security)], ['Reboot needed', yes(os.rebootRequired)], ['Supported until', os.support?.ends], ['Failed services', none(os.failedUnits) ? 'Unknown' : count(os.failedUnits)]])),
    h('p', {class: 'muted', style: 'margin-top:20px'}, `Last poll ${when(s.last_poll)}. `, h('a', {href: `/api/servers/${s.id}/export.csv?hours=${hours}`}, 'Download this range as CSV')));
}

function serverForm(s, done) {
  const f = {name: h('input', {value: s?.name || '', placeholder: 'Home cloud', maxlength: 80}), url: h('input', {value: s?.url || '', placeholder: 'https://cloud.example.com', required: true, inputmode: 'url'}),
    token: h('input', {type: 'password', autocomplete: 'new-password', placeholder: s ? 'Unchanged' : ''}), tls: h('input', {type: 'checkbox', checked: !s || s.verify_tls})};
  const msg = h('p', {class: 'msg wide', role: 'status'}), data = () => ({name: f.name.value, url: f.url.value, token: f.token.value, verify_tls: f.tls.checked});
  const say = (t, bad) => { msg.textContent = t; msg.className = 'msg wide' + (bad ? ' bad' : ''); };
  const test = async () => { say('Connecting…'); return (await api('/servers/test' + (s ? '?id=' + s.id : ''), 'POST', data())).message; };
  const run = fn => async e => { e.preventDefault(); const bs = form.querySelectorAll('button'); bs.forEach(b => b.disabled = true); try { await fn(); } catch (x) { say(x.message, true); } bs.forEach(b => b.disabled = false); };
  const form = h('form', {class: 'panel form', style: 'margin:16px 0', onsubmit: run(async () => {
    if (!s) await test();
    const r = await api('/servers' + (s ? '/' + s.id : ''), s ? 'PUT' : 'POST', data());
    if (!s) { current = r.id; store.set('server', r.id); }
    toast('Saved'); done ? done() : setTimeout(go, 2500);
    if (!done) say('Connected. Loading the first statistics…');
  })},
    h('label', null, 'Name', f.name), h('label', null, 'Nextcloud address', f.url), h('label', null, 'Monitoring token', f.token),
    h('label', {class: 'wide'}, f.tls, 'Verify the TLS certificate', h('small', null, 'Turn this off only for a self-signed certificate on your own network.')),
    !s && h('div', {class: 'wide'}, h('p', {style: 'margin:0'}, 'Create a token on the Nextcloud server, then paste it above:'),
      h('pre', null, 'TOKEN=$(openssl rand -hex 32)\nsudo -u www-data php /var/www/nextcloud/occ config:app:set serverinfo token --value "$TOKEN"\necho "$TOKEN"')),
    msg, h('div', {class: 'row wide'}, h('button', {class: 'primary'}, s ? 'Save server' : 'Add server'), h('button', {type: 'button', onclick: run(async () => say(await test()))}, 'Test connection'), done && h('button', {type: 'button', onclick: done}, 'Cancel')));
  return form;
}

async function alertsPage(id) {
  const {alerts, undelivered} = await api('/alerts');
  if (id !== visit) return;
  setAlertCount(alerts.filter(a => !a.closed));
  const table = list => h('div', {class: 'panel scroll'}, h('table', null, h('tr', null, ['Severity', 'Server', 'What happened', 'Started', 'Lasted'].map(t => h('th', null, t))),
    list.map(a => h('tr', null, h('td', null, sev(a.severity)), h('td', null, a.server), h('td', null, a.message), h('td', null, when(a.opened)), h('td', null, lasted((a.closed || Date.now() / 1000) - a.opened))))));
  const open = alerts.filter(a => !a.closed), past = alerts.filter(a => a.closed);
  main.replaceChildren(h('h1', null, 'Alerts'),
    undelivered.length > 0 && [h('h2', null, 'Notifications not delivered'), h('div', {class: 'panel scroll'}, h('table', null, undelivered.map(u => h('tr', null, h('td', null, u.channel), h('td', null, u.subject), h('td', null, u.error), h('td', null, u.tries >= 6 ? 'Gave up' : 'Will retry')))))],
    h('h2', null, 'Open'), open.length ? table(open) : h('p', {class: 'muted'}, 'Nothing needs attention.'),
    h('h2', null, 'Resolved'), past.length ? table(past) : h('p', {class: 'muted'}, 'No past alerts.'));
}

async function reportsPage(id) {
  const [list, st] = await Promise.all([api('/reports'), api('/status')]);
  if (id !== visit) return;
  setAlertCount(st.alerts);
  const iso = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  const from = h('input', {type: 'date', value: iso(new Date(Date.now() - 6 * 864e5))}), to = h('input', {type: 'date', value: iso(new Date())});
  const srv = h('select', null, h('option', {value: ''}, 'All servers'), st.servers.map(s => h('option', {value: s.id}, s.name)));
  const q = () => `from=${from.value}&to=${to.value}`;
  main.replaceChildren(h('h1', null, 'Reports'), h('h2', null, 'Create a report'),
    h('div', {class: 'panel'}, h('div', {class: 'form'}, h('label', null, 'From', from), h('label', null, 'To', to), h('label', null, 'Server', srv)),
      h('div', {class: 'row', style: 'margin-top:16px'}, h('button', {class: 'primary', onclick: act(async () => { const r = await api(`/reports?${q()}${srv.value ? '&server=' + srv.value : ''}`, 'POST'); toast('Report created'); await reportsPage(id); $(`a[href="/reports/${r.id}"]`)?.focus(); })}, 'Create report'),
        h('button', {onclick: act(async () => { const s = srv.value || (st.servers.length === 1 && st.servers[0].id); if (!s) throw Error('Choose one server for the CSV'); if (from.value > to.value) throw Error('The start date must be before the end date'); location = `/api/servers/${s}/export.csv?${q()}`; })}, 'Download CSV'))),
    h('h2', null, 'Saved reports'),
    list.length ? h('div', {class: 'panel scroll'}, h('table', null, h('tr', null, ['Report', 'Type', 'Created', ''].map(t => h('th', null, t))), list.map(r => h('tr', null,
      h('td', null, h('a', {href: '/reports/' + r.id, target: '_blank'}, r.title)), h('td', null, r.kind[0].toUpperCase() + r.kind.slice(1)), h('td', null, when(r.created)),
      h('td', {style: 'text-align:right'}, h('a', {class: 'link', href: `/reports/${r.id}?download=1`}, 'Download'), h('button', {class: 'link danger', onclick: act(async () => { if (!confirm(`Delete “${r.title}”?`)) return; await api('/reports/' + r.id, 'DELETE'); await reportsPage(id); })}, 'Delete'))))))
      : h('p', {class: 'muted'}, 'No reports yet. Automatic reports appear here; choose how often in Settings.'));
}

async function settingsPage(id) {
  const [list, st] = await Promise.all([api('/settings'), api('/status')]);
  if (id !== visit) return;
  setAlertCount(st.alerts);
  const again = () => settingsPage(id), slot = h('div');
  const inputs = {}, clear = {}, groups = [...new Set(list.map(x => x.group))];
  const field = x => {
    inputs[x.key] = x.options ? h('select', null, x.options.map(o => h('option', {value: o, selected: o === x.value}, o)))
      : h('input', {type: x.type === 'secret' ? 'password' : ['int', 'num'].includes(x.type) ? 'number' : 'text', step: x.type === 'num' ? 'any' : null, autocomplete: x.type === 'secret' ? 'new-password' : 'off', value: x.value ?? '', placeholder: x.type === 'secret' && x.is_set ? 'Saved' : ''});
    const extra = x.type === 'secret' && x.is_set && h('small', null, clear[x.key] = h('input', {type: 'checkbox'}), 'Remove the saved value');
    return h('div', null, h('label', null, x.label, inputs[x.key], x.help && h('small', null, x.help)), extra && h('label', null, extra));
  };
  const save = async () => {
    const v = {};
    for (const x of list) { const val = inputs[x.key].value; if (x.type !== 'secret' || val) v[x.key] = val; else if (clear[x.key]?.checked) v[x.key] = ''; }
    await api('/settings', 'PUT', v);
  };
  const edit = s => slot.replaceChildren(serverForm(s, again));
  main.replaceChildren(h('h1', null, 'Settings'), h('h2', null, 'Servers'),
    st.servers.length > 0 && h('div', {class: 'panel scroll'}, h('table', null, st.servers.map(s => h('tr', null, h('td', null, h('strong', null, s.name), h('div', {class: 'muted'}, s.url)), h('td', null, STATE[s.state] || 'Waiting'),
      h('td', {style: 'text-align:right'}, h('button', {class: 'link', onclick: () => edit(s)}, 'Edit'), h('button', {class: 'link danger', onclick: act(async () => { if (!confirm(`Remove ${s.name} and all its collected history?`)) return; await api('/servers/' + s.id, 'DELETE'); await again(); })}, 'Remove')))))),
    slot, h('button', {style: 'margin-top:12px', onclick: () => edit(null)}, 'Add server'),
    h('form', {onsubmit: async e => { e.preventDefault(); try { await save(); toast('Settings saved'); await again(); } catch (x) { toast(x.message); } }},
      groups.map(g => [h('h2', null, g), h('div', {class: 'panel form'}, list.filter(x => x.group === g).map(field))]),
      h('div', {class: 'row', style: 'margin-top:20px'}, h('button', {class: 'primary'}, 'Save settings'),
        h('button', {type: 'button', onclick: act(async () => { await save(); toast((await api('/notify/test', 'POST')).message); })}, 'Save and send a test notification'))));
}

/* ---------- routing ---------- */
const pages = {'': overview, alerts: alertsPage, reports: reportsPage, settings: settingsPage};
async function go() {
  clearTimeout(timer);
  const id = ++visit, name = location.hash.replace(/^#\/?/, ''), page = pages[name] ? name : '';
  document.querySelectorAll('nav a').forEach(a => a.getAttribute('href') === '#/' + page ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'));
  try { await pages[page](id); } catch (e) { if (id === visit && !main.children.length) main.replaceChildren(h('p', null, `Could not load this page: ${e.message}`)); else toast(e.message); }
  // refresh the live views, but not while someone is hovering a chart or filling in a form
  const again = () => { if (id !== visit) return; if (document.hidden || main.querySelector('form') || $('.tip:not([hidden])') || main.contains(document.activeElement)) timer = setTimeout(again, 5000); else go(); };
  if (page === '' || page === 'alerts') timer = setTimeout(again, 60000);
}
addEventListener('hashchange', () => { main.replaceChildren(); go(); scrollTo(0, 0); });
go();
