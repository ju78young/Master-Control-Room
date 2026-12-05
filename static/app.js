'use strict';
/* SDI 주조정실 출력 감시 — PC/사내망 웹 화면.
   상태: /ws/state (JSON 1초) · 영상: /ws/video (채널 1바이트 + 시각 4바이트 + JPEG) */

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
const CH_COUNT = 8;
const FAULT_LABEL = { black: '블랙', freeze: '프리즈', nosignal: '무신호', mute: '무음', subtitle: '자막 정지', clip: '클리핑' };

const S = {
  data: null, settings: null, local: true, readOnly: false,
  view: 'multiview', drawer: null,
};
const canvases = {};   // ch -> [canvas...]
const cells = {};      // ch -> element
const nodes = {};      // ch -> element
const timelines = {};  // ch -> [60 segments]

/* ---------------- 셀·계통도 노드 구성 ---------------- */
function buildCells() {
  const grid = $('#multiview');
  grid.innerHTML = '';
  for (let ch = 1; ch <= CH_COUNT; ch++) {
    const el = document.createElement('div');
    el.className = 'cell';
    el.id = 'cell-' + ch;
    el.innerHTML = `
      <div class="cv">
        <canvas width="640" height="360"></canvas>
        <div class="cell-head">
          <span class="badge">CH${ch}</span>
          <span class="title"></span>
          <span class="role"></span>
        </div>
        <div class="wm" hidden></div>
        <div class="cell-foot">
          <span class="tc">--:--:--:--</span>
          <span class="st-text">정상</span>
        </div>
      </div>
      <div class="cell-info">
        <div class="i-node"></div>
        <div class="i-sub"></div>
        <div class="i-chips"></div>
        <div class="i-meters">
          <div class="vu">
            <div class="vu-row"><span class="lab">L</span><div class="vu-track"><div class="vu-fill"></div></div></div>
            <div class="vu-row"><span class="lab">R</span><div class="vu-track"><div class="vu-fill"></div></div></div>
          </div>
          <span class="db">--</span>
        </div>
        <div class="i-issue"></div>
        <div class="i-tl"><span class="tl-label">최근 60초</span><div class="tl"></div></div>
      </div>`;
    grid.appendChild(el);
    cells[ch] = el;
    canvases[ch] = [el.querySelector('canvas')];
    const tl = $('.tl', el);
    timelines[ch] = [];
    for (let i = 0; i < 60; i++) {
      const b = document.createElement('i');
      tl.appendChild(b);
      timelines[ch].push(b);
    }
    el.addEventListener('click', () => openLive(ch));
  }
}

function buildNodes() {
  for (let ch = 1; ch <= CH_COUNT; ch++) {
    const el = document.getElementById('node-' + ch);
    if (!el) continue;
    el.innerHTML = `
      <div class="node-head"><span class="badge">CH${ch}</span><span class="title"></span><span class="role"></span></div>
      <div class="node-body">
        <div class="node-txt">
          <div class="node-sub"></div>
          <div class="node-cause" hidden></div>
        </div>
        <canvas class="node-canvas" width="640" height="360"></canvas>
      </div>
      <div class="node-foot"><span class="tc">--:--:--:--</span><span class="aud">-</span></div>`;
    nodes[ch] = el;
    canvases[ch].push(el.querySelector('canvas'));
    el.addEventListener('click', () => openLive(ch));
  }
}

/* ---------------- 렌더 ---------------- */
const pct = db => Math.max(0, Math.min(100, ((Number(db) + 60) / 60) * 100));
const ST_COLOR = { ok: '#3ddc84', warn: '#ffc53d', fault: '#ff4d4f' };
const TL_COLOR = { ok: '#1d5c3f', warn: '#7d6018', fault: '#a02a2e' };

function issueText(ch) {
  const is = ch.issues || [];
  return is.length ? is.map(i => `${i.label} ${Number(i.sec).toFixed(1)}초`).join(' · ') : '';
}
function primaryIssue(ch) {
  // 1등급 > 2등급 > 경고(0) — 경고가 1·2등급을 덮지 않게 등급 순위로 정렬한다.
  const rank = g => (g === 1 ? 0 : g === 2 ? 1 : 2);
  return (ch.issues || []).slice().sort((a, b) => rank(a.grade) - rank(b.grade))[0] || null;
}
function causeFor(ch) {
  const inc = (S.data?.incidents || []).find(i => i.ch === ch && i.status === '진행');
  return inc ? inc.verdict.cause : '';
}

function render() {
  const d = S.data;
  if (!d) return;
  $('#n-ok').textContent = d.summary.ok ?? 0;
  $('#n-warn').textContent = d.summary.warn ?? 0;
  $('#n-fault').textContent = d.summary.fault ?? 0;
  $('#live-dot').style.background = d.summary.fault > 0 ? 'var(--fault)'
    : (d.summary.warn > 0 ? 'var(--warn)' : 'var(--ok)');
  $('#b-time').textContent = (d.server_time || '').slice(11, 19);

  for (const ch of d.channels) {
    renderCell(ch);
    renderNode(ch);
  }
  renderBanner(d.latest_incident);
  if (S.drawer === 'history') renderHistory();
  drawLinks();
}

