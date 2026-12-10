'use strict';
/* 스마트 캠퍼스 IoT 대시보드 — 같은 origin 의 /api/v1 만 쓴다 (브로커에 직접 붙지 않는다).
 *  - 로그인 → JWT 를 sessionStorage 에 둔다 (탭을 닫으면 사라짐)
 *  - REST 는 Authorization: Bearer, SSE(EventSource)는 헤더를 못 붙이므로 ?token= 으로 인증
 *  - 값이 많이 와도 버티도록: 이벤트는 상태만 바꾸고(dirty 표시), 화면은 0.25초마다 바뀐 부분만 다시 그린다
 *  - 서버에서 온 문자열은 textContent 로만 넣는다 (innerHTML 금지 → XSS 방지)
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

const TYPE_LABEL = { env: '온·습도', co2: 'CO₂', occupancy: '재실 인원', door: '출입문', power: '전력', imu: 'IMU(낙상)', vent: '환기장치' };
const TYPE_ORDER = ['env', 'co2', 'occupancy', 'power', 'door', 'vent', 'imu'];
const ALERT_LABEL = { overheat: '과열', co2_high: 'CO₂ 높음', overload: '과부하', over_capacity: '정원 초과', door_open_long: '문 열림 지속', fall: '낙상' };
const WINDOW_MS = 5 * 60 * 1000;   // 그래프에 보여 주는 시간 (최근 5분)
const SERIES_MAX = 400;

// ── 유틸 ─────────────────────────────────────────────
function el(tag, cls, text) {
  const e = document.createElement(tag);
  if (cls) e.className = cls;
  if (text !== undefined) e.textContent = text;
  return e;
}
const pad = (n) => String(n).padStart(2, '0');
function hms(ms) {
  if (!ms) return '—';
  const d = new Date(ms);
  return `${pad(d.getHours())}:${pad(d.getMinutes())}:${pad(d.getSeconds())}`;
}
function ymd(ms) {
  const d = new Date(ms);
  return `${d.getFullYear()}-${pad(d.getMonth() + 1)}-${pad(d.getDate())}`;
}
function ago(ms) {
  if (!ms) return '수신 없음';
  const s = Math.max(0, Math.round((Date.now() - ms) / 1000));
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
    if (res.status === 401) { $('login-error').textContent = '아이디 또는 비밀번호가 틀렸습니다'; return; }
    if (!res.ok) { $('login-error').textContent = `로그인 실패 (${res.status})`; return; }
    const j = await res.json();
    S.token = j.access_token;
    S.role = j.role;
    sessionStorage.setItem('token', S.token);
    sessionStorage.setItem('role', S.role);
    $('login-pass').value = '';
    boot();
  } catch (_) {
    $('login-error').textContent = '서버에 연결할 수 없습니다';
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
      ? 'manager — 방 카드의 [켜기]/[끄기] 로 제어합니다. 버튼마다 Idempotency-Key 를 새로 만들어 보냅니다.'
      : 'viewer 는 조회만 할 수 있습니다 — 제어 버튼이 없고, API 로 보내도 403 으로 거부됩니다.';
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
  s.textContent = on ? '실시간 연결됨 (SSE)' : '재연결 중…';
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
  toast(`경보 · ${ALERT_LABEL[a.type] || a.type} · ${a.device_id} (${a.room}) — ${a.message}`);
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
    toast(`${dev.device_id} ${action === 'on' ? '켜기' : '끄기'} → ${r.result} (state=${r.state})`);
  } catch (e) {
    if (e.status !== 401) toast(`명령 실패 (${e.status || ''}): ${e.message}`);
  } finally {
    S.busy.delete(dev.device_id);
    S.dirty.add(dev.device_id);
  }
}

// ── 화면 그리기 ─────────────────────────────────────
function buildDevice(dev) {
  const row = el('div', 'dev');
  const name = el('div', 'dev-name');
  name.append(el('span', null, TYPE_LABEL[dev.type] || dev.type), el('span', 'mono', dev.device_id));
  const value = el('div', 'dev-value');
  const sub = el('div', 'dev-sub');
  const right = el('div', 'dev-right');
  const badge = el('span', 'badge');
  right.append(badge);
  let canvas = null;
  if (dev.type !== 'door') { canvas = document.createElement('canvas'); right.append(canvas); }
  row.append(name, value, sub, right);
  const parts = { row, value, sub, badge, canvas };
  if (dev.type === 'vent' && S.role === 'manager') {
    const controls = el('div', 'controls');
    const on = el('button', 'btn small on', '켜기');
    const off = el('button', 'btn small off', '끄기');
    on.addEventListener('click', () => sendCommand(dev, 'on'));
    off.addEventListener('click', () => sendCommand(dev, 'off'));
    controls.append(on, off);
    row.append(controls);
    Object.assign(parts, { on, off });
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
    const cap = devs.find((d) => d.type === 'occupancy' && d.latest);
    head.append(el('h3', null, room), el('span', 'muted small', cap ? `정원 ${cap.latest.data.capacity}명` : ''));
    card.append(head);
    for (const dev of devs) {
      if (!dev.el) buildDevice(dev);
      card.append(dev.el.row);
      S.dirty.add(dev.device_id);
    }
    box.append(card);
  }
  $('rooms-note').textContent = `${rooms.size}개 방 · 기기 ${S.devices.size}대`;
}

function valueText(dev) {
  const L = dev.latest && dev.latest.data;
  if (!L) return ['—', '', '아직 측정값 없음'];
  switch (dev.type) {
    case 'env': return [L.temperature, '°C', `습도 ${L.humidity}%`];
    case 'co2': return [L.co2, 'ppm', ''];
    case 'occupancy': return [`${L.count} / ${L.capacity}`, '명', ''];
    case 'power': return [L.power, 'W', `누적 ${L.energy} Wh`];
    case 'door': return [L.state === 'open' ? '열림' : '닫힘', '',
      L.state === 'open' && dev.open_since ? `열린 지 ${Math.round((Date.now() - dev.open_since) / 1000)}초` : ''];
    case 'vent': return [L.state === 'on' ? '켜짐' : '꺼짐', '', `${L.power} W · 마지막 명령 ${L.last_cmd || '—'}`];
    case 'imu': return [maxAcc(L).toFixed(2), 'g', `${L.hz}Hz · ${L.samples.length}샘플/메시지 · 기준 2.5g`];
    default: return [JSON.stringify(L), '', ''];
  }
}

function renderDevice(dev) {
  const p = dev && dev.el;
  if (!p) return;
  const [v, unit, extra] = valueText(dev);
  p.value.textContent = String(v);
  if (unit) p.value.append(el('span', 'unit', unit));
  p.value.className = 'dev-value' + (dev.type === 'vent' && dev.latest && dev.latest.data.state === 'on' ? ' state-on' : '')
    + (dev.type === 'door' && dev.latest && dev.latest.data.state === 'open' ? ' state-open' : '');
  const seq = dev.latest ? `seq ${dev.latest.seq} · ` : '';
  p.sub.textContent = [extra, `${seq}${hms(dev.last_seen)} (${ago(dev.last_seen)})`].filter(Boolean).join(' · ');
  p.badge.className = 'badge ' + dev.status;
  p.badge.textContent = dev.status;
  p.row.classList.toggle('in-alert', overThreshold(dev.type, dev.latest && dev.latest.data));
  if (p.on) {
    const busy = S.busy.has(dev.device_id);
    p.on.disabled = p.off.disabled = busy;
    p.on.textContent = busy ? '처리 중…' : '켜기';
  }
  if (p.canvas) drawSpark(p.canvas, dev);
}

function drawSpark(canvas, dev) {
  const pts = S.series.get(dev.device_id) || [];
  const dpr = window.devicePixelRatio || 1;
  const w = canvas.clientWidth || 150;
  const h = canvas.clientHeight || 34;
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
  const x = (t) => ((t - (now - WINDOW_MS)) / WINDOW_MS) * (w - 2) + 1;
  const y = (v) => h - 3 - ((v - lo) / (hi - lo)) * (h - 6);
  if (thr !== undefined && thr >= lo && thr <= hi) {              // 경보 기준선 (점선)
    ctx.strokeStyle = 'rgba(194,65,12,.55)';
    ctx.setLineDash([3, 3]);
    ctx.beginPath(); ctx.moveTo(0, y(thr)); ctx.lineTo(w, y(thr)); ctx.stroke();
    ctx.setLineDash([]);
  }
  ctx.strokeStyle = dev.status === 'online' ? '#2f6fed' : '#9aa3b5';
  ctx.lineWidth = 1.5;
  ctx.beginPath();
  vis.forEach((p, i) => {
    const step = dev.type === 'vent';                              // on/off 는 계단 모양
    if (i === 0) ctx.moveTo(x(p.t), y(p.v));
    else {
      if (step) ctx.lineTo(x(p.t), y(vis[i - 1].v));
      ctx.lineTo(x(p.t), y(p.v));
    }
  });
  ctx.stroke();
}

function renderAlerts() {
  const ol = $('alerts');
  ol.textContent = '';
  if (!S.alerts.length) { ol.append(el('li', 'empty', '아직 경보가 없습니다')); return; }
  for (const a of S.alerts.slice(0, 60)) {
    const li = el('li', S.freshAlerts.has(a.alert_id) ? 'fresh' : '');
    const top = el('div', 'a-top');
    top.append(el('span', 'a-time', hms(a.created_at)), el('span', 'a-type', `${ALERT_LABEL[a.type] || a.type} · ${a.type}`),
      el('span', 'mono small', a.device_id), el('span', 'muted small', a.room || ''));
    li.append(top, el('div', 'a-msg', a.message || ''),
      el('div', 'muted small', `구간 시작 ${hms(a.started_at)} · ${a.alert_id}`));
    ol.append(li);
  }
  S.freshAlerts.clear();
}

function renderCommands() {
  const ol = $('commands');
  ol.textContent = '';
  if (!S.commands.length) { ol.append(el('li', 'empty', '아직 명령이 없습니다')); return; }
  for (const c of S.commands.slice(0, 15)) {
    const li = el('li');
    const top = el('div');
    top.append(el('span', 'mono', `${hms(c.requested_at)} `), el('span', null, `${c.device_id} ${c.action} → `),
      el('span', `c-result ${c.result || ''}`, c.result || '처리 중'), el('span', 'muted', ` (state=${c.state ?? '—'})`));
    li.append(top, el('div', 'muted small', `${c.cmd_id} · ${c.username || ''}`));
    ol.append(li);
  }
}

function renderSummary() {
  const counts = { online: 0, stale: 0, offline: 0 };
  for (const d of S.devices.values()) counts[d.status] = (counts[d.status] || 0) + 1;
  $('s-total').textContent = S.devices.size;
  $('s-online').textContent = counts.online;
  $('s-stale').textContent = counts.stale;
  $('s-offline').textContent = counts.offline;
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
    const tr = el('tr', d.status);
    const badge = el('span', 'badge ' + d.status, d.status);
    const tdStatus = el('td');
    tdStatus.append(badge);
    tr.append(el('td', 'mono', d.device_id), el('td', null, d.type), el('td', null, d.room), tdStatus,
      el('td', null, `${hms(d.last_seen)} (${ago(d.last_seen)})`), el('td', 'mono', d.latest ? d.latest.seq : '—'));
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
