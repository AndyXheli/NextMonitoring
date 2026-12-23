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
let hours = +store.get('hours') || 24, current = +store.get('server') || 0, metric = store.get('metric') || 'users', asTable = false, timer, visit = 0;
const RANGES = [[24, '24 h'], [168, '7 d'], [720, '30 d'], [2160, '90 d'], [8760, '1 y']];
const root = document.documentElement;

const STATE = {up: 'Online', down: 'Offline', maintenance: 'Maintenance mode', auth: 'Token rejected'};

/* ---------- charts ---------- */
const LINES = ['#ffffff', '#9cc3ff'];
const METRICS = [
  {id: 'users', name: 'Active users', lines: [['active1h', 'Last hour'], ['active24h', 'Last 24 hours']], fmt: v => none(v) ? '–' : String(+v.toFixed(1)), int: true, now: L => count(L.active5), sub: () => 'in the last 5 minutes'},
  {id: 'cpu', name: 'CPU load', lines: [['load1', '1 minute'], ['load15', '15 minutes']], fmt: dec, now: L => dec(L.load1), sub: (L, I) => I.cores && `on ${I.cores} cores`},
  {id: 'memory', name: 'Memory', lines: [['mem_pct', 'Memory'], ['swap_pct', 'Swap']], fmt: pct, max: 100, now: L => pct(L.mem_pct), sub: (L, I) => I.mem_total && `of ${ram(I.mem_total)}`},
  {id: 'latency', name: 'Response time', lines: [['latency', 'Response time']], fmt: ms, now: L => ms(L.latency), sub: () => 'to answer the last poll'},
  {id: 'disk', name: 'Free disk space', lines: [['free_bytes', 'Free']], fmt: v => size(v), fit: true, size: true, now: L => size(L.free_bytes), sub: (L, I, H) => H.days_left ? `full in about ${Math.round(H.days_left)} days` : none(L.free_bytes) ? null : 'not shrinking'},
  {id: 'files', name: 'Files', lines: [['files', 'Files']], fmt: count, fit: true, now: L => count(L.files), sub: L => none(L.users) ? null : `in ${count(L.users)} accounts`},
  {id: 'database', name: 'Database', lines: [['db_bytes', 'Size']], fmt: v => size(v), fit: true, size: true, now: L => size(L.db_bytes), sub: (L, I) => [I.db_type, I.db_version].filter(Boolean).join(' ').slice(0, 24)},
  {id: 'shares', name: 'Shares', lines: [['shares', 'All'], ['link_shares', 'Public links']], fmt: count, int: true, now: L => count(L.shares), sub: L => none(L.link_shares) ? null : `${count(L.link_shares)} public links`},
];

// SVG path that breaks where there is no data
function trace(vals, X, Y) {
  let p = '', pen = false;
  vals.forEach((v, i) => {
    if (none(v)) { pen = false; return; }
    p += `${pen ? 'L' : 'M'}${X(i).toFixed(1)} ${Y(v).toFixed(1)}${!pen && none(vals[i + 1]) ? 'h.01' : ''}`; pen = true;
  });
  return p;
}
function spark(vals) {
  const ok = vals.filter(v => !none(v)), lo = Math.min(...ok), hi = Math.max(...ok);
  const svg = h('svg', {viewBox: '0 0 200 26', preserveAspectRatio: 'none', 'aria-hidden': 'true'});
  if (ok.length > 1) svg.append(h('path', {d: trace(vals, i => 200 * i / (vals.length - 1), v => hi === lo ? 13 : 24 - 22 * (v - lo) / (hi - lo)), fill: 'none', stroke: 'var(--s1)', 'stroke-width': 1.75, 'stroke-linejoin': 'round', 'vector-effect': 'non-scaling-stroke'}));
  return svg;
}
function plot(m, s) {
  const box = h('div', {class: 'plot'}), n = s.t.length, vals = m.lines.flatMap(([k]) => s[k]).filter(v => !none(v));
  const label = t => new Date(t * 1000).toLocaleString([], hours <= 48 ? {hour: '2-digit', minute: '2-digit'} : {month: 'short', day: 'numeric'});
  if (!vals.length) { box.append(h('p', {style: 'padding:60px 0'}, 'No data in this period yet.')); return box; }
  if (asTable) {
    const rows = s.t.map((t, i) => [t, i]).filter(([, i]) => m.lines.some(([k]) => !none(s[k][i]))).reverse();
    box.append(h('div', {class: 'scroll', tabindex: 0}, h('table', null, h('tr', null, h('th', null, 'Time'), m.lines.map(([, name]) => h('th', null, name))),
      rows.map(([t, i]) => h('tr', null, h('td', null, when(t)), m.lines.map(([k]) => h('td', null, m.fmt(s[k][i]))))))));
    return box;
  }
  let W = 0;
  function draw() {
    W = Math.max(260, box.clientWidth);
    const H = W < 600 ? 200 : 270, L = 66, R = 4, T = 10, B = 26;
    let hi = Math.max(...vals), lo = m.fit ? Math.min(...vals) : 0;
    if (m.max) hi = m.max; else if (hi === lo) { hi += 1; lo = Math.max(0, lo - 1); } else { const p = (hi - lo) * .1; hi += p; if (m.fit) lo = Math.max(0, lo - p); }
    if (m.int) hi = Math.max(4, 4 * Math.ceil(hi / 4));
    const X = i => L + (W - L - R) * i / Math.max(1, n - 1), Y = v => T + (H - T - B) * (1 - (v - lo) / (hi - lo));
    const ticks = [0, .25, .5, .75, 1].map(f => lo + (hi - lo) * f);
    let names = ticks.map(m.fmt);
    for (let dg = 2; m.size && dg < 6 && new Set(names).size < 5; dg++) names = ticks.map(v => size(v, 1000, dg)); // more decimals until labels differ
    const svg = h('svg', {viewBox: `0 0 ${W} ${H}`, height: H, role: 'img', 'aria-label': `${m.name}, latest ${m.fmt([...s[m.lines[0][0]]].reverse().find(v => !none(v)))}`});
    ticks.forEach((v, i) => svg.append(h('line', {x1: L, x2: W - R, y1: Y(v), y2: Y(v), stroke: '#fff', 'stroke-opacity': i ? .16 : .45}), h('text', {x: L - 10, y: Y(v) + 4, 'text-anchor': 'end'}, names[i])));
    const marks = W < 600 ? [0, .5, 1] : [0, .25, .5, .75, 1];
    marks.forEach(f => svg.append(h('text', {x: L + (W - L - R) * f, y: H - 5, 'text-anchor': f === 0 ? 'start' : f === 1 ? 'end' : 'middle'}, label(s.t[Math.round((n - 1) * f)]))));
    [...m.lines].reverse().forEach(([k], r) => svg.append(h('path', {d: trace(s[k], X, Y), fill: 'none', stroke: LINES[m.lines.length - 1 - r], 'stroke-width': 2.25, 'stroke-linejoin': 'round', 'stroke-linecap': 'round'})));
    const cross = h('line', {y1: T, y2: H - B, stroke: '#fff', visibility: 'hidden'});
    const dots = m.lines.map((_, j) => h('circle', {r: 4.5, fill: LINES[j], stroke: 'var(--frame)', 'stroke-width': 2, visibility: 'hidden'}));
    const tip = h('div', {class: 'tip', hidden: true});
    svg.append(cross, ...dots);
    svg.addEventListener('pointermove', e => {
      const x0 = e.clientX - svg.getBoundingClientRect().left, i = Math.max(0, Math.min(n - 1, Math.round((x0 - L) / (W - L - R) * (n - 1)))), x = X(i);
      cross.setAttribute('x1', x); cross.setAttribute('x2', x); cross.setAttribute('visibility', 'visible');
      dots.forEach((c, j) => { const v = s[m.lines[j][0]][i]; c.setAttribute('visibility', none(v) ? 'hidden' : 'visible'); if (!none(v)) { c.setAttribute('cx', x); c.setAttribute('cy', Y(v)); } });
      tip.replaceChildren(h('div', null, when(s.t[i])), ...m.lines.map(([k, name]) => h('div', null, (m.lines.length > 1 ? name + ': ' : ''), h('strong', null, none(s[k][i]) ? 'no data' : m.fmt(s[k][i])))));
      tip.hidden = false;
      tip.style.left = (x > W / 2 ? x - tip.offsetWidth - 12 : x + 12) + 'px';
    });
    svg.addEventListener('pointerleave', () => { tip.hidden = true; for (const x of [cross, ...dots]) x.setAttribute('visibility', 'hidden'); });
    box.replaceChildren(svg, tip);
  }
  new ResizeObserver(() => { if (box.clientWidth && Math.abs(box.clientWidth - W) > 1) draw(); }).observe(box);
  return box;
}

