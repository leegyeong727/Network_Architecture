'use strict';
/* Smart Campus 대시보드 — 같은 origin 의 /api/v1 만 쓴다 (브로커에 직접 붙지 않는다).
 *  - 로그인 → JWT 를 sessionStorage 에 둔다 (탭을 닫으면 사라짐)
 *  - REST 는 Authorization: Bearer, SSE(EventSource)는 헤더를 못 붙이므로 ?token= 으로 인증
 *  - 값이 많이 와도 버티도록: 이벤트는 상태만 바꾸고(dirty 표시), 화면은 0.25초마다 바뀐 부분만 다시 그린다
 *  - 서버에서 온 문자열은 textContent 로만 넣는다 (innerHTML 은 이 파일 안의 고정 아이콘에만 사용 → XSS 방지)
 */
const API = '/api/v1';
const $ = (id) => document.getElementById(id);

const S = {
  token: sessionStorage.getItem('token'),
  role: sessionStorage.getItem('role'),
  info: null,
  devices: new Map(),   // device_id → 기기 상태 + 화면 요소
  series: new Map(),    // device_id → [{t, v, seq}] 그래프용 최근 값
  alerts: [],           // 최신이 앞
  commands: [],
  es: null,
  recv: [],             // SSE reading 도착 시각 (분당 수신 수 계산)
  dirty: new Set(),
  roomsDirty: true, alertsDirty: true, cmdsDirty: true,
  freshAlerts: new Set(),
  busy: new Set(),      // 명령 처리 중인 vent
};

// 종류별 이름 · 색 · 아이콘 (아이콘은 직접 그린 단순 선 그림)
const TYPES = {
  env: { label: '온도 · 습도', color: '--orange',
    icon: '<path d="M10 13.5V4a2 2 0 1 1 4 0v9.5a4 4 0 1 1-4 0Z"/><path d="M12 10v6"/>' },
  co2: { label: 'CO₂', color: '--teal',
    icon: '<path d="M7 17h10a4 4 0 0 0 .5-7.97A6 6 0 0 0 6 10a3.5 3.5 0 0 0 1 7Z"/>' },
  occupancy: { label: '재실 인원', color: '--indigo',
    icon: '<circle cx="9" cy="8" r="3"/><path d="M3.5 19a5.5 5.5 0 0 1 11 0"/><circle cx="17" cy="9" r="2.3"/><path d="M15.5 14.2A4.5 4.5 0 0 1 21 18.5"/>' },
  door: { label: '출입문', color: '--purple',
    icon: '<path d="M6 21V4.5A1.5 1.5 0 0 1 7.5 3h9A1.5 1.5 0 0 1 18 4.5V21"/><path d="M4 21h16"/><circle cx="14.5" cy="12" r="1"/>' },
  power: { label: '전력', color: '--yellow',
    icon: '<path d="M13 2 5 13.5h6L10 22l8-11.5h-6Z"/>' },
  imu: { label: '낙상 감지 (IMU)', color: '--pink',
    icon: '<path d="M3 12h4l2.5-6 4 12 2.5-6H21"/>' },
  vent: { label: '환기장치', color: '--blue',
    icon: '<circle cx="12" cy="12" r="1.6"/><path d="M12 10.4c0-3.4 1-6.4 3.4-6.4 2 0 2.6 2.4.6 4.2l-4 2.2M13.4 12.8c2.9 1.7 5 4 3.8 6.1-1 1.7-3.4 1-3.9-1.6l-.1-4.5M10.6 12.8c-2.9 1.7-6 2.4-7.2.3-1-1.7.8-3.5 3.3-2.6l3.9 2.3"/>' },
};
const TYPE_ORDER = ['env', 'co2', 'occupancy', 'power', 'door', 'vent', 'imu'];
const ALERT = {
  overheat: { label: '과열', type: 'env' }, co2_high: { label: 'CO₂ 높음', type: 'co2' },
  overload: { label: '전력 과부하', type: 'power' }, over_capacity: { label: '정원 초과', type: 'occupancy' },
  door_open_long: { label: '문 열림 지속', type: 'door' }, fall: { label: '낙상 감지', type: 'imu' },
};
const WINDOW_MS = 5 * 60 * 1000;   // 그래프에 보여 주는 시간 (최근 5분)
const SERIES_MAX = 400;