function renderCell(ch) {
  const el = cells[ch.ch];
  if (!el) return;
  const p = primaryIssue(ch);
  el.className = 'cell ' + ch.status;
  el.style.setProperty('--st', ST_COLOR[ch.status]);
  el.title = `${ch.badge} ${ch.title}\n${ch.node}\n${ch.sub}\n소스: ${ch.source || '-'}`;

  $('.badge', el).textContent = ch.badge;
  $('.title', el).textContent = ch.title;
  const role = $('.role', el);
  role.textContent = ch.role;
  role.className = 'role' + (ch.role === '예비' ? ' spare' : '');
  $('.tc', el).textContent = ch.timecode;
  $('.st-text', el).textContent = p ? p.label : (ch.status === 'warn' ? '주의' : '정상');

  const wm = $('.wm', el);
  if (p) {
    wm.hidden = false;
    wm.textContent = (ch.forced && ch.forced.length ? '[시험] ' : '') + p.label;
    wm.className = 'wm' + (p.grade === 2 ? ' amber' : '');
  } else if (!ch.signal) {
    wm.hidden = false; wm.textContent = '신호 대기'; wm.className = 'wm amber';
  } else wm.hidden = true;

  $('.i-node', el).textContent = ch.node;
  $('.i-sub', el).textContent = ch.sub;
  $('.i-chips', el).innerHTML = ch.watch.map(w => `<span>${w}</span>`).join('');

  const a = (ch.metrics || {}).audio || {};
  const fill = $$('.vu-fill', el);
  fill[0].style.width = ch.audio_available ? pct(a.l_db) + '%' : '0%';
  fill[1].style.width = ch.audio_available ? pct(a.r_db) + '%' : '0%';
  const isLoud = (ch.title || '').includes('라우드니스');
  $('.db', el).textContent = ch.audio_available
    ? (isLoud && a.lufs != null ? a.lufs + ' LUFS' : (a.l_db ?? -120) + ' dB')
    : 'AUDIO –';

  const iss = $('.i-issue', el);
  if (p) {
    iss.className = 'i-issue bad' + (p.grade === 2 ? ' amber' : '');
    iss.textContent = `${ch.forced && ch.forced.length ? '[시험] ' : ''}${p.label} ${Number(p.sec).toFixed(1)}초 — ${causeFor(ch.ch) || ch.node}`;
  } else {
    iss.className = 'i-issue';
    iss.textContent = `정상 · ${ch.fps}p · ${ch.source || '소스 없음'}`;
  }

  const segs = timelines[ch.ch];
  if (segs) {
    for (let i = 0; i < segs.length - 1; i++) segs[i].style.background = segs[i + 1].style.background || TL_COLOR.ok;
    segs[segs.length - 1].style.background = TL_COLOR[ch.status] || TL_COLOR.ok;
  }
}

function renderNode(ch) {
  const nd = nodes[ch.ch];
  if (!nd) return;
  const p = primaryIssue(ch);
  nd.className = 'node ' + ch.status + (ch.ch === 3 ? ' sp' : '');
  nd.style.setProperty('--st', ST_COLOR[ch.status]);
  $('.badge', nd).textContent = ch.badge;
  $('.title', nd).textContent = ch.title;
  const role = $('.role', nd);
  role.textContent = ch.role;
  role.className = 'role' + (ch.role === '예비' ? ' spare' : '');
  $('.node-sub', nd).textContent = ch.sub;
  $('.tc', nd).textContent = ch.timecode;
  const a = (ch.metrics || {}).audio || {};
  $('.aud', nd).textContent = ch.audio_available
    ? (a.lufs != null ? a.lufs + ' LUFS' : (a.l_db ?? '') + ' dB')
    : (ch.metrics?.luma != null ? '휘도 ' + Math.round(ch.metrics.luma) : '');
  const cause = $('.node-cause', nd);
  if (p) {
    cause.hidden = false;
    cause.className = 'node-cause' + (p.grade === 2 ? ' warn' : '');
    cause.textContent = `${p.label} ${Number(p.sec).toFixed(1)}초` + (causeFor(ch.ch) ? ` · ${causeFor(ch.ch)}` : '');
  } else cause.hidden = true;
}

function renderBanner(inc) {
  const b = $('#banner'), btn = $('#btn-clip');
  if (!inc) {
    b.className = 'banner ok';
    $('#b-grade').textContent = '정상';
    const n = S.data?.today_count || 0;
    $('#b-text').textContent = n ? `모든 채널 정상 — 오늘 장애 ${n}건 (이력 참조)` : '모든 채널 정상 — 최근 이상 없음';
    btn.hidden = true;
    return;
  }
  b.className = 'banner ' + (inc.grade === 1 ? 'fault' : inc.grade === 2 ? 'warn' : 'ok');
  $('#b-grade').textContent = inc.grade === 1 ? '1등급' : inc.grade === 2 ? '2등급' : '경고';
  const v = inc.verdict || {};
  const mark = inc.test ? '[시험] ' : '';
  $('#b-text').innerHTML =
    `<b>${mark}${inc.badge} ${inc.title}</b> · ${inc.label_display || inc.label} ${inc.duration_sec}초 · ${v.chain || ''} ` +
    `→ <span class="cause">${v.cause || ''}</span> / ${v.note || ''} ` +
    `<span class="act">· 조치: ${v.action || ''}</span>`;
  if (inc.media && inc.media.clip) { btn.hidden = false; btn.onclick = () => openClip(inc); }
  else btn.hidden = true;
}

/* ---------------- 계통도 연결선 ---------------- */
function anchor(el, side, host, frac) {
  const r = el.getBoundingClientRect();
  const h = host.getBoundingClientRect();
  const p = { x: r.left - h.left, y: r.top - h.top, w: r.width, h: r.height };
  const f = frac == null ? 0.5 : frac;
  if (side === 'r') return { x: p.x + p.w, y: p.y + p.h * f };
  if (side === 'l') return { x: p.x, y: p.y + p.h * f };
  if (side === 'b') return { x: p.x + p.w * f, y: p.y + p.h };
  return { x: p.x + p.w * f, y: p.y };
}
function curve(a, b, vertical) {
  if (vertical) {
    const dy = Math.max(14, (b.y - a.y) * 0.5);
    return `M${a.x},${a.y} C${a.x},${a.y + dy} ${b.x},${b.y - dy} ${b.x},${b.y}`;
  }
  const dx = Math.max(12, (b.x - a.x) * 0.45);
  return `M${a.x},${a.y} C${a.x + dx},${a.y} ${b.x - dx},${b.y} ${b.x},${b.y}`;
}
const EDGES = [
  { a: 1, b: 2, dir: 'h', kind: 'main', label: 'MAIN', ly: -16 },
  { a: 2, b: 3, dir: 'v', kind: 'spare', label: '예비', lx: -9 },
  { a: 2, b: 4, dir: 'h', kind: 'main' },
  { a: 3, b: 5, dir: 'h', kind: 'spare', label: 'SUB', ly: -15 },
  { a: 4, b: 6, dir: 'h', kind: 'main' },
  { a: 5, b: 7, dir: 'h', kind: 'spare' },
  { a: 6, b: 8, dir: 'h', kind: 'main', y2: 0.32 },
  { a: 7, b: 8, dir: 'h', kind: 'main', y2: 0.68 },
];