/* ---------- pages ---------- */
const kv = (title, rows) => h('section', null, h('h3', null, title), h('table', {class: 'kv'}, rows.filter(r => r[1] != null).map(([k, v]) => h('tr', null, h('th', {scope: 'row'}, k), h('td', null, v)))));
const sev = s => h('span', {class: 'sev'}, h('i', {class: 'dot ' + s}), s[0].toUpperCase() + s.slice(1));
const ranges = (list, pick) => h('div', {class: 'seg', role: 'group', 'aria-label': 'Time range'}, list.map(([v, t]) => h('button', {'aria-pressed': String(v === hours), onclick: () => { hours = v; store.set('hours', v); pick(); }}, t)));

// rail: server picker, alert count and the status colour
function frame(st) {
  const s = st.servers.find(x => x.id === current) || st.servers[0];
  current = s ? s.id : 0;
  root.dataset.state = s?.state || '';
  const badge = (el, n, what) => { el.hidden = !n; el.textContent = n; el.setAttribute('aria-label', `${n} ${what}`); };
  badge($('#alert-count'), st.alerts.filter(a => a.severity !== 'info').length, 'open');
  badge($('#finding-count'), st.findings.length, 'to review');
  $('#servers').hidden = st.servers.length < 2;
  if (st.servers.length > 1) $('#servers').replaceChildren(h('select', {'aria-label': 'Server', onchange: e => { current = +e.target.value; store.set('server', current); for (const t of ['activity', 'logs']) filter[t].q = ''; go(); }},
    st.servers.map(x => h('option', {value: x.id, selected: x.id === current}, x.name + (x.state && x.state !== 'up' ? ` (${STATE[x.state].toLowerCase()})` : '')))));
  return s;
}