// ── 유틸 ─────────────────────────────────────────────
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined && text !== null) e.textContent = text;
  return e;
}
function iconEl(type, size) {
  const t = TYPES[type] || TYPES.env;
  const box = el('div', 'tv-icon');
  box.style.background = `var(${t.color})`;
  if (size) { box.style.width = box.style.height = `${size}px`; }
  // 이 파일 안에 고정된 아이콘 문자열만 넣는다 (서버 데이터 아님)
  box.innerHTML = `<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.9" stroke-linecap="round" stroke-linejoin="round" aria-hidden="true">${t.icon}</svg>`;
  return box;
}
const cssVar = (name) => getComputedStyle(document.documentElement).getPropertyValue(name).trim();
const pad = (n) => String(n).padStart(2, '0');
function hms(ms) {
  if (!ms) return '—';
  const d = new Date(ms);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}
function ymd(ms) {
  const d = new Date(ms);
  return `${d.getFullYear()}.${pad(d.getMonth() + 1)}.${pad(d.getDate())}`;
}
function ago(ms) {
  if (!ms) return '수신 없음';
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000));
  if (s < 3) return '방금';
  return s < 60 ? `${s}초 전` : `${Math.floor(s / 60)}분 ${s % 60}초 전`;
}
function maxAcc(data) {
  let m = 0;
  for (const r of data.samples || []) m = Math.max(m, Math.hypot(r[0], r[1], r[2]));
  return m;
}
function metricOf(type, d) {
  switch (type) {
    case 'env': return d.temperature;
    case 'co2': return d.co2;
    case 'occupancy': return d.count;
    case 'power': return d.power;
    case 'imu': return maxAcc(d);
    case 'vent': return d.state === 'on' ? 1 : 0;
    default: return null;
  }
}
function thresholdOf(type, d) {
  return { env: 30, co2: 2500, power: 600, imu: 2.5, occupancy: d && d.capacity }[type];
}
function overThreshold(type, d) {
  if (!d) return false;
  if (type === 'occupancy') return d.count > d.capacity;
  if (type === 'door') return false;
  const thr = thresholdOf(type, d);
  const v = metricOf(type, d);
  return thr !== undefined && v !== null && v >= thr;
}
let toastTimer = null;
function toast(msg) {
  const t = $('toast');
  t.textContent = msg;
  t.classList.add('show');
  clearTimeout(toastTimer);
  toastTimer = setTimeout(() => t.classList.remove('show'), 3500);
}

// ── API ─────────────────────────────────────────────
async function api(path, opts = {}) {
  const headers = Object.assign({ Accept: 'application/json' }, opts.headers || {});
  if (S.token) headers.Authorization = 'Bearer ' + S.token;
  let body = opts.body;
  if (body !== undefined && typeof body !== 'string') {
    headers['Content-Type'] = 'application/json';
    body = JSON.stringify(body);
  }
  const res = await fetch(API + path, { method: opts.method || 'GET', headers, body });
  let json = null;
  try { json = await res.json(); } catch (_) { /* 본문 없음 */ }
  if (res.status === 401) {
    logout('로그인이 만료되었습니다. 다시 로그인하세요.');
    throw Object.assign(new Error('401'), { status: 401 });
  }
  if (!res.ok) {
    const d = json && json.detail;
    throw Object.assign(new Error(typeof d === 'string' ? d : res.statusText), { status: res.status });
  }
  return json;
}

// ── 로그인 · 로그아웃 ─────────────────────────────────
$('login-form').addEventListener('submit', async (e) => {
  e.preventDefault();
  $('login-error').textContent = '';
  try {
    const res = await fetch(API + '/auth/login', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ username: $('login-user').value.trim(), password: $('login-pass').value }),
    });
    if (res.status === 401) { $('login-error').textContent = '아이디 또는 비밀번호가 올바르지 않습니다.'; return; }
    if (!res.ok) { $('login-error').textContent = `로그인 실패 (${res.status})`; return; }
    const j = await res.json();
    S.token = j.access_token;
    S.role = j.role;
    sessionStorage.setItem('token', S.token);
    sessionStorage.setItem('role', S.role);
    $('login-pass').value = '';
    boot();
  } catch (_) {
    $('login-error').textContent = '서버에 연결할 수 없습니다.';
  }
});