/* 화살표 색 — 정상은 밝은 녹색(MAIN)·청록(예비), 주의는 노랑, 장애 구간은 굵은 빨강 */
const LINK_STYLE = {
  ok: { main: '#2ff0a3', spare: '#38dbe8', w: 3.6, marker: 'ar-ok' },
  warn: { main: '#ffc53d', spare: '#ffb020', w: 4.2, marker: 'ar-warn' },
  fault: { main: '#ff3b3b', spare: '#ff3b3b', w: 5.4, marker: 'ar-fault' },
};

function drawLinks() {
  const svg = $('#links');
  if (!svg || $('#diagram').hidden) return;
  const box = svg.getBoundingClientRect();      // SVG 좌표계 기준(패딩 영향 없음)
  if (box.width < 10) return;
  const st = ch => S.data?.channels?.find(c => c.ch === ch)?.status || 'ok';
  // 상태·크기가 그대로면 다시 그리지 않는다 — 1초마다 다시 그리면 흐름 애니메이가 끊긴다.
  const sig = EDGES.map(e => `${st(e.a)}${st(e.b)}`).join(',') + `|${Math.round(box.width)}x${Math.round(box.height)}`;
  if (sig === drawLinks._sig) return;
  drawLinks._sig = sig;
  svg.setAttribute('viewBox', `0 0 ${box.width} ${box.height}`);
  const head = (id, fill, scale) =>
    `<marker id="${id}" viewBox="0 0 10 10" refX="8.5" refY="5" markerWidth="${scale}" ` +
    `markerHeight="${scale}" markerUnits="strokeWidth" orient="auto-start-reverse">` +
    `<path d="M0,0 L10,5 L0,10 z" fill="${fill}"/></marker>`;
  const parts = ['<defs>' +
    head('ar-ok', '#2ff0a3', 3.4) + head('ar-spare', '#38dbe8', 3.4) +
    head('ar-warn', '#ffc53d', 3.2) + head('ar-fault', '#ff3b3b', 3.0) +
    '<filter id="glow" x="-50%" y="-50%" width="200%" height="200%">' +
    '<feGaussianBlur stdDeviation="2.6" result="b"/><feMerge>' +
    '<feMergeNode in="b"/><feMergeNode in="SourceGraphic"/></feMerge></filter>' +
    '</defs>'];
  const lfs = box.width < 900 ? 9.6 : 11.5;     // 좁은 화면에서는 홈에 맞게 작게
  const label = (x, y, text, color, anchor) =>
    `<text x="${x}" y="${y}" fill="${color}" font-size="${lfs}" font-weight="800" ` +
    `letter-spacing="1" text-anchor="${anchor || 'middle'}" paint-order="stroke" ` +
    `stroke="#05080b" stroke-width="3.2" stroke-linejoin="round" ` +
    `style="pointer-events:none">${text}</text>`;
  for (const e of EDGES) {
    const ea = nodes[e.a], eb = nodes[e.b];
    if (!ea || !eb) continue;
    const level = [st(e.a), st(e.b)].includes('fault') ? 'fault'
      : [st(e.a), st(e.b)].includes('warn') ? 'warn' : 'ok';
    const a = anchor(ea, e.dir === 'h' ? 'r' : 'b', svg);
    const b = anchor(eb, e.dir === 'h' ? 'l' : 't', svg, e.y2);
    const s = LINK_STYLE[level];
    const color = level === 'ok' ? (e.kind === 'spare' ? s.spare : s.main) : s.main;
    const marker = level === 'ok' && e.kind === 'spare' ? 'ar-spare' : s.marker;
    const d = curve(a, b, e.dir === 'v');
    const fx = level === 'fault' ? ' filter="url(#glow)"' : '';
    // 바탕선 — 굵고 밝게. 장애 구간은 빨간 빛을 둘러 강조한다.
    parts.push(`<path d="${d}" fill="none" stroke="${color}" stroke-width="${s.w}" ${fx}
      stroke-linecap="round" ${e.kind === 'spare' ? 'stroke-dasharray="16 9"' : ''}
      marker-end="url(#${marker})"/>`);
    // 흐르는 점선 — 신호가 어느 쪽으로 가는지 한눈에 보이게 한다.
    parts.push(`<path class="link-pulse" d="${d}" fill="none" stroke="#ffffff"
      stroke-opacity="${level === 'ok' ? 0.55 : 0.35}" stroke-width="1.5"
      stroke-linecap="round" stroke-dasharray="3 30"/>`);
    if (e.label) {
      const mx = (a.x + b.x) / 2 + (e.lx || 0);
      const my = (a.y + b.y) / 2 + (e.ly || 0);
      const col = level === 'fault' ? '#ff6b6b'
        : (e.kind === 'spare' ? '#7ee8f5' : '#5cf7b6');
      parts.push(label(mx, e.dir === 'v' ? my + 4 : my, e.label, col,
                       e.dir === 'v' ? 'end' : 'middle'));
    }
  }
  svg.innerHTML = parts.join('');
}