async function overview(id) {
  const st = await api('/status');
  if (id !== visit) return;
  const s = frame(st);
  if (!s) return main.replaceChildren(h('div', {class: 'page'}, h('h1', null, 'Connect your Nextcloud'), h('p', {class: 'muted', style: 'margin-top:8px'}, 'Statistics start collecting as soon as the first server is added.'), serverForm()));
  const [hist, recent] = await Promise.all([api(`/servers/${s.id}/history?hours=${hours}`), s.logs ? api(`/servers/${s.id}/logs?hours=24&tab=activity`) : null]);
  if (id !== visit) return;
  const d = hist.series, L = s.latest, I = s.info, U = s.updates, open = [...st.findings.filter(f => f.server_id === s.id).map(f => ({severity: f.severity, opened: f.ts, message: h('span', null, h('a', {href: '#/security'}, f.title), ` ${f.user || f.ip || ''}`)})), ...st.alerts.filter(a => a.server_id === s.id)];
  const m = METRICS.find(x => x.id === metric) || METRICS[0];
  const lasting = s.since ? ` for ${lasted(Date.now() / 1000 - s.since)}` : '';
  const line = !s.state ? 'Waiting for the first poll' : s.state === 'up' ? `Online${lasting}. Nextcloud ${I.version}` : `${STATE[s.state]}${lasting}. ${s.state === 'maintenance' ? '' : s.error || ''}`;
  const per = Math.ceil(d.t.length / 80), bars = [];  // each bar shows the worst state in its slice
  for (let i = 0; i < d.t.length; i += per) { const c = ['down', 'auth', 'maintenance', 'up'].find(k => d[k].slice(i, i + per).some(n => n > 0)); bars.push(h('i', {class: c || '', title: `${when(d.t[i])}: ${c ? STATE[c] : 'No data'}`})); }
  const redraw = () => { const y = scrollY; build(); scrollTo(0, y); };
  const hero = m => h('header', {class: 'hero'},
    h('div', {class: 'row between top'}, h('div', null, h('h1', null, s.name), h('div', {class: 'sub'}, line)),
      h('div', {class: 'row'}, ranges(RANGES, go), h('button', {class: 'ghost', onclick: act(async () => { await api(`/servers/${s.id}/poll`, 'POST'); go(); })}, 'Poll now'))),
    h('div', {class: 'row between', style: 'margin-top:26px'}, h('h2', {style: 'margin:0'}, m.name), h('div', {class: 'row'},
      m.lines.length > 1 && h('div', {class: 'legend'}, m.lines.map(([, name], i) => h('span', {c: LINES[i]}, name))),
      h('button', {class: 'link', onclick: () => { asTable = !asTable; redraw(); $('.hero .link').focus(); }}, asTable ? 'Show chart' : 'Show table'))),
    plot(m, d),
    h('div', {class: 'strip', role: 'img', 'aria-label': `Uptime ${uptime(hist.uptime)}`}, bars),
    h('div', {class: 'under'}, h('span', null, `${uptime(hist.uptime)} uptime since ${when(d.t[0])}`), h('a', {href: `/api/servers/${s.id}/export.csv?hours=${hours}`, style: 'color:#fff'}, 'Download CSV')));
  const C = I.shares || {}, S = I.storage || {}, os = I.os, yes = v => none(v) ? 'Unknown' : v ? 'Yes' : 'No';
  const cache = v => !v || v === 'none' ? 'None' : v.split('\\').pop(), opt = v => none(v) ? null : count(v);
  const appList = U && Object.entries(U.apps);
  const active = [['last5minutes', '5 minutes'], ['last1hour', 'Hour'], ['last24hours', '24 hours'], ['last7days', '7 days'], ['last1month', 'Month'], ['last3months', '3 months'], ['last6months', '6 months'], ['lastyear', 'Year']];
  function build() {
    const m = METRICS.find(x => x.id === metric) || METRICS[0];
    main.replaceChildren(hero(m),
      h('div', {class: 'metrics', role: 'group', 'aria-label': 'Choose what the chart shows'}, METRICS.map(x => h('button', {'aria-pressed': String(x === m), 'data-m': x.id, onclick: () => { metric = x.id; store.set('metric', x.id); redraw(); $(`[data-m=${x.id}]`).focus({preventScroll: true}); }},
        h('span', {class: 'name'}, x.name), h('b', null, x.now(L)), h('span', null, x.sub(L, I, hist) || '\u00a0'), spark(d[x.lines[0][0]])))),
      h('div', {class: 'split'},
        h('section', null, h('h2', null, 'Needs attention'), open.length ? h('ul', {class: 'list'}, open.map(a => h('li', null, sev(a.severity), h('span', null, a.message), h('time', null, ago(a.opened))))) : h('p', {class: 'muted'}, 'Nothing right now.')),
        h('section', null, h('div', {class: 'row between'}, h('h2', null, 'Recent activity'), recent && h('a', {href: '#/activity', style: 'margin-top:26px'}, 'All activity')),
          recent ? recent.entries.length ? h('ul', {class: 'list'}, recent.entries.slice(0, 6).map(e => h('li', null, h('strong', {class: e.action.startsWith('Failed') ? 'danger' : null}, e.action), h('span', {class: 'ell'}, [e.user, e.target].filter(Boolean).join(': ') || e.ip || ''), h('time', null, [e.ip, ago(e.ts)].filter(Boolean).join(', '))))) : h('p', {class: 'muted'}, 'No entries in the last 24 hours.')
            : h('p', {class: 'muted'}, 'See who signs in and which files are opened. ', h('a', {href: '#/activity'}, 'Connect the Nextcloud logs')))),
      ...(I.version ? [h('h2', null, 'Server details'),
      h('div', {class: 'specs'},
        kv('Updates', [['Nextcloud', U ? (U.core ? U.core + ' available' : 'Up to date') : 'Not checked yet'], ['Installed apps', U && count(U.installed)], ['App updates', U && (appList.length ? count(appList.length) : 'None')], ...(appList || []), ['Checked', U && ago(s.updates_at)]]),
        kv('Users active in the last', active.map(([k, n]) => [n, opt((I.active || {})[k])])),
        kv('Sharing', [['All shares', count(C.num_shares)], ['With users', count(C.num_shares_user)], ['With groups', count(C.num_shares_groups)], ['Public links', count(C.num_shares_link)], ['Links without password', count(C.num_shares_link_no_password)], ['By email', opt(C.num_shares_mail)], ['Talk rooms', opt(C.num_shares_room)], ['Federated, sent', count(C.num_fed_shares_sent)], ['Federated, received', count(C.num_fed_shares_received)]]),
        kv('Storage', [['Accounts', count(S.num_users)], ['Disabled accounts', opt(S.num_disabled_users)], ['Home storages', count(S.num_storages_home)], ['Local storages', count(S.num_storages_local)], ['Other storages', count(S.num_storages_other)], ['App data', S.size_appdata_storage ? size(S.size_appdata_storage) : null]]),
        kv('PHP and web server', [['PHP', I.php], ['Web server', I.webserver], ['Memory limit', I.php_memory_limit ? ram(I.php_memory_limit) : null], ['Upload limit', I.php_upload_max ? ram(I.php_upload_max) : null], ['Max run time', I.php_max_execution ? I.php_max_execution + ' s' : null], ['FPM processes', I.fpm_total ? `${count(L.fpm_active)} active of ${count(I.fpm_total)}` : null], ['FPM limit reached', I.fpm_total ? count(I.fpm_max_reached) + ' times' : null], ['Debug mode', I.debug === 'yes' ? 'On' : 'Off']]),
        kv('Caches', [['Local', cache(I.cache_local)], ['Distributed', cache(I.cache_distributed)], ['File locking', cache(I.cache_locking)], ['OPcache hit rate', none(L.opcache_hit) ? null : L.opcache_hit.toFixed(1) + '%'], ['OPcache memory', none(L.opcache_pct) ? null : pct(L.opcache_pct)], ['APCu memory', none(L.apcu_pct) ? null : pct(L.apcu_pct)]]),
        os && os.state === 'ok' && kv('Operating system', [['System', os.name], ['Pending updates', count(os.updates?.total)], ['Security updates', none(os.updates?.security) ? 'Unknown' : count(os.updates.security)], ['Reboot needed', yes(os.rebootRequired)], ['Supported until', os.support?.ends], ['Failed services', none(os.failedUnits) ? 'Unknown' : count(os.failedUnits)]])),
      ] : []), h('p', {class: 'muted'}, `Last poll ${when(s.last_poll)}.`));
  }
  build();
}