function logout(msg) {
  if (S.es) { S.es.close(); S.es = null; }
  sessionStorage.clear();
  S.token = null;
  S.devices.clear(); S.series.clear(); S.alerts = []; S.commands = [];
  $('rooms').textContent = '';
  $('app-view').hidden = true;
  $('login-view').hidden = false;
  $('login-error').textContent = msg || '';
}
$('logout').addEventListener('click', () => logout());

// ── 시작 ────────────────────────────────────────────
async function boot() {
  $('login-view').hidden = true;
  $('app-view').hidden = false;
  try {
    S.info = await api('/info');
    S.role = S.info.role;
    $('prefix-chip').textContent = S.info.topic_prefix;
    $('student-chip').textContent = '학번 ' + S.info.student_id;
    $('who').textContent = `${S.info.username} · ${S.info.role}`;
    $('control-note').textContent = S.role === 'manager'
      ? '환기장치 스위치로 켜고 끕니다. 누를 때마다 새 Idempotency-Key 를 붙여 보냅니다.'
      : 'viewer 는 조회만 할 수 있습니다 — 제어 스위치가 없고, API 로 보내도 403 으로 거부됩니다.';
    S.roomsDirty = true;
    (await api('/latest')).forEach((d) => upsertDevice(d));
    const since = Date.now() - 6 * 3600 * 1000;
    S.alerts = (await api('/alerts?from=' + since)).items.reverse().slice(0, 200);
    S.commands = (await api('/commands')).items;
    S.alertsDirty = S.cmdsDirty = true;
    connectSSE();
    seedSeries();
  } catch (e) {
    if (e.status !== 401) toast('초기 데이터를 불러오지 못했습니다: ' + e.message);
  }
}

async function seedSeries() {
  // 그래프 초기값: 최근 5분 측정값 (계약의 /readings 를 그대로 쓴다)
  const from = Date.now() - WINDOW_MS;
  for (const dev of S.devices.values()) {
    if (dev.type === 'door' || dev.type === 'imu') continue;
    try {
      const r = await api(`/readings?device_id=${encodeURIComponent(dev.device_id)}&from=${from}&limit=1000`);
      for (const it of r.items) addPoint(dev, it.received_at, it.data, it.seq);
      S.dirty.add(dev.device_id);
    } catch (_) { /* 한 기기 실패는 넘어간다 */ }
  }
}

// ── 실시간 (SSE) ─────────────────────────────────────
function setLive(on) {
  const s = $('sse-state');
  s.className = 'live ' + (on ? 'on' : 'off');
  s.textContent = on ? '실시간' : '재연결 중';
}

function connectSSE() {
  if (S.es) S.es.close();
  const es = new EventSource(`${API}/events?token=${encodeURIComponent(S.token)}`);
  S.es = es;
  es.onopen = () => setLive(true);
  es.onerror = () => {
    setLive(false);
    // 끊기면 브라우저가 알아서 다시 붙는다. 서버가 거절(401 등)하면 CLOSED 가 되므로 토큰을 확인하고 다시 연다.
    if (es.readyState === EventSource.CLOSED) {
      setTimeout(async () => {
        if (S.es !== es) return;
        try { await api('/info'); connectSSE(); } catch (_) { /* 401 이면 api() 가 로그아웃 처리 */ }
      }, 3000);
    }
  };
  es.addEventListener('reading', (ev) => onReading(JSON.parse(ev.data)));
  es.addEventListener('status', (ev) => onStatus(JSON.parse(ev.data)));
  es.addEventListener('alert', (ev) => onAlert(JSON.parse(ev.data)));
  es.addEventListener('command', (ev) => onCommand(JSON.parse(ev.data)));
}