/* ---------------- 영상 ---------------- */
function drawFrame(ch, bmp) {
  for (const cv of canvases[ch] || []) {
    const ctx = cv.getContext('2d');
    ctx.drawImage(bmp, 0, 0, cv.width, cv.height);
  }
}
function connectVideo() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const ws = new WebSocket(`${proto}://${location.host}/ws/video`);
  ws.binaryType = 'arraybuffer';
  ws.onmessage = async ev => {
    const buf = ev.data;
    if (!buf || buf.byteLength < 10) return;
    const ch = new Uint8Array(buf, 0, 1)[0];
    const blob = new Blob([new Uint8Array(buf, 5)], { type: 'image/jpeg' });
    try {
      const bmp = await createImageBitmap(blob);
      drawFrame(ch, bmp);
      bmp.close && bmp.close();
    } catch (e) {
      const img = new Image();
      img.onload = () => { drawFrame(ch, img); URL.revokeObjectURL(img.src); };
      img.src = URL.createObjectURL(blob);
    }
  };
  ws.onclose = () => setTimeout(connectVideo, 1500);
  ws.onerror = () => ws.close();
}
function connectState() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const ws = new WebSocket(`${proto}://${location.host}/ws/state`);
  ws.onmessage = ev => { try { S.data = JSON.parse(ev.data); render(); } catch (e) { } };
  ws.onclose = () => setTimeout(async () => { await fetchState(); connectState(); }, 1500);
  ws.onerror = () => ws.close();
}
async function fetchState() {
  try { S.data = await (await fetch('/api/state', { cache: 'no-store' })).json(); render(); } catch (e) { }
}

/* ---------------- 보기 전환 ---------------- */
function setView(v) {
  S.view = v;
  $('#multiview').hidden = v !== 'multiview';
  $('#diagram').hidden = v !== 'diagram';
  $('#tag-multiview').hidden = v !== 'multiview';
  $('#tag-diagram').hidden = v !== 'diagram';
  $('#brand-title').textContent = v === 'diagram'
    ? '주조정실 SDI 입출력 계통도' : '주조정실 SDI 8채널 멀티뷰어';
  $$('#view-tabs .tab').forEach(b => {
    const on = b.dataset.view === v;
    b.classList.toggle('on', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  if (v === 'diagram') requestAnimationFrame(() => setTimeout(drawLinks, 30));
  // 보기 선택은 이 기기에서만 유지한다(새로고침해도 그대로, 다른 PC 화면은 그대로).
  try { localStorage.setItem('sdi.view', v); } catch (e) { }
}

/* ---------------- 드로어 ---------------- */
function openDrawer(panel) {
  S.drawer = panel;
  const d = $('#drawer');
  d.hidden = false; $('#scrim').hidden = false;
  requestAnimationFrame(() => d.classList.add('open'));
  switchPanel(panel);
}
function closeDrawer() {
  const d = $('#drawer');
  d.classList.remove('open');
  setTimeout(() => { d.hidden = true; $('#scrim').hidden = true; S.drawer = null; }, 180);
}
function switchPanel(p) {
  S.drawer = p;
  $$('.panel').forEach(x => x.classList.toggle('on', x.id === 'panel-' + p));
  $$('.dtab').forEach(b => b.classList.toggle('on', b.dataset.panel === p));
  if (p === 'fault') renderFaultPanel();
  if (p === 'input') renderInputPanel();
  if (p === 'channels') renderChannelPanel();
  if (p === 'history') renderHistory();
  if (p === 'settings') renderSettings();
}

function renderFaultPanel() {
  const p = $('#panel-fault');
  if (!S.data) return;
  const rows = S.data.channels.map(ch => {
    const kinds = ['black', 'freeze', 'nosignal', 'mute', 'clip'].concat(
      ['CH4', 'CH5'].includes(ch.badge) ? ['subtitle'] : []);
    const chips = kinds.map(k =>
      `<button class="chip ${ch.forced.includes(k) ? 'on' : ''}" data-ch="${ch.ch}" data-kind="${k}">${FAULT_LABEL[k]}</button>`).join('');
    return `<div class="fault-row"><span class="nm"><b>${ch.badge}</b>${ch.title}</span>${chips}</div>`;
  }).join('');
  p.innerHTML = `<h4>강제 장애 주입 (시연)</h4>
    <p class="note">캡처 카드 없이 정상 영상만으로 블랙·프리즈·무음·무신호를 만들어 판정·배너·클립·텔레그램을 시험합니다. 실제 수신 신호에는 영향을 주지 않습니다. 주입한 장애로 생긴 알림·배너·이력에는 <b>[시험]</b> 표시가 붙습니다.</p>
    ${rows}
    <div style="margin-top:12px"><button class="btn" id="fault-clear">전체 해제</button></div>`;
  $$('#panel-fault .chip').forEach(b => b.onclick = async () => {
    const on = !b.classList.contains('on');
    b.classList.toggle('on', on);
    await fetch(`/api/channels/${b.dataset.ch}/fault`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ kind: b.dataset.kind, on })
    });
  });
  const clr = $('#fault-clear');
  if (clr) clr.onclick = async () => { await fetch('/api/faults/clear', { method: 'POST' }); renderFaultPanel(); };
}