/* ---------- logs ---------- */
// Activity is what people did (audit log). Logs is what Nextcloud and the web server reported.
const TABS = {
  activity: {title: 'Activity', about: 'See who signs in, which files are opened and changed, and what is shared.', chips: {'': 'Everything', signin: 'Sign-ins', failed: 'Failed sign-ins', file: 'Files', preview: 'Photo previews', share: 'Sharing', admin: 'Admin'}},
  logs: {title: 'Logs', about: 'See errors and warnings from Nextcloud, and web requests if you add your web server’s access log.', chips: {'': 'Everything', error: 'Errors', warning: 'Warnings and errors', web: 'Web requests'}},
};
const CHIP = {signin: 'kind=signin', failed: 'failed=1', file: 'kind=file', preview: 'kind=preview', share: 'kind=share', admin: 'kind=admin', error: 'level=3', warning: 'level=2', web: 'kind=web'};
const filter = {activity: {chip: '', q: ''}, logs: {chip: '', q: ''}};
const sh = v => `'${v.replaceAll("'", "'\\''")}'`;

async function connectLogs(s) {
  const {key} = await api(`/servers/${s.id}/log-key`, 'POST');
  const url = h('input', {value: location.origin, 'aria-label': 'Address of NextMonitoring'}), web = h('input', {placeholder: '/var/log/apache2/access.log', 'aria-label': 'Web server access log'}), pre = h('pre', {tabindex: 0});
  const show = () => pre.textContent = `curl -fsSL https://raw.githubusercontent.com/AndyXheli/NextMonitoring/main/agent/install.sh | sudo sh -s -- \\\n  --url ${sh(url.value.trim())} \\\n  --key ${sh(key)} \\\n  --enable-audit` + (web.value.trim() ? ` \\\n  --web-log ${sh(web.value.trim())}` : '');
  url.oninput = web.oninput = show; show();
  return h('div', {class: 'panel', style: 'margin-top:20px'}, h('div', {class: 'form'},
    h('label', null, 'NextMonitoring address', url, h('small', null, 'As seen from the Nextcloud server.')),
    h('label', null, 'Web server access log (optional)', web, h('small', null, 'Adds every web request. Busy sites produce a lot of these.'))),
    h('h3', {style: 'margin-top:22px'}, 'Run this on the Nextcloud server'), pre,
    h('div', {class: 'row'}, h('button', {class: 'primary', onclick: act(async () => { try { await navigator.clipboard.writeText(pre.textContent); toast('Command copied'); } catch { getSelection().selectAllChildren(pre); toast('Selected. Press Ctrl+C or Cmd+C to copy'); } })}, 'Copy command'), h('button', {onclick: go}, 'I ran it')),
    h('p', {class: 'muted', style: 'margin:14px 0 0'}, 'The key is shown only this once. The command installs a small read-only service and turns on Nextcloud’s audit log. If Nextcloud is not in /var/www/nextcloud, add --nextcloud and its folder.'));
}

// Shared by the pages that need the forwarder. True when it still has to be connected.
function needsForwarder(s, title, about) {
  if (!s) { main.replaceChildren(h('div', {class: 'page'}, title, h('p', null, h('a', {href: '#/'}, 'Add a server first')))); return true; }
  if (s.logs && s.agent_seen) return false;
  const box = h('div');
  main.replaceChildren(h('div', {class: 'page'}, title, h('p', {style: 'margin-top:10px'}, about + ' Nextcloud keeps this in log files that its monitoring API does not offer, so a small service on the Nextcloud server sends them here.'),
    s.logs && h('p', {class: 'muted'}, `Waiting for the first contact from ${s.name}. If the command is lost, create a new one; the old key then stops working.`),
    h('button', {class: s.logs ? null : 'primary', onclick: act(async () => box.replaceChildren(await connectLogs(s)))}, s.logs ? 'Create a new command' : 'Connect logs'), box));
  return true;
}
function forwarderNotes(s) {
  const quiet = Date.now() / 1000 - s.agent_seen > 1200, gone = Object.entries(s.agent_files).filter(([, ok]) => !ok).map(([p]) => p);
  return [quiet && h('p', {class: 'danger', style: 'margin-top:10px'}, `Nothing heard from the log forwarder since ${when(s.agent_seen)}. On the Nextcloud server, check: systemctl status nextmonitoring-agent`),
    gone.length > 0 && h('p', {class: 'danger', style: 'margin-top:10px'}, `Not found yet: ${gone.join(' and ')}. Nextcloud creates a log file with its first entry.`)].filter(Boolean);
}
const jump = (tab, q) => { filter[tab] = {chip: '', q}; location.hash = '#/' + tab; };