function upsertDevice(d) {
  let dev = S.devices.get(d.device_id);
  if (!dev) {
    dev = { device_id: d.device_id, type: d.type, room: d.room, status: 'online', last_seen: null, latest: null, open_since: null };
    S.devices.set(d.device_id, dev);
    S.roomsDirty = true;
  }
  if (d.room && d.room !== dev.room) { dev.room = d.room; S.roomsDirty = true; }
  if (d.status) dev.status = d.status;
  if (d.last_seen !== undefined && d.last_seen !== null) dev.last_seen = d.last_seen;
  if (d.latest) {
    dev.latest = d.latest;
    addPoint(dev, d.latest.received_at, d.latest.data, d.latest.seq);
  }
  if ('open_since' in d) dev.open_since = d.open_since;
  S.dirty.add(dev.device_id);
  return dev;
}

function addPoint(dev, t, data, seq) {
  const v = metricOf(dev.type, data);
  if (v === null || v === undefined) return;
  let arr = S.series.get(dev.device_id);
  if (!arr) { arr = []; S.series.set(dev.device_id, arr); }
  if (arr.some((p) => p.seq === seq)) return;
  arr.push({ t, v, seq });
  if (arr.length > 1 && arr[arr.length - 2].t > t) arr.sort((a, b) => a.t - b.t);
  if (arr.length > SERIES_MAX) arr.splice(0, arr.length - SERIES_MAX);
}

function onReading(r) {
  const dev = upsertDevice({ device_id: r.device_id, type: r.type, room: r.room });
  const rx = r.received_at || Date.now();
  dev.latest = { seq: r.seq, ts: r.ts, received_at: rx, data: r.data };
  dev.last_seen = rx;
  if (dev.type === 'door') dev.open_since = r.data.state === 'open' ? (dev.open_since || rx) : null;
  addPoint(dev, rx, r.data, r.seq);
  S.recv.push(Date.now());
}

function onStatus(s) {
  const dev = upsertDevice({ device_id: s.device_id, type: s.type, room: s.room });
  dev.status = s.status;
  if (s.last_seen) dev.last_seen = s.last_seen;
}

function onAlert(a) {
  S.alerts.unshift(a);
  if (S.alerts.length > 200) S.alerts.length = 200;
  S.freshAlerts.add(a.alert_id);
  S.alertsDirty = true;
  toast(`${(ALERT[a.type] || {}).label || a.type} · ${a.device_id} — ${a.message}`);
}

function onCommand(c) {
  S.commands.unshift({ cmd_id: c.cmd_id, device_id: c.device_id, action: c.action, username: c.by,
    requested_at: Date.now(), result: c.result, state: c.state });
  if (S.commands.length > 30) S.commands.length = 30;
  S.cmdsDirty = true;
}

// ── 환기장치 제어 (manager) ───────────────────────────
async function sendCommand(dev, action) {
  if (S.busy.has(dev.device_id)) return;           // 처리 중에는 다시 누를 수 없다 (두 번 클릭 방지)
  S.busy.add(dev.device_id);
  S.dirty.add(dev.device_id);
  const key = (crypto.randomUUID ? crypto.randomUUID() : `${Date.now()}-${Math.random().toString(16).slice(2)}`);
  try {
    const r = await api(`/devices/${encodeURIComponent(dev.device_id)}/commands`,
      { method: 'POST', body: { action }, headers: { 'Idempotency-Key': key } });
    toast(`${dev.device_id} ${action === 'on' ? '켜기' : '끄기'} — ${r.result} (state=${r.state})`);
  } catch (e) {
    if (e.status !== 401) toast(`명령 실패 (${e.status || ''}): ${e.message}`);
  } finally {
    S.busy.delete(dev.device_id);
    S.dirty.add(dev.device_id);
  }
}