function renderChannelPanel() {
  const p = $('#panel-channels');
  if (!S.data) return;
  p.innerHTML = `<h4>채널 이름·소스</h4>
    <p class="note">제목·부제를 고치면 멀티뷰어·계통도·알림·리포트에 바로 반영됩니다. 소스는 테스트 영상 경로 또는 <code>decklink:0</code>(향후 확장)입니다.</p>
    ${S.data.channels.map(ch => `
      <div class="chan-row">
        <div class="bl"><span class="bd">${ch.badge}</span></div>
        <div>
          <input data-ch="${ch.ch}" data-k="title" value="${escapeAttr(ch.title)}" maxlength="40" aria-label="${ch.badge} 제목">
          <input data-ch="${ch.ch}" data-k="sub" value="${escapeAttr(ch.sub)}" maxlength="60" aria-label="${ch.badge} 부제">
          <div class="src" title="${escapeAttr(ch.source)}">${ch.source || '소스 없음'}</div>
          <div class="inline" style="margin-top:4px">
            <button class="btn small" data-src="${ch.ch}">소스 지정</button>
            <button class="btn small" data-reset="${ch.ch}">제목 초기화</button>
          </div>
        </div>
      </div>`).join('')}
    <div class="field" style="margin-top:10px">
      <label>폴더 일괄 매핑 (파일 이름 순서대로 CH1~CH8)</label>
      <div class="inline"><input id="map-folder" placeholder="예: D:\\SDI_samples"><button class="btn small" id="map-go">매핑</button></div>
      <div class="msg" id="map-msg"></div>
    </div>`;
  $$('#panel-channels input[data-k]').forEach(inp => {
    inp.onchange = async () => {
      const body = {}; body[inp.dataset.k] = inp.value;
      await fetch(`/api/channels/${inp.dataset.ch}/meta`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
      });
      fetchState();
    };
  });
  $$('#panel-channels [data-src]').forEach(b => b.onclick = async () => {
    const ch = b.dataset.src;
    const cur = S.data.channels.find(c => c.ch === +ch)?.source || '';
    const path = prompt(`CH${ch} 영상 파일 경로`, cur);
    if (!path) return;
    const r = await fetch(`/api/channels/${ch}/source`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ path })
    });
    if (!r.ok) alert((await r.json()).detail || '소스 변경 실패');
  });
  $$('#panel-channels [data-reset]').forEach(b => b.onclick = async () => {
    await fetch(`/api/channels/${b.dataset.reset}/reset`, { method: 'POST' });
    fetchState();
  });
  const go = $('#map-go');
  if (go) go.onclick = async () => {
    const folder = $('#map-folder').value.trim();
    if (!folder) return;
    const r = await fetch('/api/channels/map', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ folder })
    });
    const msg = $('#map-msg');
    if (r.ok) {
      const j = await r.json();
      msg.className = 'msg';
      msg.textContent = '매핑 완료: ' + Object.entries(j.mapped).map(([k, v]) => `CH${k}=${v}`).join(', ');
    } else { msg.className = 'msg err'; msg.textContent = (await r.json()).detail || '실패'; }
  };
}

function renderHistory() {
  const p = $('#panel-history');
  const incs = S.data?.incidents || [];
  if (!incs.length) { p.innerHTML = '<h4>장애 이력</h4><p class="note">오늘 기록된 장애가 없습니다.</p>'; return; }
  p.innerHTML = `<h4>장애 이력 (오늘 · 최근 30건)</h4><div class="hist">${incs.map(i => {
    const g = i.grade === 1 ? 'g1' : i.grade === 2 ? 'g2' : 'g0';
    const cls = i.grade === 1 ? '1등급' : i.grade === 2 ? '2등급' : '경고';
    return `<div class="hcard">
      <div class="h1"><span class="${g}">${cls}</span><b>${i.started_at.slice(11, 19)}</b>
        <span style="color:#9fb0bf">${i.test ? '[시험] ' : ''}${i.badge} ${i.title}</span>
        <span style="margin-left:auto;color:${i.status === '진행' ? '#ff9a9b' : '#7e8d9b'}">${i.status} ${i.duration_sec}초</span></div>
      <div class="h2">${i.label_display || i.label} · ${i.verdict.cause} / ${i.verdict.note}<br>조치: ${i.verdict.action}</div>
      <div class="acts">
        ${i.media.clip ? `<a href="#" data-clip="${i.id}">클립</a>` : ''}
        ${i.media.snapshot ? `<a href="${i.media.snapshot}" target="_blank" rel="noopener">스냅샷</a>` : ''}
        ${i.media.graph ? `<a href="${i.media.graph}" target="_blank" rel="noopener">그래프</a>` : ''}
      </div></div>`;
  }).join('')}</div>`;
  $$('#panel-history [data-clip]').forEach(a => a.onclick = e => {
    e.preventDefault();
    const inc = incs.find(i => i.id === a.dataset.clip);
    if (inc) openClip(inc);
  });
}