const entriesPage = tab => async id => {
  const st = await api('/status');
  if (id !== visit) return;
  const T = TABS[tab], f = filter[tab], s = frame(st), title = h('h1', null, T.title);
  if (needsForwarder(s, title, T.about)) return;
  const qs = () => `hours=${hours}&tab=${tab}&q=${encodeURIComponent(f.q)}&${CHIP[f.chip] || ''}`;
  const list = h('div'), top = h('div'), bars = h('div'), more = h('button', {style: 'margin-top:18px'}, 'Load older entries'), csv = h('a', {class: 'button'}, 'Download CSV');
  let last, day, seq = 0;
  const entry = e => {
    const bad = e.action.startsWith('Failed') || (['system', 'web'].includes(e.kind) && e.level >= 3), rows = [['User', e.user], ['Address', e.ip && [e.ip, e.place].filter(Boolean).join(', ')], ['Request', e.detail], ['Device', e.device], ['Full client name', e.agent], ['Message', e.target]].filter(r => r[1]);
    return h('details', {class: 'log'}, h('summary', null, h('time', null, new Date(e.ts * 1000).toLocaleTimeString([], {hour: '2-digit', minute: '2-digit', second: '2-digit', hour12: false})), h('span', {class: 'act ell' + (bad ? ' bad' : '')}, e.action), h('span', {class: 'who'}, e.user || '', e.device && h('span', {class: 'place'}, e.device)), h('span', {class: 'what ell'}, e.target || h('span', {class: 'narrow'}, e.user || '')), h('span', {class: 'ip'}, e.ip || '', e.place && h('span', {class: 'place'}, e.place))),
      h('dl', null, rows.map(([k, v]) => [h('dt', null, k), h('dd', null, v)])));
  };
  const add = entries => { for (const e of entries) {
    const dd = new Date(e.ts * 1000).toLocaleDateString([], {weekday: 'long', month: 'long', day: 'numeric'});
    if (dd !== day) list.append(h('div', {class: 'day', role: 'heading', 'aria-level': 2}, day = dd));
    list.append(entry(e)); last = e;
  } };
  const tops = (name, items, empty) => h('section', null, h('h3', null, name), items.length ? h('table', {class: 'kv'}, items.map(i => h('tr', null, h('th', null, h('button', {class: 'link wrap', onclick: () => { search.value = f.q = i.name.slice(0, 200); load().catch(x => toast(x.message)); }}, i.name), i.place && h('span', {class: 'muted'}, ' ' + i.place)), h('td', null, count(i.n))))) : h('p', {class: 'muted', style: 'margin-top:6px'}, empty));
  // Each address opens to show the files used from it
  let all = false; const opened = new Set();
  function addressTable(items) {
    const box = h('section', {style: 'margin-top:26px'});
    const draw = () => box.replaceChildren(h('h3', null, 'Addresses and their files'),
      items.length ? h('div', null, (all ? items : items.slice(0, 8)).map(row)) : h('p', {class: 'muted', style: 'margin-top:6px'}, 'No addresses in this period.'),
      items.length > 8 ? h('button', {class: 'link', style: 'padding-left:0;margin-top:8px', onclick: () => { all = !all; draw(); }}, all ? 'Show fewer' : `Show all ${count(items.length)} addresses`) : '');
    const row = a => {
      const inside = h('div', {class: 'files'});
      const fill = async () => {
        if (inside.children.length) return;
        inside.append(h('p', {class: 'muted'}, 'Loading…'));
        try {
          const get = kind => api(`/servers/${s.id}/logs?hours=${hours}&tab=activity&kind=${kind}&ip=${encodeURIComponent(a.ip)}`);
          const [files, previews] = await Promise.all([get('file'), a.previews ? get('preview') : {entries: []}]);  // opened files first
          const r = {entries: [...files.entries, ...previews.entries], more: files.more || previews.more};
          inside.replaceChildren(r.entries.length ? h('div', {class: 'scroll'}, h('table', null, h('tr', null, ['When', 'User', 'Action', 'File', 'Device'].map(t => h('th', null, t))), r.entries.map(e => h('tr', null, h('td', {class: 'nowrap'}, when(e.ts)), h('td', null, e.user || ''), h('td', {class: 'nowrap'}, e.action), h('td', {class: 'path'}, e.target), h('td', null, e.device || '')))))
            : h('p', {class: 'muted'}, 'No files opened or changed from this address in this period.'),
            h('div', {class: 'row'}, r.more && h('span', {class: 'muted'}, 'Showing the latest 100 of each kind.'), h('button', {class: 'link', style: 'padding-left:0', onclick: () => { search.value = f.q = a.ip; load().then(() => segs.scrollIntoView({block: 'start'})).catch(x => toast(x.message)); }}, 'Show everything from this address')));
        } catch (x) { inside.replaceChildren(h('p', {class: 'danger'}, x.message)); }
      };
      const d = h('details', {class: 'addr', open: opened.has(a.ip), ontoggle: () => { if (d.open) { opened.add(a.ip); fill(); } else opened.delete(a.ip); }},
        h('summary', null, h('span', null, h('strong', null, a.ip), h('span', {class: 'place'}, a.place || 'Unknown place')), h('span', {class: 'who2'}, a.users.join(', ') || h('span', {class: 'muted'}, 'nobody signed in'), h('span', {class: 'place'}, a.devices.join(', '))),
          h('span', null, h('strong', null, count(a.files)), a.files === 1 ? ' file event' : ' file events', a.previews > 0 && h('span', {class: 'place'}, `${count(a.previews)} photo previews`)), h('span', {class: a.failed ? 'danger' : 'muted'}, `${count(a.signins)} ${a.signins === 1 ? 'sign-in' : 'sign-ins'}, ${count(a.failed)} failed`), h('time', null, ago(a.last))), inside);
      return d;
    };
    draw();
    return box;
  }
  function noAudit() {
    const log = Object.keys(s.agent_files).find(p => p.includes('audit')) || '/var/www/nextcloud/data/audit.log';
    return h('div', {class: 'panel', style: 'margin-top:20px'}, h('h3', null, 'Nextcloud is not sending its audit log yet'), h('p', {style: 'margin-top:6px'}, 'Addresses, users and files come from that log. Turn it on by running this on the Nextcloud server, then open any file in Nextcloud:'),
      h('pre', null, `cd /var/www/nextcloud\nsudo -u www-data php occ app:enable admin_audit\nsudo -u www-data php occ config:system:set log.condition apps 0 --value=admin_audit\nsudo tail -n 3 ${sh(log)}`),
      h('p', {class: 'muted', style: 'margin:0'}, 'The last command should print a few entries. They arrive here within seconds. If it prints entries and nothing arrives, check: systemctl status nextmonitoring-agent'));
  }
  async function load() {
    const mine = ++seq, r = await api(`/servers/${s.id}/logs?${qs()}`);
    if (id !== visit || mine !== seq) return;
    const o = r.overview, H = r.histogram, max = Math.max(1, ...H.counts), total = H.counts.reduce((a, b) => a + b, 0);
    const num = (n, t, bad) => h('div', {class: bad && n ? 'bad' : null}, h('b', null, count(n)), t);
    top.replaceChildren(...(tab === 'activity' ? [
      h('div', {class: 'totals'}, num(o.signins, 'sign-ins'), num(o.failed, 'failed sign-ins', true), num(o.kinds.file || 0, 'file events'), num(o.kinds.preview || 0, 'photo previews'), num(o.kinds.share || 0, 'sharing events'), num(o.kinds.admin || 0, 'admin changes')),
      !o.audit && noAudit(), addressTable(r.addresses)
    ].filter(Boolean) : [
      h('div', {class: 'totals'}, num(o.errors, 'errors', true), num(o.warnings, 'warnings'), num(o.entries, 'Nextcloud entries'), num(o.requests, 'web requests')),
      h('div', {style: 'margin-top:26px'}, tops('Most frequent problems', o.problems, 'No warnings or errors in this period.'))]));
    bars.replaceChildren(h('div', {class: 'bars', role: 'img', 'aria-label': `${count(total)} matching entries over time`}, H.counts.map((n, i) => h('i', {style: `height:${n ? Math.max(3, 100 * n / max) : 0}%`, title: `${when(H.start + i * H.step)}: ${count(n)}`}))),
      h('div', {class: 'row between muted', style: 'font-size:14px'}, h('span', null, when(H.start)), h('span', null, `${count(total)} matching entries`), h('span', null, 'Now')));
    list.replaceChildren(); day = last = null;
    if (r.entries.length) add(r.entries); else list.append(h('p', {class: 'muted', style: 'margin-top:20px'}, 'No entries match. Try a longer time range or another filter.'));
    more.hidden = !r.more; csv.href = `/api/servers/${s.id}/logs.csv?${qs()}`;
    segs.querySelectorAll('button').forEach(b => b.setAttribute('aria-pressed', String(b.dataset.k === f.chip)));
  }
  more.onclick = act(async () => { const r = await api(`/servers/${s.id}/logs?${qs()}&before=${last.ts}:${last.id}`); add(r.entries); more.hidden = !r.more; });
  let wait; const search = h('input', {type: 'search', value: f.q, placeholder: tab === 'activity' ? 'Search user, address or file' : 'Search messages, users, addresses', 'aria-label': 'Search', oninput: () => { clearTimeout(wait); wait = setTimeout(() => { f.q = search.value; load().catch(x => toast(x.message)); }, 300); }});
  const segs = h('div', {class: 'seg', role: 'group', 'aria-label': 'Show'}, Object.entries(T.chips).map(([k, t]) => h('button', {'data-k': k, onclick: act(() => { f.chip = k; return load(); })}, t)));
  const wrap = h('div', {class: 'page'}, h('div', {class: 'row between'}, title, h('div', {class: 'row'}, ranges(RANGES.slice(0, 3), go), csv)), forwarderNotes(s), top, h('div', {class: 'filters row'}, segs, search), bars, list, more);
  await load();
  if (id === visit) main.replaceChildren(wrap);
};