// ── 화면 그리기 ─────────────────────────────────────
function buildDevice(dev) {
  const t = TYPES[dev.type] || { label: dev.type };
  const tile = el('article', 'tv');
  const top = el('div', 'tv-top');
  const status = el('span', 'status');
  top.append(iconEl(dev.type), status);
  const name = el('div', 'tv-name', t.label);
  const id = el('div', 'tv-id mono', dev.device_id);
  const value = el('div', 'tv-value');
  const sub = el('div', 'tv-sub');
  const time = el('div', 'tv-time');
  tile.append(top, name, id, value);
  const parts = { tile, status, value, sub, time };
  if (dev.type === 'vent') {
    const row = el('div', 'switch-row');
    row.append(sub);
    if (S.role === 'manager') {
      const sw = el('button', 'switch');
      sw.setAttribute('role', 'switch');
      sw.setAttribute('aria-label', `${dev.device_id} 켜기/끄기`);
      sw.addEventListener('click', () => {
        const on = dev.latest && dev.latest.data.state === 'on';
        sendCommand(dev, on ? 'off' : 'on');
      });
      row.append(sw);
      parts.sw = sw;
    } else {
      row.append(el('span', 'readonly', '보기 전용'));
    }
    tile.append(row, time);
  } else {
    tile.append(sub, time);
  }
  if (dev.type !== 'door') {
    const canvas = document.createElement('canvas');
    tile.append(canvas);
    parts.canvas = canvas;
  }
  dev.el = parts;
}

function renderRooms() {
  const rooms = new Map();
  for (const dev of S.devices.values()) {
    if (!rooms.has(dev.room)) rooms.set(dev.room, []);
    rooms.get(dev.room).push(dev);
  }
  const box = $('rooms');
  box.textContent = '';
  for (const room of [...rooms.keys()].sort()) {
    const devs = rooms.get(room).sort((a, b) =>
      (TYPE_ORDER.indexOf(a.type) - TYPE_ORDER.indexOf(b.type)) || a.device_id.localeCompare(b.device_id));
    const card = el('section', 'room');
    const head = el('div', 'room-head');
    const title = el('div', 'room-title');
    title.append(el('h3', null, room), el('span', 'room-meta', `기기 ${devs.length}대`));
    const cap = devs.find((d) => d.type === 'occupancy' && d.latest);
    head.append(title);
    if (cap) head.append(el('span', 'pill', `정원 ${cap.latest.data.capacity}명`));
    const grid = el('div', 'room-grid');
    for (const dev of devs) {
      if (!dev.el) buildDevice(dev);
      grid.append(dev.el.tile);
      S.dirty.add(dev.device_id);
    }
    card.append(head, grid);
    box.append(card);
  }
  $('rooms-note').textContent = `${rooms.size}곳 · 기기 ${S.devices.size}대`;
  $('hero-sub').textContent = `공간 ${rooms.size}곳의 기기 ${S.devices.size}대를 실시간으로 보고 있습니다.`;
}

function valueText(dev) {
  const L = dev.latest && dev.latest.data;
  if (!L) return ['—', '', '아직 측정값 없음'];
  switch (dev.type) {
    case 'env': return [L.temperature, '°C', `습도 ${L.humidity}%`];
    case 'co2': return [L.co2, 'ppm', '경보 기준 2,500ppm'];
    case 'occupancy': return [L.count, `/ ${L.capacity}명`, L.count > L.capacity ? '정원 초과' : `여유 ${L.capacity - L.count}명`];
    case 'power': return [L.power, 'W', `누적 ${L.energy} Wh`];
    case 'door': return [L.state === 'open' ? '열림' : '닫힘', '',
      L.state === 'open' && dev.open_since ? `${Math.round((Date.now() - dev.open_since) / 1000)}초째 열려 있음` : '경보 기준 120초'];
    case 'vent': return [L.state === 'on' ? '켜짐' : '꺼짐', '', `${L.power} W`];
    case 'imu': return [maxAcc(L).toFixed(2), 'g', `${L.hz}Hz · 경보 기준 2.5g`];
    default: return [JSON.stringify(L), '', ''];
  }
}