function renderSettings() {
  const s = S.settings;
  if (!s) { $('#panel-settings').innerHTML = '<p class="note">설정을 불러오는 중…</p>'; return; }
  const tg = s.telegram;
  $('#panel-settings').innerHTML = `
    <h4>텔레그램 장애 알림</h4>
    <div class="field"><label>Bot Token</label><input id="tg-token" value="${escapeAttr(tg.bot_token === '***' ? '' : tg.bot_token)}" placeholder="123456:ABC-DEF…"></div>
    <div class="field"><label>Chat ID</label>
      <div class="inline"><input id="tg-chat" value="${escapeAttr(tg.chat_id)}" placeholder="-1001234567890">
        <button class="btn small" id="tg-find">최근 메시지에서 조회</button></div>
      <div class="msg" id="tg-msg"></div>
    </div>
    <div class="field"><label>알림 등급</label>
      <select id="tg-grade">
        <option value="1" ${tg.min_grade == 1 ? 'selected' : ''}>1등급만</option>
        <option value="2" ${tg.min_grade == 2 ? 'selected' : ''}>1·2등급</option>
        <option value="3" ${tg.min_grade == 3 ? 'selected' : ''}>경고까지</option>
      </select></div>
    <div class="inline" style="margin-bottom:10px">
      <label style="font-size:10px;color:#7e8d9b"><input type="checkbox" id="tg-photo" ${tg.send_photo ? 'checked' : ''}> 스냅샷</label>
      <label style="font-size:10px;color:#7e8d9b"><input type="checkbox" id="tg-video" ${tg.send_video ? 'checked' : ''}> 20초 클립</label>
    </div>
    <div class="inline"><button class="btn" id="tg-save">저장</button>
      <button class="btn small" id="tg-t1">테스트 문자</button>
      <button class="btn small" id="tg-t2">테스트 사진</button>
      <button class="btn small" id="tg-t3">테스트 클립</button></div>
    <div class="msg" id="tg-result"></div>

    <h4 style="margin-top:18px">사내망 접속</h4>
    <div class="qrbox"><img id="qr-img" src="/qr.png" alt="접속 QR">
      <div><div class="kv">${s.web_url || ''}</div>
      <div class="note" style="margin:6px 0 0">휴대폰·태블릿 브라우저에서 주소 입력 또는 QR 촬영. 설치 없이 열리며 원격은 읽기 전용입니다.</div></div></div>

    <h4 style="margin-top:18px">운영</h4>
    <div class="note">버전 ${S.data?.version || ''} · 클립 보관 ${s.retention_days}일 · 상태 갱신 1초 · 영상 WebSocket 8채널 다중화</div>
    <div class="inline"><button class="btn small" id="open-report">오늘 일일 리포트</button>
      <button class="btn small" id="open-input">입력 구성(DeckLink)</button></div>`;
  $('#qr-img').src = '/qr.png?t=' + Date.now();

  $('#tg-save').onclick = async () => {
    const body = { telegram: {
      bot_token: $('#tg-token').value.trim(),
      chat_id: $('#tg-chat').value.trim(),
      min_grade: Number($('#tg-grade').value),
      send_photo: $('#tg-photo').checked,
      send_video: $('#tg-video').checked,
    }};
    const r = await fetch('/api/settings', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    const m = $('#tg-result');
    m.className = 'msg'; m.textContent = r.ok ? '저장했습니다.' : '저장 실패';
    await loadSettings();
  };
  $('#tg-find').onclick = async () => {
    const m = $('#tg-msg');
    m.className = 'msg'; m.textContent = '조회 중…';
    const token = $('#tg-token').value.trim();
    const j = await (await fetch('/api/telegram/updates?token=' + encodeURIComponent(token))).json();
    if (!j.ok || !(j.chats || []).length) {
      m.className = 'msg err';
      m.textContent = j.error || '최근 메시지가 없습니다. 봇에게 아무 메시지나 보낸 뒤 다시 시도하세요.';
      return;
    }
    m.className = 'msg';
    m.innerHTML = j.chats.map(c => `<a href="#" data-chat="${escapeAttr(c.chat_id)}" style="color:#7ec9f0">${escapeAttr(c.name)} (${escapeAttr(c.chat_id)})</a>`).join('<br>');
    $$('#tg-msg [data-chat]').forEach(a => a.onclick = e => {
      e.preventDefault(); $('#tg-chat').value = a.dataset.chat; m.textContent = 'Chat ID를 채웠습니다. 저장을 누르세요.';
    });
  };
  const test = async kind => {
    const m = $('#tg-result');
    m.className = 'msg'; m.textContent = '발송 중…';
    const j = await (await fetch('/api/telegram/test', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ kind })
    })).json();
    const res = j.result || {};
    m.className = 'msg' + (res.ok ? '' : ' err');
    m.textContent = res.ok ? `발송 완료 (${j.mode})` : `실패: ${res.error || res.description || '토큰·Chat ID 확인'}`;
  };
  $('#tg-t1').onclick = () => test('text');
  $('#tg-t2').onclick = () => test('photo');
  $('#tg-t3').onclick = () => test('video');
  $('#open-report').onclick = () => window.open('/api/report', '_blank');
  $('#open-input').onclick = () => switchPanel('input');
}

function escapeAttr(s) {
  return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
}

/* ---------------- 입력 (파일 / DeckLink) ---------------- */
async function scanDecklink() {
  const m = $('#in-status');
  if (m) { m.className = 'msg'; m.textContent = '장치 검색 중…'; }
  try {
    const j = await (await fetch('/api/decklink/devices', { cache: 'no-store' })).json();
    S.dl = S.dl || {};
    S.dl.devices = j.devices || [];
    S.dl.ffmpeg = j.ffmpeg;
    S.dl.error = j.error || '';
    if (m) {
      m.className = 'msg' + (j.ok ? '' : ' err');
      m.textContent = j.ok ? `장치 ${j.devices.length}개 발견 · FFmpeg ${j.ffmpeg}` : (j.error || '장치 없음');
    }
    renderInputPanel();
  } catch (e) {
    if (m) { m.className = 'msg err'; m.textContent = '검색 요청 실패'; }
  }
}