/* ---------- security ---------- */
let world, mapShow = 'all';
const countryName = c => { try { return c.length === 2 ? new Intl.DisplayNames([], {type: 'region'}).of(c) : c; } catch { return c; } };

async function securityPage(id) {
  const st = await api('/status');
  if (id !== visit) return;
  const s = frame(st), title = h('h1', null, 'Security');
  if (needsForwarder(s, title, 'See where sign-ins come from and get told about suspicious ones.')) return;
  const [d, w] = await Promise.all([api(`/servers/${s.id}/security?hours=${hours}`), world || fetch('/static/world.json').then(r => r.json())]);
  if (id !== visit) return;
  world = w;
  const waiting = d.findings.filter(f => !f.verdict).sort((a, b) => (b.severity === 'critical') - (a.severity === 'critical')), done = d.findings.filter(f => f.verdict);
  const review = (f, v, t) => h('button', {onclick: act(async () => { await api('/findings/' + f.id, 'POST', {verdict: v}); toast(v === 'mine' && f.code ? `${countryName(f.code)} is now known for ${f.user}` : 'Marked as reviewed'); await go(); })}, t);
  const finding = f => h('li', {class: 'finding'}, h('div', null, h('div', {class: 'row'}, sev(f.severity), h('time', null, when(f.ts))), h('h3', null, f.title), h('p', null, f.message)),
    f.verdict ? h('span', {class: 'muted'}, f.verdict === 'mine' ? 'Known user' : 'Dismissed') : h('div', {class: 'row'}, f.user && f.rule !== 'spray' && review(f, 'mine', 'It was them'), review(f, 'dismissed', 'Dismiss'), f.ip && h('button', {class: 'link', onclick: () => jump('activity', f.ip)}, 'Show activity')));
  const size = p => mapShow === 'ok' ? p.ok : mapShow === 'bad' ? p.bad : p.ok + p.bad;
  const total = {ok: d.countries.reduce((a, c) => a + c.ok, 0), bad: d.countries.reduce((a, c) => a + c.bad, 0)};
  const picked = h('div', {class: 'picked', 'aria-live': 'polite'});
  function pick(p) {
    picked.replaceChildren(h('div', {class: 'row between'}, h('h3', null, p.name), h('button', {class: 'link', onclick: () => picked.replaceChildren()}, 'Close')),
      h('p', {style: 'margin:4px 0 8px'}, `${count(p.ok)} sign-ins and ${count(p.bad)} failed from ${count(p.addresses)} ${p.addresses === 1 ? 'address' : 'addresses'}, last ${when(p.last)}`),
      h('table', null, p.ips.map(i => h('tr', null, h('td', null, h('button', {class: 'link', style: 'padding-left:0', onclick: () => jump('activity', i.ip)}, i.ip)), h('td', null, i.users.join(', ')), h('td', null, `${count(i.ok)} in, ${count(i.bad)} failed`)))));
  }
  function map() {
    const seen = new Set(d.countries.filter(c => size(c) > 0).map(c => c.code)), pts = d.spots.filter(p => p.x != null && size(p) > 0);
    const max = Math.max(1, ...pts.map(size)), tip = h('div', {class: 'tip', hidden: true});
    const svg = h('svg', {viewBox: `0 0 ${w.w} ${w.h}`, role: 'group', 'aria-label': 'World map of sign-in attempts'}, w.shapes.map(([c, p]) => h('path', {d: p, class: seen.has(c) ? 'land on' : 'land'})));
    for (const p of [...pts].sort((a, b) => size(b) - size(a))) {
      const text = `${p.name}: ${count(p.ok)} sign-ins, ${count(p.bad)} failed`, failedOnly = mapShow === 'bad' || (mapShow === 'all' && !p.ok);
      const g = h('circle', {cx: p.x, cy: p.y, r: ((4 + 10 * Math.sqrt(size(p) / max)) * (innerWidth < 600 ? 1.7 : 1)).toFixed(1), class: failedOnly ? 'spot bad' : mapShow === 'all' && p.bad ? 'spot both' : 'spot', tabindex: 0, role: 'button', 'aria-label': text, onclick: () => pick(p), onkeydown: e => { if (e.key === 'Enter' || e.key === ' ') { e.preventDefault(); pick(p); } }});
      const show = () => { const a = g.getBoundingClientRect(), b = box.getBoundingClientRect(), x = a.left - b.left + a.width / 2; tip.textContent = text; tip.hidden = false; tip.style.left = Math.max(0, Math.min(b.width - tip.offsetWidth, x - tip.offsetWidth / 2)) + 'px'; tip.style.top = Math.max(0, a.top - b.top - tip.offsetHeight - 6) + 'px'; };
      g.addEventListener('pointerenter', show); g.addEventListener('focus', show); g.addEventListener('pointerleave', () => tip.hidden = true); g.addEventListener('blur', () => tip.hidden = true);
      svg.append(g);
    }
    const box = h('div', {class: 'map'}, svg, tip);
    return box;
  }
  const local = d.countries.find(c => c.code === 'Local network'), outside = d.countries.filter(c => c.code !== 'Local network' && c.code !== 'Unknown');
  function hero() {
    return h('header', {class: 'hero'}, h('div', {class: 'row between top'}, h('div', null, title, h('div', {class: 'sub'}, `${count(total.ok)} sign-ins and ${count(total.bad)} failed attempts from ${count(outside.length)} ${outside.length === 1 ? 'country' : 'countries'}`)), ranges(RANGES.slice(0, 3), go)),
      h('div', {class: 'row between', style: 'margin-top:20px'}, h('div', {class: 'seg', role: 'group', 'aria-label': 'Show on the map'}, [['all', 'All attempts'], ['ok', 'Signed in'], ['bad', 'Failed']].map(([k, t]) => h('button', {'aria-pressed': String(k === mapShow), 'data-map': k, onclick: () => { mapShow = k; $('.hero').replaceWith(hero()); $(`[data-map=${k}]`).focus(); }}, t))),
        h('div', {class: 'legend dots'}, h('span', {c: '#fff'}, 'Signed in'), h('span', {c: '#ffb3ac'}, 'Failed only'), h('span', {class: 'ring'}, 'Both'))),
      map(),
      h('div', {class: 'under'}, h('span', null, !d.geo.ready ? (d.geo.error ? 'The location database could not be downloaded. It is tried again every 6 hours.' : 'Downloading the location database. Places appear in a few minutes.') : !outside.length && local ? 'All attempts came from your local network. Behind a reverse proxy, set trusted_proxies in Nextcloud to see real addresses.' : 'Select a dot for its addresses. Locations are approximate.'), h('a', {href: 'https://db-ip.com', target: '_blank', rel: 'noopener', style: 'color:#fff'}, 'IP Geolocation by DB-IP')));
  }
  main.replaceChildren(hero(), picked,
    h('div', {class: 'page', style: 'padding-top:0'}, forwarderNotes(s),
      h('h2', null, waiting.length ? `To review (${waiting.length})` : 'To review'),
      !d.watching ? h('p', {class: 'muted'}, 'Suspicious sign-in reports are turned off in ', h('a', {href: '#/settings'}, 'Settings'), '.') : waiting.length ? h('ul', {class: 'findings'}, waiting.map(finding)) : h('p', {class: 'muted'}, 'No suspicious sign-ins.'),
      h('div', {class: 'split'},
        h('section', null, h('h2', null, 'Countries'), d.countries.length ? h('table', null, h('tr', null, ['Country', 'Signed in', 'Failed', 'Addresses'].map(t => h('th', null, t))), d.countries.slice(0, 15).map(c => h('tr', null, h('td', null, countryName(c.code)), h('td', null, count(c.ok)), h('td', {class: c.bad ? 'danger' : null}, count(c.bad)), h('td', null, count(c.ips))))) : h('p', {class: 'muted'}, 'No sign-ins in this period.')),
        h('section', null, h('h2', null, 'Last sign-in per user'), d.users.length ? h('table', null, h('tr', null, ['User', 'From', 'When'].map(t => h('th', null, t))), d.users.slice(0, 15).map(u => h('tr', null, h('td', null, h('button', {class: 'link', style: 'padding-left:0', onclick: () => jump('activity', u.user)}, u.user)), h('td', null, u.place || u.ip || ''), h('td', null, ago(u.ts))))) : h('p', {class: 'muted'}, 'No sign-ins in this period.'))),
      done.length > 0 && [h('h2', null, 'Reviewed'), h('ul', {class: 'findings'}, done.slice(0, 20).map(finding))]));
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
  const [{alerts, undelivered}, st] = await Promise.all([api('/alerts'), api('/status')]);
  if (id !== visit) return;
  frame(st);
  
  const table = list => h('div', {class: 'panel scroll'}, h('table', null, h('tr', null, ['Severity', 'Server', 'What happened', 'Started', 'Lasted'].map(t => h('th', null, t))),
    list.map(a => h('tr', null, h('td', null, sev(a.severity)), h('td', null, a.server), h('td', null, a.message), h('td', null, when(a.opened)), h('td', null, lasted((a.closed || Date.now() / 1000) - a.opened))))));
  const open = alerts.filter(a => !a.closed), past = alerts.filter(a => a.closed);
  main.replaceChildren(h('div', {class: 'page'}, h('h1', null, 'Alerts'),
    undelivered.length > 0 && [h('h2', null, 'Notifications not delivered'), h('div', {class: 'panel scroll'}, h('table', null, undelivered.map(u => h('tr', null, h('td', null, u.channel), h('td', null, u.subject), h('td', null, u.error), h('td', null, u.tries >= 6 ? 'Gave up' : 'Will retry')))))],
    h('h2', null, 'Open'), open.length ? table(open) : h('p', {class: 'muted'}, 'Nothing needs attention.'),
    h('h2', null, 'Resolved'), past.length ? table(past) : h('p', {class: 'muted'}, 'No past alerts.')));
}