function renderDevice(dev) {
  const p = dev && dev.el;
  if (!p) return;
  const [v, unit, extra] = valueText(dev);
  p.value.textContent = String(v);
  if (unit) p.value.append(el('span', 'unit', unit));
  p.sub.textContent = extra;
  p.time.textContent = dev.latest ? `${hms(dev.last_seen)} · ${ago(dev.last_seen)} · seq ${dev.latest.seq}` : ago(dev.last_seen);
  p.status.className = 'status ' + dev.status;
  p.status.textContent = dev.status;
  p.tile.className = 'tv' + (overThreshold(dev.type, dev.latest && dev.latest.data) ? ' alerting' : '')
    + (dev.status !== 'online' ? ` is-${dev.status}` : '');
  if (p.sw) {
    const busy = S.busy.has(dev.device_id);
    p.sw.setAttribute('aria-checked', String(!!(dev.latest && dev.latest.data.state === 'on')));
    p.sw.disabled = busy;
    p.sw.classList.toggle('busy', busy);
  }
  if (p.canvas) drawSpark(p.canvas, dev);
}

function drawSpark(canvas, dev) {
  const pts = S.series.get(dev.device_id) || [];
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 180;
  const h = canvas.clientHeight || 40;
  if (canvas.width !== Math.round(w * dpr)) { canvas.width = Math.round(w * dpr); canvas.height = Math.round(h * dpr); }
  const ctx = canvas.getContext('2d');
  ctx.setTransform(dpr, 0, 0, dpr, 0, 0);
  ctx.clearRect(0, 0, w, h);
  const now = Date.now();
  const vis = pts.filter((p) => p.t >= now - WINDOW_MS);
  if (vis.length < 2) return;
  let lo = Math.min(...vis.map((p) => p.v));
  let hi = Math.max(...vis.map((p) => p.v));
  const thr = thresholdOf(dev.type, dev.latest && dev.latest.data);
  if (thr !== undefined && thr <= hi * 1.25 && thr >= lo) hi = Math.max(hi, thr);
  if (hi - lo < 1e-9) { hi += 1; lo -= 1; }
  // 시간축: 최근 5분. 데이터가 5분보다 짧으면 있는 만큼을 폭 전체에 펼친다 (앞쪽이 비어 보이지 않게)
  const t0 = Math.max(now - WINDOW_MS, vis[0].t);
  const span = Math.max(now - t0, 10_000);
  const x = (t) => ((t - t0) / span) * (w - 6) + 1;
  const y = (v) => h - 3 - ((v - lo) / (hi - lo)) * (h - 8);
  const color = dev.status === 'online' ? cssVar((TYPES[dev.type] || TYPES.vent).color) : cssVar('--faint');
  const step = dev.type === 'vent';                                  // on/off 는 계단 모양
  const path = new Path2D();
  vis.forEach((p, i) => {
    if (i === 0) path.moveTo(x(p.t), y(p.v));
    else {
      if (step) path.lineTo(x(p.t), y(vis[i - 1].v));
      path.lineTo(x(p.t), y(p.v));
    }
  });
  const area = new Path2D(path);                                      // 선 아래 옅은 채움
  area.lineTo(x(vis[vis.length - 1].t), h);
  area.lineTo(x(vis[0].t), h);
  area.closePath();
  const grad = ctx.createLinearGradient(0, 0, 0, h);
  grad.addColorStop(0, color + '55');
  grad.addColorStop(1, color + '00');
  ctx.fillStyle = grad;
  ctx.fill(area);
  if (thr !== undefined && thr >= lo && thr <= hi) {                  // 경보 기준선 (점선)
    ctx.strokeStyle = cssVar('--red');
    ctx.globalAlpha = 0.55;
    ctx.setLineDash([3, 3]);
    ctx.lineWidth = 1;
    ctx.beginPath(); ctx.moveTo(0, y(thr)); ctx.lineTo(w, y(thr)); ctx.stroke();
    ctx.setLineDash([]);
    ctx.globalAlpha = 1;
  }
  ctx.strokeStyle = color;
  ctx.lineWidth = 2;
  ctx.lineJoin = 'round';
  ctx.stroke(path);
  const last = vis[vis.length - 1];                                    // 마지막 값 점
  ctx.fillStyle = color;
  ctx.beginPath(); ctx.arc(x(last.t), y(last.v), 2.8, 0, Math.PI * 2); ctx.fill();
}