function renderInputPanel() {
  const p = $('#panel-input');
  if (!S.data) return;
  const dl = S.dl || {};
  const devices = dl.devices || [];
  const fmt = [
    ['Hi59', '1080i59.94'], ['Hp59', '1080p59.94'], ['Hi50', '1080i50'], ['Hp50', '1080p50'],
    ['Hp30', '1080p30'], ['Hp25', '1080p25'], ['Hp24', '1080p24'], ['ntsc', '525i59.94'], ['pal', '625i50'],
  ];
  const row = ch => {
    const devOpts = ['<option value="">장치 선택</option>'].concat(
      devices.map((d, i) => `<option value="${escapeAttr(d.name)}" ${ch.device === d.name ? 'selected' : ''}>${escapeAttr(d.name)}</option>`)
    ).join('');
    const fmtOpts = fmt.map(([c, l]) =>
      `<option value="${c}" ${ch.format === c ? 'selected' : ''}>${l}</option>`).join('');
    return `<div class="in-row">
      <div class="in-h"><span class="bd">${ch.badge}</span><b>${ch.title}</b>
        <span class="st ${ch.mode === 'decklink' ? 'dl' : ''}">${ch.mode === 'decklink' ? 'SDI' : '파일'}</span></div>
      <div class="in-ctl">
        <select data-in-mode="${ch.ch}">
          <option value="file" ${ch.mode !== 'decklink' ? 'selected' : ''}>테스트 영상 파일</option>
          <option value="decklink" ${ch.mode === 'decklink' ? 'selected' : ''}>DeckLink SDI</option>
        </select>
        <select data-in-fmt="${ch.ch}">${fmtOpts}</select>
        <select data-in-dev="${ch.ch}" ${ch.mode === 'decklink' ? '' : 'disabled'}>${devOpts}</select>
        <input class="dev-name" data-in-devname="${ch.ch}" value="${escapeAttr(ch.device || '')}"
          placeholder="장치명 직접 입력 (예: DeckLink SDI Micro)" ${ch.mode === 'decklink' ? '' : 'disabled'}>
        <button class="btn small" data-in-apply="${ch.ch}" ${ch.mode === 'decklink' ? '' : 'disabled'}>적용</button>
      </div>
      <div class="in-src">${ch.mode === 'decklink' ? (ch.device || '장치 미지정') : (ch.source || '소스 없음')}</div>
    </div>`;
  };
  p.innerHTML = `<h4>입력 모드 — 테스트 영상 / DeckLink SDI</h4>
    <p class="note">지금은 <b>테스트 영상</b>으로 동작합니다. 맥미니에 DeckLink Quad 2를 연결하고
      Blackmagic Desktop Video와 decklink가 켜진 FFmpeg를 설치한 뒤, 채널별 모드를 <b>DeckLink SDI</b>로
      바꾸면 코드 수정 없이 실신호 8채널 감시로 전환됩니다.</p>
    <div class="field"><label>FFmpeg 경로 (비우면 자동 탐색)</label>
      <div class="inline"><input id="in-ffmpeg" value="${escapeAttr(S.settings?.decklink?.ffmpeg_path || '')}" placeholder="예: /opt/homebrew/bin/ffmpeg">
      <button class="btn small" id="in-scan">장치 검색</button></div>
      <div class="msg" id="in-status">${dl.error ? escapeAttr(dl.error) : (dl.devices ? '장치 ' + dl.devices.length + '개' : '장치 검색을 눌러 DeckLink를 찾으세요')}</div>
    </div>
    <div style="display:flex;gap:6px;margin:8px 0 12px">
      <button class="btn small" id="in-all-file">전체 테스트 영상</button>
      <button class="btn small" id="in-all-dl">전체 DeckLink</button>
    </div>
    <div class="field" style="margin:0 0 12px">
      <label>소스 불러오기 — 파일 경로 · 유튜브 · 스트림 URL</label>
      <div class="inline">
        <input id="in-url" placeholder="https://www.youtube.com/watch?v=… · https://…/live.m3u8 · D:\\영상.mp4">
        <select id="in-url-ch">
          <option value="all">8채널 모두</option>
          ${[1, 2, 3, 4, 5, 6, 7, 8].map(n => `<option value="${n}">CH${n}</option>`).join('')}
        </select>
        <button class="btn small" id="in-url-go">불러오기</button>
      </div>
      <div class="msg" id="in-url-msg">유튜브·페이지 주소는 yt-dlp로 실제 스트림 주소를 뽑아 연결합니다. 그 주소는 몇 시간 뒤 만료되므로 그때 다시 <b>불러오기</b>를 누르면 됩니다.</div>
    </div>
    ${S.data.channels.map(row).join('')}
    <p class="note" style="margin-top:10px">포트 순서는 설정의 장치 이름 순서(SDI 1~8)와 같습니다.
      예: DeckLink Quad 2 → “DeckLink Quad (1)” … “DeckLink Quad (8)”.<br>
      장치 목록에 없는 이름(예: <code>DeckLink SDI Micro</code>)은 <b>장치명 직접 입력</b> 칸에
      그대로 입력하고 적용을 누르면 됩니다.</p>`;

  $('#in-scan').onclick = async () => {
    const path = $('#in-ffmpeg').value.trim();
    await fetch('/api/settings', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ decklink: { ffmpeg_path: path } })
    });
    await loadSettings();
    scanDecklink();
  };

  $('#in-url-go').onclick = async () => {
    const v = $('#in-url').value.trim();
    const msg = $('#in-url-msg');
    if (!v) { msg.className = 'msg err'; msg.textContent = '주소나 경로를 입력하세요'; return; }
    const ch = $('#in-url-ch').value;
    msg.className = 'msg';
    msg.textContent = '불러오는 중… (유튜브 주소는 몇 초 걸립니다)';
    let r, j;
    try {
      if (ch === 'all') {
        r = await fetch('/api/channels/sources', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ sources: Array(8).fill(v) })
        });
      } else {
        r = await fetch(`/api/channels/${ch}/source`, {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ path: v })
        });
      }
      j = await r.json();
    } catch (e) {
      msg.className = 'msg err'; msg.textContent = '요청 실패 — 서버 연결을 확인하세요'; return;
    }
    if (!r.ok) { msg.className = 'msg err'; msg.textContent = j.detail || '불러오기 실패'; return; }
    msg.className = 'msg ok';
    const note = j.note ? `${j.note} · ` : '';
    msg.textContent = ch === 'all'
      ? `${note}8채널 적용` + (j.errors && j.errors.length ? ` · 실패 ${j.errors.length}건: ${j.errors[0]}` : '')
      : `${note}CH${j.ch} 적용 완료`;
    fetchState();
  };

  const applyOne = async (ch) => {
    const mode = $(`select[data-in-mode="${ch}"]`).value;
    const typed = ($(`input[data-in-devname="${ch}"]`)?.value || '').trim();
    const device = typed || $(`select[data-in-dev="${ch}"]`).value;
    const format_code = $(`select[data-in-fmt="${ch}"]`).value;
    const r = await fetch(`/api/channels/${ch}/input`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mode, device, format_code })
    });
    if (!r.ok) alert((await r.json()).detail || '적용 실패');
    fetchState();
  };
  $$('#panel-input select[data-in-mode]').forEach(sel => sel.onchange = async () => {
    const ch = sel.dataset.inMode;
    if (sel.value === 'decklink' && !(S.dl?.devices || []).length) await scanDecklink();
    const dev = $(`select[data-in-dev="${ch}"]`);
    const typed = $(`input[data-in-devname="${ch}"]`);
    if (sel.value === 'decklink' && !dev.value && !typed.value.trim() && (S.dl?.devices || []).length) {
      const guess = S.dl.devices[Math.min(+ch - 1, S.dl.devices.length - 1)].name;
      dev.value = guess;
      typed.value = guess;
    }
    dev.disabled = sel.value !== 'decklink';
    typed.disabled = sel.value !== 'decklink';
    applyOne(ch);
  });
  $$('#panel-input select[data-in-dev]').forEach(sel => sel.onchange = () => {
    const typed = $(`input[data-in-devname="${sel.dataset.inDev}"]`);
    if (typed) typed.value = sel.value;   // 고른 장치를 직접 입력 칸과 맞춘다
    applyOne(sel.dataset.inDev);
  });
  // 장치 목록에 없는 이름도 적용할 수 있게 직접 입력 칸을 둔다.
  $$('#panel-input input[data-in-devname]').forEach(inp => inp.onchange = () => applyOne(inp.dataset.inDevname));
  $$('#panel-input select[data-in-fmt]').forEach(sel => sel.onchange = () => applyOne(sel.dataset.inFmt));
  $$('#panel-input [data-in-apply]').forEach(b => b.onclick = () => applyOne(b.dataset.inApply));
  $('#in-all-file').onclick = async () => {
    await fetch('/api/input/mode', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mode: 'file' }) });
    fetchState(); renderInputPanel();
  };
  $('#in-all-dl').onclick = async () => {
    if (!(S.dl?.devices || []).length) await scanDecklink();
    if (!(S.dl?.devices || []).length && !$$('#panel-input input[data-in-devname]').some(i => i.value.trim())) {
      alert('DeckLink 장치를 찾지 못했습니다. 장치 검색을 먼저 실행하거나 장치명을 직접 입력하세요.'); return;
    }
    await fetch('/api/input/mode', { method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ mode: 'decklink' }) });
    for (const ch of S.data.channels) {
      const typed = $(`input[data-in-devname="${ch.ch}"]`)?.value.trim();
      const dev = (S.dl?.devices || [])[Math.min(ch.ch - 1, (S.dl?.devices || []).length - 1)];
      const device = typed || (dev ? dev.name : '');
      if (!device) continue;
      await fetch(`/api/channels/${ch.ch}/input`, {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ mode: 'decklink', device, format_code: ch.format || 'Hi59' })
      });
    }
    fetchState(); renderInputPanel();
  };
}