async function reportsPage(id) {
  const [list, st] = await Promise.all([api('/reports'), api('/status')]);
  if (id !== visit) return;
  frame(st);
  const iso = d => `${d.getFullYear()}-${String(d.getMonth() + 1).padStart(2, '0')}-${String(d.getDate()).padStart(2, '0')}`;
  const from = h('input', {type: 'date', value: iso(new Date(Date.now() - 6 * 864e5))}), to = h('input', {type: 'date', value: iso(new Date())});
  const srv = h('select', null, h('option', {value: ''}, 'All servers'), st.servers.map(s => h('option', {value: s.id}, s.name)));
  const q = () => `from=${from.value}&to=${to.value}`;
  main.replaceChildren(h('div', {class: 'page'}, h('h1', null, 'Reports'), h('h2', null, 'Create a report'),
    h('div', {class: 'panel'}, h('div', {class: 'form'}, h('label', null, 'From', from), h('label', null, 'To', to), h('label', null, 'Server', srv)),
      h('div', {class: 'row', style: 'margin-top:16px'}, h('button', {class: 'primary', onclick: act(async () => { const r = await api(`/reports?${q()}${srv.value ? '&server=' + srv.value : ''}`, 'POST'); toast('Report created'); await reportsPage(id); $(`a[href="/reports/${r.id}"]`)?.focus(); })}, 'Create report'),
        h('button', {onclick: act(async () => { const s = srv.value || (st.servers.length === 1 && st.servers[0].id); if (!s) throw Error('Choose one server for the CSV'); if (from.value > to.value) throw Error('The start date must be before the end date'); location = `/api/servers/${s}/export.csv?${q()}`; })}, 'Download CSV'))),
    h('h2', null, 'Saved reports'),
    list.length ? h('div', {class: 'panel scroll'}, h('table', null, h('tr', null, ['Report', 'Type', 'Created', ''].map(t => h('th', null, t))), list.map(r => h('tr', null,
      h('td', null, h('a', {href: '/reports/' + r.id, target: '_blank'}, r.title)), h('td', null, r.kind[0].toUpperCase() + r.kind.slice(1)), h('td', null, when(r.created)),
      h('td', {style: 'text-align:right'}, h('a', {class: 'link', href: `/reports/${r.id}?download=1`}, 'Download'), h('button', {class: 'link danger', onclick: act(async () => { if (!confirm(`Delete “${r.title}”?`)) return; await api('/reports/' + r.id, 'DELETE'); await reportsPage(id); })}, 'Delete'))))))
      : h('p', {class: 'muted'}, 'No reports yet. Automatic reports appear here; choose how often in Settings.')));
}