function renderAlerts() {
  const ol = $('alerts');
  ol.textContent = '';
  if (!S.alerts.length) {
    const li = el('li', 'empty');
    li.append(el('span', 'ok', '✓'), el('span', null, '경보 없음 — 모든 값이 기준 안에 있습니다'));
    ol.append(li);
    return;
  }
  for (const a of S.alerts.slice(0, 60)) {
    const meta = ALERT[a.type] || { label: a.type, type: 'env' };
    const li = el('li', 'alert' + (S.freshAlerts.has(a.alert_id) ? ' fresh' : ''));
    const body = el('div');
    const top = el('div', 'a-top');
    top.append(el('span', 'a-title', meta.label), el('span', 'a-time', hms(a.created_at)));
    body.append(top, el('div', 'a-msg', a.message || ''),
      el('div', 'a-meta', `${a.device_id} · ${a.room || ''} · ${a.type} · 구간 시작 ${hms(a.started_at)}`));
    li.append(iconEl(meta.type, 36), body);
    ol.append(li);
  }
  S.freshAlerts.clear();
}

function renderCommands() {
  const ol = $('commands');
  ol.textContent = '';
  if (!S.commands.length) { ol.append(el('li', 'empty', '아직 보낸 명령이 없습니다')); return; }
  for (const c of S.commands.slice(0, 15)) {
    const li = el('li', 'cmd');
    const left = el('div');
    left.append(el('div', 'cmd-main', `${c.device_id} ${c.action === 'on' ? '켜기' : '끄기'} → state=${c.state ?? '—'}`),
      el('div', 'cmd-meta', `${hms(c.requested_at)} · ${c.username || ''} · ${c.cmd_id}`));
    li.append(left, el('span', `result ${c.result || ''}`, c.result || '처리 중'));
    ol.append(li);
  }
}

function renderSummary() {
  const counts = { online: 0, stale: 0, offline: 0 };
  for (const d of S.devices.values()) counts[d.status] = (counts[d.status] || 0) + 1;
  const total = S.devices.size;
  $('s-total').textContent = total;
  $('s-online').textContent = counts.online;
  $('s-stale').textContent = counts.stale;
  $('s-offline').textContent = counts.offline;
  const ratio = total ? counts.online / total : 0;
  const bar = $('ring-bar');
  bar.style.strokeDashoffset = String(163.4 * (1 - ratio));
  bar.style.stroke = ratio === 1 ? 'var(--green)' : (counts.offline ? 'var(--red)' : 'var(--orange)');
  const tenMin = Date.now() - 10 * 60 * 1000;
  $('s-alerts').textContent = S.alerts.filter((a) => a.created_at >= tenMin).length;
  const cut = Date.now() - 60_000;
  while (S.recv.length && S.recv[0] < cut) S.recv.shift();
  $('s-rate').textContent = S.recv.length;
}

function renderTable() {
  const tb = $('device-rows');
  tb.textContent = '';
  const devs = [...S.devices.values()].sort((a, b) => a.device_id.localeCompare(b.device_id));
  for (const d of devs) {
    const tr = el('tr');
    const tdStatus = el('td');
    tdStatus.append(el('span', 'status ' + d.status, d.status));
    tr.append(el('td', 'mono', d.device_id), el('td', null, (TYPES[d.type] || {}).label || d.type), el('td', null, d.room),
      tdStatus, el('td', null, `${hms(d.last_seen)} · ${ago(d.last_seen)}`), el('td', 'num mono', d.latest ? d.latest.seq : '—'));
    tb.append(tr);
  }
}

function render() {
  if ($('app-view').hidden) return;
  if (S.roomsDirty) { S.roomsDirty = false; renderRooms(); }
  for (const id of S.dirty) renderDevice(S.devices.get(id));
  S.dirty.clear();
  if (S.alertsDirty) { S.alertsDirty = false; renderAlerts(); }
  if (S.cmdsDirty) { S.cmdsDirty = false; renderCommands(); }
}

setInterval(render, 250);
setInterval(() => {                                   // 1초마다: 시계 · "n초 전" · 그래프 시간축 · 요약
  $('clock').textContent = `${ymd(Date.now())} ${hms(Date.now())}`;
  if ($('app-view').hidden) return;
  for (const id of S.devices.keys()) S.dirty.add(id);
  renderSummary();
  renderTable();
}, 1000);

if (S.token) boot();
else $('login-view').hidden = false;