/* ---------------- 모달 ---------------- */
function openClip(inc) {
  const m = $('#modal');
  m.hidden = false;
  $('#modal-title').textContent = `${inc.badge} ${inc.title} — ${inc.label} ${inc.duration_sec}초`;
  const v = $('#modal-video'), img = $('#modal-img');
  img.hidden = true;
  if (inc.media.clip) { v.hidden = false; v.src = inc.media.clip; v.play().catch(() => { }); }
  else if (inc.media.snapshot) { v.hidden = true; img.hidden = false; img.src = inc.media.snapshot; }
  $('#modal-meta').innerHTML =
    `시각 ${inc.started_at.replace('T', ' ')} · ${inc.grade_text}<br>
     판정: <b>${inc.verdict.cause}</b> / ${inc.verdict.note}<br>
     상·하류: ${inc.verdict.chain}<br>1차 조치: ${inc.verdict.action}<br>
     ${inc.media.graph ? `<a style="color:#7ec9f0" href="${inc.media.graph}" target="_blank" rel="noopener">라우드니스 그래프 열기</a>` : ''}`;
}
function openLive(ch) {
  const m = $('#modal');
  m.hidden = false;
  $('#modal-title').textContent = `${ch.badge} ${ch.title} — 실시간`;
  const v = $('#modal-video'), img = $('#modal-img');
  v.hidden = true; v.removeAttribute('src');
  img.hidden = false;
  img.src = `/stream/${ch.ch}.mjpg?t=${Date.now()}`;
  $('#modal-meta').innerHTML = `${ch.node} · ${ch.sub}<br>${ch.status === 'ok' ? '정상' : (issueText(ch) || '주의')}
    ${ch.status === 'ok' ? '' : `<br>${causeFor(ch.ch)}`}<br>소스 ${ch.source} · TC ${ch.timecode}`;
}
function closeModal() {
  $('#modal').hidden = true;
  const v = $('#modal-video'); v.pause(); v.removeAttribute('src');
  $('#modal-img').removeAttribute('src');
}

/* ---------------- 설정 로드 ---------------- */
async function loadSettings() {
  try {
    const j = await (await fetch('/api/settings', { cache: 'no-store' })).json();
    S.settings = j.settings; S.local = j.local;
    S.readOnly = !j.local || new URLSearchParams(location.search).get('view') === 'remote';
    applyRole();
  } catch (e) { }
}
function applyRole() {
  $('#ro-pill').hidden = !S.readOnly;
  $('#btn-fault').hidden = S.readOnly;
  $('#btn-settings').hidden = S.readOnly;
}

function clock() {
  const d = new Date(), p = n => String(n).padStart(2, '0');
  $('#clock').textContent = `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  $('#today').textContent = `${d.getMonth() + 1}-${p(d.getDate())} ${'일월화수목금토'[d.getDay()]}요일`;
}

async function boot() {
  buildCells();
  buildNodes();
  clock(); setInterval(clock, 1000);
  await loadSettings();
  await fetchState();
  connectState();
  connectVideo();

  $('#view-tabs').onclick = e => {
    const btn = e.target.closest('.tab');      // 아이콘·글자를 눌러도 전환되도록
    if (btn && btn.dataset.view) setView(btn.dataset.view);
  };
  $('#btn-fault').onclick = () => openDrawer('fault');
  $('#btn-history').onclick = () => openDrawer('history');
  $('#btn-settings').onclick = () => openDrawer('settings');
  $('#drawer-close').onclick = closeDrawer;
  $('#scrim').onclick = closeDrawer;
  $('#modal-close').onclick = closeModal;
  $('#modal').onclick = e => { if (e.target.id === 'modal') closeModal(); };
  $$('.dtab').forEach(b => b.onclick = () => switchPanel(b.dataset.panel));
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape') { closeModal(); closeDrawer(); }
    if (e.target && /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) return;
    if (e.key === '1') setView('multiview');
    if (e.key === '2') setView('diagram');
  });
  window.addEventListener('resize', () => drawLinks());
  let saved = 'multiview';
  try { saved = localStorage.getItem('sdi.view') || 'multiview'; } catch (e) { }
  setView(saved === 'diagram' ? 'diagram' : 'multiview');
}

boot();