async function settingsPage(id) {
  const [list, st] = await Promise.all([api('/settings'), api('/status')]);
  if (id !== visit) return;
  frame(st);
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
  main.replaceChildren(h('div', {class: 'page'}, h('h1', null, 'Settings'), h('h2', null, 'Servers'),
    st.servers.length > 0 && h('div', {class: 'panel scroll'}, h('table', null, st.servers.map(s => h('tr', null, h('td', null, h('strong', null, s.name), h('div', {class: 'muted'}, s.url)), h('td', null, STATE[s.state] || 'Waiting'),
      h('td', {style: 'text-align:right'}, h('button', {class: 'link', onclick: () => edit(s)}, 'Edit'), s.logs && h('button', {class: 'link', onclick: act(async () => slot.replaceChildren(await connectLogs(s)))}, 'New log key'), s.logs && h('button', {class: 'link danger', onclick: act(async () => { if (!confirm(`Disconnect the logs of ${s.name} and delete its collected entries?`)) return; await api(`/servers/${s.id}/log-key`, 'DELETE'); await again(); })}, 'Remove logs'), h('button', {class: 'link danger', onclick: act(async () => { if (!confirm(`Remove ${s.name} and all its collected history?`)) return; await api('/servers/' + s.id, 'DELETE'); await again(); })}, 'Remove')))))),
    slot, h('button', {style: 'margin-top:12px', onclick: () => edit(null)}, 'Add server'),
    h('form', {onsubmit: async e => { e.preventDefault(); try { await save(); toast('Settings saved'); await again(); } catch (x) { toast(x.message); } }},
      groups.map(g => [h('h2', null, g), h('div', {class: 'panel form'}, list.filter(x => x.group === g).map(field))]),
      h('div', {class: 'row', style: 'margin-top:20px'}, h('button', {class: 'primary'}, 'Save settings'),
        h('button', {type: 'button', onclick: act(async () => { await save(); toast((await api('/notify/test', 'POST')).message); })}, 'Save and send a test notification')))));
}

/* ---------- routing ---------- */
const pages = {'': overview, security: securityPage, activity: entriesPage('activity'), logs: entriesPage('logs'), alerts: alertsPage, reports: reportsPage, settings: settingsPage};
async function go() {
  clearTimeout(timer);
  const id = ++visit, name = location.hash.replace(/^#\/?/, ''), page = pages[name] ? name : '';
  document.querySelectorAll('nav a').forEach(a => a.getAttribute('href') === '#/' + page ? a.setAttribute('aria-current', 'page') : a.removeAttribute('aria-current'));
  try { await pages[page](id); } catch (e) { if (id === visit && !main.children.length) main.replaceChildren(h('p', null, `Could not load this page: ${e.message}`)); else toast(e.message); }
  // refresh the live views, but not while someone is hovering a chart or filling in a form
  const again = () => { if (id !== visit) return; if (document.hidden || main.querySelector('form') || asTable || $('.tip:not([hidden])') || main.contains(document.activeElement)) timer = setTimeout(again, 5000); else go(); };
  if (['', 'alerts', 'security'].includes(page)) timer = setTimeout(again, 60000);
}
const THEMES = {'': 'Theme: auto', light: 'Theme: light', dark: 'Theme: dark'};
const showTheme = () => $('#theme').textContent = THEMES[root.dataset.theme || ''];
$('#theme').title = 'Change colours';
$('#theme').onclick = () => { const k = Object.keys(THEMES), t = k[(k.indexOf(root.dataset.theme || '') + 1) % 3]; if (t) root.dataset.theme = t; else delete root.dataset.theme; store.set('theme', t); showTheme(); };
showTheme();
addEventListener('hashchange', () => { main.replaceChildren(); go(); scrollTo(0, 0); });
go();
