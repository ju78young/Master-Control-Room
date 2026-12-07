'use strict';
/* SDI 주조정실 출력 감시 — PC/사내망 웹 화면.
   상태: /ws/state (JSON 1초) · 영상: /ws/video (채널 1바이트 + 시각 4바이트 + JPEG) */

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));
const FAULT_LABEL = { black: '블랙', freeze: '프리즈', nosignal: '무신호', mute: '무음', subtitle: '자막 정지', clip: '클리핑' };

const S = {
  data: null, settings: null, local: true, readOnly: false,
  view: 'multiview', drawer: null, pending: {}, dl: null, bulkMsg: { text: '', ok: true },
  grid: 'auto',
};
const STORE = { current: '', meta: '', note: '' };
const canvases = {};   // ch -> [canvas...]
const cells = {};      // ch -> element
const nodes = {};      // ch -> element
const timelines = {};  // ch -> [60 segments]

/* ---------------- 셀·계통도 노드 구성 (기본 8채널 + 보조 소스) ---------------- */
const BASE_COUNT = 8;
let chanSig = '';

/* ---------------- 멀티뷰어 격자 (v1.0.7) --------------
   4×2(기본, 보조 소스는 아래 띠) · 4×3(12칸) · 4×4(16칸) · 자동(채널 수에 맞춤).
   4×3·4×4에서는 보조 소스(CH9~CH16)도 CH1~CH8과 같은 크기의 타일로 들어간다. */
const GRID_MODES = ['4x2', '4x3', '4x4', 'auto'];

function gridPlan(count) {
  const mode = GRID_MODES.includes(S.grid) ? S.grid : 'auto';
  if (mode === '4x2') return { mode, cols: 4, rows: 2, strip: true };
  if (mode === '4x3') return { mode, cols: 4, rows: count <= 12 ? 3 : 4, strip: false };
  if (mode === '4x4') return { mode, cols: 4, rows: 4, strip: false };
  return { mode: 'auto', cols: 4, rows: count <= 8 ? 2 : count <= 12 ? 3 : 4,
           strip: count <= BASE_COUNT };
}

function applyGridPlan(count) {
  const plan = gridPlan(count);
  const g = $('#grid-main');
  if (g) {
    g.style.setProperty('--cols', plan.cols);
    g.style.setProperty('--rows', plan.rows);
    g.dataset.rows = plan.rows;
  }
  const em = $('#mv-count');
  if (em) {
    const stripTx = (plan.strip && count > BASE_COUNT) ? ' + 보조 띠' : '';
    em.textContent = `${count}채널 · ${plan.cols}×${plan.rows}${stripTx}`;
  }
  const tab = $('#tab-mv-name');
  if (tab) tab.textContent = `${plan.cols}×${plan.rows} 멀티뷰어`;
  $$('#grid-pick button').forEach(b => b.classList.toggle('on', b.dataset.grid === plan.mode));
  return plan;
}

function setGridMode(mode) {
  if (!GRID_MODES.includes(mode) || mode === S.grid) return;
  S.grid = mode;
  try { localStorage.setItem('sdi.grid', mode); } catch (e) { }
  chanSig = '';                    // 다음 render에서 타일을 다시 만든다
  render();
}

function nodeInner() {
  return `
    <div class="node-top">
      <span class="badge"></span>
      <span class="title"></span>
      <span class="role"></span>
    </div>
    <div class="node-box">
      <div class="vm left" title="L 채널 레벨"><div class="vm-track"><i></i></div><span>L</span></div>
      <canvas class="node-canvas" width="640" height="360"></canvas>
      <div class="vm right" title="R 채널 레벨"><div class="vm-track"><i></i></div><span>R</span></div>
      <div class="node-err" hidden></div>
    </div>
    <div class="node-bot"><span class="node-sub"></span><span class="node-state"></span></div>
    <div class="node-resize" title="끌어서 크기 조절" aria-hidden="true"></div>`;
}

function buildCells(chs) {
  const grid = $('#grid-main');
  const strip = $('#multiview-extra');
  const plan = applyGridPlan(chs.length);
  grid.innerHTML = '';
  strip.innerHTML = '';
  for (const ch of chs) {
    const extra = ch.ch > BASE_COUNT;
    const toStrip = extra && plan.strip;
    const el = document.createElement('div');
    el.className = 'cell' + (extra ? ' extra' : '');
    el.id = 'cell-' + ch.ch;
    el.innerHTML = `
      <div class="cv">
        <canvas width="640" height="360"></canvas>
        <div class="cell-head">
          <span class="badge">CH${ch.ch}</span>
          <span class="title"></span>
          <span class="in-st"></span>
          <span class="role"></span>
          ${extra ? '<button class="cell-del" data-del="' + ch.ch + '" title="이 보조 소스 지우기" aria-label="삭제">×</button>' : ''}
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
    (toStrip ? strip : grid).appendChild(el);
    cells[ch.ch] = el;
    canvases[ch.ch] = [el.querySelector('canvas')];
    const tl = $('.tl', el);
    timelines[ch.ch] = [];
    for (let i = 0; i < 60; i++) {
      const b = document.createElement('i');
      tl.appendChild(b);
      timelines[ch.ch].push(b);
    }
    el.addEventListener('click', e => {
      if (e.target.closest('[data-del]')) return;
      openLive(ch.ch);
    });
    const del = $('.cell-del', el);
    if (del) del.addEventListener('click', e => {
      e.stopPropagation();
      removeExtraChannel(ch.ch, ch.badge);
    });
  }
  strip.hidden = !(plan.strip && chs.length > BASE_COUNT);
}

function buildNodes(chs) {
  // 보조 소스도 주 계통도와 같은 캔버스에 놓는다 — 편집 모드에서 자유롭게 옮기고 잇는다.
  const host = $('#dg-canvas');
  const keep = new Set(chs.map(c => c.ch));
  for (const ch of chs) {
    let el = document.getElementById('node-' + ch.ch);
    if (!el) {
      el = document.createElement('div');
      el.id = 'node-' + ch.ch;
      host.appendChild(el);
    }
    el.className = 'node' + (ch.ch === 3 ? ' sp' : '') + (ch.ch > BASE_COUNT ? ' extra-node' : '');
    el.dataset.ch = ch.ch;
    el.innerHTML = nodeInner();
    nodes[ch.ch] = el;
    (canvases[ch.ch] = canvases[ch.ch] || []).push(el.querySelector('canvas'));
    if (!el._wired) { el._wired = true; wireNode(el, ch.ch); }
  }
  for (const key of Object.keys(nodes)) {
    if (!keep.has(Number(key))) { nodes[key].remove(); delete nodes[key]; }
  }
  const aux = $('#lane-aux');
  if (aux) aux.hidden = chs.length <= BASE_COUNT;   // 보조 소스가 있을 때만 입력 띠 배경
  layoutNodes();
}

function ensureBoards(chs) {
  const sig = S.grid + '|' + chs.map(c => `${c.ch}:${c.title}`).join('|');
  if (sig === chanSig) return;
  if (Z.ch) closeModal();          // 채널 구성이 바뀌면 확대 화면은 닫는다
  chanSig = sig;
  for (const k of Object.keys(canvases)) delete canvases[k];
  buildCells(chs);
  buildNodes(chs);
  drawLinks._sig = '';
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
  if (d.version) $('#app-ver').textContent = 'v' + d.version;

  ensureBoards(d.channels);
  updateBrand();
  for (const ch of d.channels) {
    renderCell(ch);
    renderNode(ch);
  }
  renderBanner(d.latest_incident);
  if (S.drawer === 'history') renderHistory();
  renderZoom();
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
  const ist = $('.in-st', el);
  if (ist) {
    const st = ch.input_state || {};
    ist.textContent = st.text || '';
    ist.className = 'in-st ' + (IN_STATE_CLASS[st.state] || 'wait');
    ist.title = st.detail || '';
  }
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
  nd.className = 'node ' + ch.status + (ch.ch === 3 ? ' sp' : '')
    + (ch.ch > BASE_COUNT ? ' extra-node' : '')
    + (DG.editing && DG.selNode === ch.ch ? ' sel' : '')
    + (DGDRAG && DGDRAG.ch === ch.ch ? ' drag' : '');
  nd.style.setProperty('--st', ST_COLOR[ch.status]);
  $('.badge', nd).textContent = ch.badge;
  const ttl = $('.title', nd);
  ttl.textContent = ch.title;
  ttl.title = ch.title;
  const role = $('.role', nd);
  role.textContent = ch.role;
  role.className = 'role' + (ch.role === '예비' ? ' spare' : '') + (ch.role === '보조' ? ' aux' : '');

  // 네모칸 안: 영상 양옆 세로 레벨 미터(L·R)만
  const a = (ch.metrics || {}).audio || {};
  $('.vm.left i', nd).style.height = (ch.audio_available ? pct(a.l_db) : 0) + '%';
  $('.vm.right i', nd).style.height = (ch.audio_available ? pct(a.r_db) : 0) + '%';
  // 에러는 평소 비워 두고, 장애일 때만 네모칸 중앙에
  const err = $('.node-err', nd);
  if (p) {
    err.hidden = false;
    err.className = 'node-err' + (p.grade === 1 ? '' : ' amber');
    err.textContent = (ch.forced && ch.forced.length ? '[시험] ' : '')
      + p.label + ' ' + Number(p.sec).toFixed(1) + '초';
  } else {
    err.hidden = true;
  }
  // 네모칸 밖 아래: 설명 + 상태 요약
  $('.node-sub', nd).textContent = ch.sub;
  const st = $('.node-state', nd);
  const head = p ? `${p.label} ${Number(p.sec).toFixed(1)}초`
    : (ch.status === 'warn' ? '주의' : '정상');
  st.textContent = `${head} · ${(ch.timecode || '').slice(0, 8)}`
    + (ch.source ? ` · ${ch.source}` : ' · 소스 없음');
  st.className = 'node-state ' + ch.status;
  nd.title = `${ch.badge} ${ch.title}\n${ch.node}\n${ch.sub}\n소스: ${ch.source || '-'}`;
}

function renderZoom() {
  if (!Z.ch) return;
  const ch = (S.data?.channels || []).find(c => c.ch === Z.ch);
  if (!ch) return;
  $('#modal-title').textContent = `${ch.badge} ${ch.title} — 확대 · 실시간`;
  const a = (ch.metrics || {}).audio || {};
  $('#zml').style.height = (ch.audio_available ? pct(a.l_db) : 0) + '%';
  $('#zmr').style.height = (ch.audio_available ? pct(a.r_db) : 0) + '%';
  $('#audio-toggle').disabled = !ch.audio_available && !Z.on;
  if (!Z.on) {
    setAudioState(ch.audio_available ? '소리 꺼짐 — [소리 켜기]' : '이 채널은 소리가 없습니다');
  }
  const p = primaryIssue(ch);
  const aud = ch.audio_available
    ? (a.lufs != null ? `${a.lufs} LUFS` : `${a.l_db ?? '-'} dB`)
    : '소리 없음';
  $('#modal-meta').innerHTML =
    `${ch.node} · ${ch.sub}<br>` +
    `${p ? `<b style="color:#ff9a9b">${p.label} ${Number(p.sec).toFixed(1)}초</b> · ${causeFor(ch.ch) || ''}`
        : '정상'}` +
    `<br>소스 ${escapeAttr(ch.source || '소스 없음')} · TC ${ch.timecode} · 오디오 ${aud}` +
    `<br><span style="color:#6f8192">클릭한 채널을 크게 보며, [소리 켜기]로 이 채널의 소리를 PC 스피커로 바로 듣습니다.</span>`;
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

/* ---------------- 계통도 배치·연결·편집 (v1.0.6) ----------------
   노드 위치(x·y)와 크기(w·h)는 캔버스 대비 비율(0~1)로 /api/diagram에 저장한다 —
   창 크기·해상도가 달라도 같은 배치가 나오고, 새로고침·재실행·사내망 접속에서도 유지된다.
   편집 모드: 네모칸 끌어 옮기기 · 오른쪽 아래 손잡이로 크기 조절 · 채널 두 개를 차례로
   눌러 화살표 잇기 · 화살표를 눌러 주/예비 전환·삭제. */
const DG = {
  editing: false, connect: false, nodes: {}, edges: [], defaults: null, custom: false, ready: false,
  selNode: 0, selEdge: -1, saveTimer: 0, raf: 0,
  limits: { min: { w: 0.06, h: 0.08 }, max: { w: 0.60, h: 0.96 }, grid: 0.005 },
};
let DGDRAG = null;

const dgBadge = ch => (S.data?.channels || []).find(c => c.ch === ch)?.badge || 'CH' + ch;
const dgKindTx = k => (k === 'spare' ? '점선' : '실선');

function dgHost() { return $('#dg-canvas'); }

function dgRectOf(el, host) {
  const r = el.getBoundingClientRect(), h = host.getBoundingClientRect();
  return { x: r.left - h.left, y: r.top - h.top, w: r.width, h: r.height };
}
function dgBoxOf(el, host) {
  return dgRectOf(el.querySelector('.node-box') || el, host);
}

/* 곧은 선 + 둥근 꺾임 — 노드를 어디로 옮겨도 읽히는 경로. */
function orthoPath(a, b, vertical) {
  if (vertical) {
    const my = (a.y + b.y) / 2;
    if (Math.abs(b.x - a.x) < 1.5) return `M${a.x},${a.y} L${b.x},${b.y}`;
    const sx = b.x > a.x ? 1 : -1, sy = b.y > a.y ? 1 : -1;
    const r = Math.max(2, Math.min(10, Math.abs(b.x - a.x) / 2,
                                    Math.abs(my - a.y), Math.abs(b.y - my)));
    return `M${a.x},${a.y} L${a.x},${my - sy * r} Q${a.x},${my} ${a.x + sx * r},${my}` +
           ` L${b.x - sx * r},${my} Q${b.x},${my} ${b.x},${my + sy * r} L${b.x},${b.y}`;
  }
  const mx = (a.x + b.x) / 2;
  if (Math.abs(b.y - a.y) < 1.5) return `M${a.x},${a.y} L${b.x},${b.y}`;
  const sx = b.x > a.x ? 1 : -1, sy = b.y > a.y ? 1 : -1;
  const r = Math.max(2, Math.min(10, Math.abs(b.y - a.y) / 2,
                                  Math.abs(mx - a.x), Math.abs(b.x - mx)));
  return `M${a.x},${a.y} L${mx - sx * r},${a.y} Q${mx},${a.y} ${mx},${a.y + sy * r}` +
         ` L${mx},${b.y - sy * r} Q${mx},${b.y} ${mx + sx * r},${b.y} L${b.x},${b.y}`;
}

/* 두 네모칸의 상대 위치로 연결 면을 고른다 — 오른쪽이면 오른쪽 면 → 왼쪽 면. */
function dgEnds(a, b) {
  const acx = a.x + a.w / 2, acy = a.y + a.h / 2;
  const bcx = b.x + b.w / 2, bcy = b.y + b.h / 2;
  const dx = bcx - acx, dy = bcy - acy;
  if (Math.abs(dx) >= Math.abs(dy)) {
    return dx >= 0
      ? { a: { x: a.x + a.w, y: acy }, b: { x: b.x, y: bcy }, vertical: false }
      : { a: { x: a.x, y: acy }, b: { x: b.x + b.w, y: bcy }, vertical: false };
  }
  return dy >= 0
    ? { a: { x: acx, y: a.y + a.h }, b: { x: bcx, y: b.y }, vertical: true }
    : { a: { x: acx, y: a.y }, b: { x: bcx, y: b.y + b.h }, vertical: true };
}

/* 화살표 색 — 정상은 밝은 녹색(MAIN)·청록(예비), 주의는 노랑, 장애 구간은 굵은 빨강 */
const LINK_STYLE = {
  ok: { main: '#2ff0a3', spare: '#38dbe8', w: 3.6, marker: 'ar-ok' },
  warn: { main: '#ffc53d', spare: '#ffb020', w: 4.2, marker: 'ar-warn' },
  fault: { main: '#ff3b3b', spare: '#ff3b3b', w: 5.4, marker: 'ar-fault' },
};

function drawLinks(force) {
  const svg = $('#links');
  if (!svg || $('#diagram').hidden || !DG.ready) return;
  const box = svg.getBoundingClientRect();      // SVG 좌표계 기준(패딩 영향 없음)
  if (box.width < 10 || box.height < 10) return;
  const st = ch => S.data?.channels?.find(c => c.ch === ch)?.status || 'ok';
  // 상태·배치·크기가 그대로면 다시 그리지 않는다 — 1초마다 다시 그리면 흐름 애니메이션이 끊긴다.
  const sig = [JSON.stringify(DG.edges), DG.selEdge, DG.editing ? 1 : 0,
               Math.round(box.width) + 'x' + Math.round(box.height),
               (S.data?.channels || []).map(c => c.ch + c.status).join(',')].join('|');
  if (!force && sig === drawLinks._sig) return;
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
    `style="pointer-events:none">${escapeAttr(text)}</text>`;
  const hits = [];
  DG.edges.forEach((e, i) => {
    const ea = nodes[e.a], eb = nodes[e.b];
    if (!ea || !eb) return;
    const ends = dgEnds(dgBoxOf(ea, svg), dgBoxOf(eb, svg));
    const d = orthoPath(ends.a, ends.b, ends.vertical);
    const level = [st(e.a), st(e.b)].includes('fault') ? 'fault'
      : [st(e.a), st(e.b)].includes('warn') ? 'warn' : 'ok';
    const s = LINK_STYLE[level];
    const color = level === 'ok' ? (e.kind === 'spare' ? s.spare : s.main) : s.main;
    const marker = level === 'ok' && e.kind === 'spare' ? 'ar-spare' : s.marker;
    const sel = DG.editing && DG.selEdge === i;
    const fx = level === 'fault' ? ' filter="url(#glow)"' : '';
    // 바탕선 — 굵고 밝게. 장애 구간은 빨간 빛을 둘러 강조한다.
    parts.push(`<path d="${d}" fill="none" stroke="${color}" stroke-width="${sel ? s.w + 2.2 : s.w}" ${fx}
      stroke-linecap="round" ${e.kind === 'spare' ? 'stroke-dasharray="16 9"' : ''}
      marker-end="url(#${marker})"/>`);
    // 흐르는 점선 — 신호가 어느 쪽으로 가는지 한눈에 보이게 한다.
    parts.push(`<path class="link-pulse" d="${d}" fill="none" stroke="#ffffff"
      stroke-opacity="${level === 'ok' ? 0.55 : 0.35}" stroke-width="1.5"
      stroke-linecap="round" stroke-dasharray="3 30"/>`);
    if (sel) parts.push(`<path d="${d}" fill="none" stroke="#ffffff" stroke-opacity=".85"
      stroke-width="1.4" stroke-dasharray="6 6"/>`);
    if (e.label) {
      const mx = (ends.a.x + ends.b.x) / 2;
      const my = (ends.a.y + ends.b.y) / 2;
      // 두 칸 사이 간격이 좁으면 글자가 칸을 덮으므로 그리지 않는다(선 종류로 구분).
      const gap = ends.vertical ? Math.abs(ends.b.y - ends.a.y) : Math.abs(ends.b.x - ends.a.x);
      const need = String(e.label).length * lfs * 0.68 + 8;
      if (gap >= need) {
        const col = level === 'fault' ? '#ff6b6b'
          : (e.kind === 'spare' ? '#7ee8f5' : '#5cf7b6');
        parts.push(label(mx, ends.vertical ? my + 4 : my - 8, e.label, col, 'middle'));
      }
    }
    // 편집 모드에서만 화살표를 누를 수 있게 넓은 투명 선을 덧댄다.
    if (DG.editing) {
      hits.push(`<path class="edge-hit" data-edge="${i}" d="${d}" fill="none"
        stroke="transparent" stroke-width="16"/>`);
    }
  });
  svg.innerHTML = parts.join('') + hits.join('');
}

/* ---------------- 계통도 저장·복원 ---------------- */
function setDgMsg(text, cls) {
  const el = $('#dg-msg');
  if (!el) return;
  el.textContent = text || '';
  el.className = 'dg-msg' + (cls === true || cls === 'bad' ? ' bad' : cls === 'saved' ? ' saved' : '');
}

function applyNodeRect(el, n) {
  el.style.left = (n.x * 100).toFixed(3) + '%';
  el.style.top = (n.y * 100).toFixed(3) + '%';
  el.style.width = (n.w * 100).toFixed(3) + '%';
  el.style.height = (n.h * 100).toFixed(3) + '%';
}

function layoutNodes() {
  for (const key of Object.keys(nodes)) {
    const el = nodes[key], n = DG.nodes[key];
    if (el && n) applyNodeRect(el, n);
  }
}

async function loadDiagram(retry) {
  try {
    const r = await fetch('/api/diagram', { cache: 'no-store' });
    const j = await r.json();
    if (!j || !j.diagram) throw new Error('bad diagram');
    DG.nodes = j.diagram.nodes || {};
    DG.edges = j.diagram.edges || [];
    DG.defaults = j.default || null;
    DG.custom = !!j.diagram.custom;
    if (j.limits && j.limits.min) DG.limits = j.limits;
    DG.ready = true;
    layoutNodes();
    updateDiagramBar();
    drawLinks(true);
  } catch (e) {
    if (!retry) setTimeout(() => loadDiagram(true), 1500);
  }
}

function saveDiagramSoon() {
  clearTimeout(DG.saveTimer);
  DG.saveTimer = setTimeout(saveDiagram, 220);
}

async function saveDiagram() {
  const seq = DG.saveSeq = (DG.saveSeq || 0) + 1;
  try {
    const r = await fetch('/api/diagram', {
      method: 'PUT', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ nodes: DG.nodes, edges: DG.edges }),
    });
    const j = await r.json().catch(() => ({}));
    if (seq !== DG.saveSeq) return;      // 더 새로운 저장이 있으면 이 응답은 버린다
    if (!r.ok) { setDgMsg(j.detail || '계통도를 저장하지 못했습니다', true); return; }
    DG.nodes = j.diagram.nodes || DG.nodes;
    DG.edges = j.diagram.edges || DG.edges;
    DG.custom = true;
    layoutNodes();
    updateDiagramBar();
    drawLinks(true);
    setDgMsg('저장됨 · ' + (j.diagram.updated_at || ''), 'saved');
  } catch (e) {
    setDgMsg('저장 실패 — 서버 연결을 확인하세요', true);
  }
}

async function resetDiagram() {
  if (DG.custom && !confirm('옮긴 위치·크기와 직접 이은 화살표를 지우고 기본 계통도로 되돌릴까요?')) return;
  try {
    const r = await fetch('/api/diagram', { method: 'DELETE' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { setDgMsg(j.detail || '복원하지 못했습니다', true); return; }
    DG.nodes = j.diagram.nodes || {};
    DG.edges = j.diagram.edges || [];
    DG.defaults = j.default || DG.defaults;
    DG.custom = false;
    DG.selNode = 0; DG.selEdge = -1;
    layoutNodes(); refreshSel(); drawLinks(true);
    setDgMsg('기본 2열 배치와 화살표로 복원했습니다');
  } catch (e) {
    setDgMsg('복원 실패 — 서버 연결을 확인하세요', true);
  }
}

/* ---------------- 편집 모드 ---------------- */
function setDiagramEditing(on) {
  if (on && S.readOnly) { setDgMsg('이 화면은 읽기 전용입니다 — 조정실 PC에서 편집하세요', true); return; }
  if (on && window.matchMedia('(max-width:560px)').matches) {
    setDgMsg('편집은 PC·태블릿 화면에서 — 지금은 세로 목록으로 보입니다', true);
    return;
  }
  DG.editing = !!on;
  DG.selNode = 0; DG.selEdge = -1;
  dgConnect(false, true);
  $('#diagram').classList.toggle('editing', DG.editing);
  updateDiagramBar();
  refreshSel();
  drawLinks(true);
  if (DG.editing) {
    setDgMsg('네모칸을 끌어 옮기고 오른쪽 아래 모서리로 크기를 바꿉니다 · 화살표는 [+ 화살표 연결]로 잇습니다');
  } else {
    setDgMsg('편집을 끝냈습니다 — 바꾼 배치는 저장되어 있습니다');
  }
}

/* 화살표 연결 모드 — [+ 화살표 연결]을 누르면 켜지고, 채널 두 개를 차례로 클릭하면
   기본 실선 화살표가 그려진다. ESC·[취소]로 그만둔다. */
function dgConnect(on, quiet) {
  DG.connect = !!on;
  DG.selNode = 0;
  if (DG.connect) DG.selEdge = -1;
  const dia = $('#diagram');
  if (dia) dia.classList.toggle('connecting', DG.connect);
  const hint = $('#dg-hint');
  if (hint) hint.hidden = !DG.connect;
  updateDiagramBar();
  refreshSel();
  drawLinks(true);
  if (quiet) return;
  if (DG.connect) {
    setDgMsg('출발 채널을 클릭하세요 → 도착 채널을 클릭하면 화살표가 그려집니다 (ESC 취소)');
  } else {
    setDgMsg('화살표 연결을 그만뒀습니다');
  }
}

function updateDiagramBar() {
  const b = $('#btn-edit-diagram');
  if (b) {
    b.textContent = DG.editing ? '편집 끝내기' : '계통도 편집';
    b.classList.toggle('on', DG.editing);
  }
  const r = $('#btn-diagram-reset');
  if (r) r.classList.toggle('dim', !DG.custom && !DG.editing);
  const link = $('#dgb-link');
  if (link) {
    link.classList.toggle('on', DG.connect);
    link.textContent = DG.connect ? '연결 중 — ESC 취소' : '+ 화살표 연결';
  }
  const hasEdge = DG.selEdge >= 0 && DG.selEdge < DG.edges.length;
  const fl = $('#dgb-flip'), de = $('#dgb-del'), ca = $('#dgb-cancel');
  if (fl) fl.disabled = !hasEdge;
  if (de) de.disabled = !hasEdge;
  if (ca) ca.disabled = !DG.connect && !DG.selNode && !hasEdge;
}

function refreshSel() {
  for (const key of Object.keys(nodes)) {
    const el = nodes[key];
    if (el) el.classList.toggle('sel', DG.editing && Number(key) === DG.selNode);
  }
  const e = DG.selEdge >= 0 ? DG.edges[DG.selEdge] : null;
  if (DG.connect && DG.selNode) {
    setDgMsg(`출발 ${dgBadge(DG.selNode)} — 이제 도착 채널을 클릭하세요 (ESC 취소)`);
  } else if (DG.connect) {
    setDgMsg('출발 채널을 클릭하세요 → 도착 채널을 클릭하면 화살표가 그려집니다 (ESC 취소)');
  } else if (DG.selNode) {
    setDgMsg(`${dgBadge(DG.selNode)} 선택 — 화살표로 이으려면 [+ 화살표 연결]을 누르세요`);
  } else if (e) {
    setDgMsg(`화살표 ${dgBadge(e.a)} → ${dgBadge(e.b)} 선택 · ${dgKindTx(e.kind)} — 아래 [실선 ↔ 점선]·[화살표 삭제]`);
  }
  updateDiagramBar();
}

function selectNode(ch) {
  if (!DG.editing) return;
  if (!DG.connect) {                    // 연결 모드가 아니면 고르기만 — 헷갈리지 않게
    DG.selNode = DG.selNode === ch ? 0 : ch;
    DG.selEdge = -1;
    refreshSel();
    drawLinks(true);
    return;
  }
  if (DG.selNode === ch) { DG.selNode = 0; refreshSel(); return; }
  if (!DG.selNode) { DG.selNode = ch; DG.selEdge = -1; refreshSel(); return; }
  const from = DG.selNode;
  addEdge(from, ch);                     // 기본 실선
  dgConnect(false, true);                // 한 개 이으면 연결 모드를 끝낸다
  $('#diagram').classList.remove('connecting');
  const hint = $('#dg-hint');
  if (hint) hint.hidden = true;
  updateDiagramBar();
  setDgMsg(`화살표 ${dgBadge(from)} → ${dgBadge(ch)} 연결됨 (실선) · 바꾸려면 [실선 ↔ 점선], 지우려면 [화살표 삭제]`);
}

function addEdge(a, b) {
  if (a === b) return;
  const dup = DG.edges.find(e => (e.a === a && e.b === b) || (e.a === b && e.b === a));
  if (dup) {
    DG.selNode = 0; DG.selEdge = DG.edges.indexOf(dup);
    refreshSel(); drawLinks(true);
    setDgMsg(`이미 연결된 화살표입니다 — ${dgBadge(dup.a)} → ${dgBadge(dup.b)}`);
    return;
  }
  DG.edges.push({ a, b, kind: 'main', label: '' });
  DG.selNode = 0;
  DG.selEdge = DG.edges.length - 1;
  refreshSel();
  drawLinks(true);
  saveDiagramSoon();
}

function flipEdge() {
  const e = DG.edges[DG.selEdge];
  if (!e) return;
  e.kind = e.kind === 'spare' ? 'main' : 'spare';
  if (['MAIN', '예비', '실선', '점선'].includes(e.label)) {
    e.label = e.kind === 'main' ? '실선' : '점선';
  }
  refreshSel();
  drawLinks(true);
  saveDiagramSoon();
  setDgMsg(`화살표 ${dgBadge(e.a)} → ${dgBadge(e.b)} — ${dgKindTx(e.kind)}으로 바꿨습니다`);
}

function deleteEdge() {
  if (DG.selEdge < 0 || DG.selEdge >= DG.edges.length) return;
  const [e] = DG.edges.splice(DG.selEdge, 1);
  DG.selEdge = -1;
  refreshSel();
  drawLinks(true);
  if (e) setDgMsg(`화살표 삭제 ${dgBadge(e.a)} → ${dgBadge(e.b)}`);
  saveDiagramSoon();
}

function clearSelection() {
  DG.selNode = 0; DG.selEdge = -1;
  refreshSel(); drawLinks(true);
  setDgMsg('선택을 풀었습니다');
}

/* [취소] — 연결 중이면 연결을, 아니면 선택을 푼다. */
function cancelPick() {
  if (DG.connect) { dgConnect(false); return; }
  if (DGDRAG) dgUp();
  clearSelection();
}

/* ---------------- 끌어 옮기기·크기 조절 ---------------- */
function wireNode(el, ch) {
  el.addEventListener('pointerdown', e => dgDown(e, ch));
  el.addEventListener('click', e => {
    if (Date.now() - (el._draggedAt || 0) < 320) return;
    if (DG.editing) { selectNode(ch); return; }
    openLive(ch);
  });
}

function dgDown(e, ch) {
  if (!DG.editing || !DG.ready) return;
  if (e.button != null && e.button > 0) return;
  const el = nodes[ch], n = DG.nodes[ch], host = dgHost();
  if (!el || !n || !host) return;
  const hr = host.getBoundingClientRect();
  if (hr.width < 40 || hr.height < 40) return;
  const nr = el.getBoundingClientRect();
  const mode = e.target.closest('.node-resize') ? 'resize' : 'move';
  DGDRAG = {
    ch, el, mode, pointerId: e.pointerId, w: hr.width, h: hr.height,
    dx: (e.clientX - nr.left) / hr.width, dy: (e.clientY - nr.top) / hr.height,
    moved: false,
  };
  try { el.setPointerCapture(e.pointerId); } catch (err) { }
  el.classList.add('drag');
  e.preventDefault();
  e.stopPropagation();
}

function dgMove(e) {
  if (!DGDRAG) return;
  const d = DGDRAG, n = DG.nodes[d.ch], host = dgHost();
  if (!n || !host) return;
  const hr = host.getBoundingClientRect();
  const px = (e.clientX - hr.left) / Math.max(1, hr.width);
  const py = (e.clientY - hr.top) / Math.max(1, hr.height);
  const grid = DG.limits.grid || 0.005;
  const snap = v => Math.round(v / grid) * grid;
  // 화면에서는 픽셀 기준 최소 크기(약 92×80px)도 지켜 너무 작아지지 않게 한다.
  const minW = Math.max(DG.limits.min.w, 92 / Math.max(120, hr.width));
  const minH = Math.max(DG.limits.min.h, 80 / Math.max(110, hr.height));
  if (d.mode === 'move') {
    const x = snap(px - d.dx), y = snap(py - d.dy);
    n.x = Math.min(Math.max(0, x), Math.max(0, 1 - n.w));
    n.y = Math.min(Math.max(0, y), Math.max(0, 1 - n.h));
  } else {
    const w = snap(px - n.x), h = snap(py - n.y);
    n.w = Math.min(Math.max(minW, w), Math.min(DG.limits.max.w, 1 - n.x));
    n.h = Math.min(Math.max(minH, h), Math.min(DG.limits.max.h, 1 - n.y));
  }
  d.moved = true;
  applyNodeRect(d.el, n);
  if (!DG.raf) DG.raf = requestAnimationFrame(() => { DG.raf = 0; drawLinks(true); });
}

function dgUp() {
  if (!DGDRAG) return;
  const d = DGDRAG;
  DGDRAG = null;
  try { d.el.releasePointerCapture(d.pointerId); } catch (err) { }
  d.el.classList.remove('drag');
  if (d.moved) {
    d.el._draggedAt = Date.now();
    drawLinks(true);
    setDgMsg('저장 중…');
    saveDiagramSoon();
  }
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
  if (v !== 'diagram' && DG.editing) setDiagramEditing(false);   // 편집은 계통도 화면에서만
  S.view = v;
  $('#multiview').hidden = v !== 'multiview';
  $('#diagram').hidden = v !== 'diagram';
  $('#tag-multiview').hidden = v !== 'multiview';
  $('#tag-diagram').hidden = v !== 'diagram';
  const n = (S.data?.channels || []).length;
  const extra = Math.max(0, n - BASE_COUNT);
  const plan = gridPlan(n);
  $('#brand-title').textContent = v === 'diagram'
    ? '주조정실 SDI 입출력 계통도'
    : (extra ? `주조정실 SDI 8채널 + 보조 ${extra} 멀티뷰어` : '주조정실 SDI 8채널 멀티뷰어');
  $('#tag-multiview').textContent = `${plan.cols}×${plan.rows}`
    + (extra ? ` + 보조 ${extra} · 실시간` : ' · 실시간');
  $$('#view-tabs .tab').forEach(b => {
    const on = b.dataset.view === v;
    b.classList.toggle('on', on);
    b.setAttribute('aria-selected', on ? 'true' : 'false');
  });
  if (v === 'diagram') requestAnimationFrame(() => setTimeout(() => { layoutNodes(); drawLinks(true); }, 30));
  // 보기 선택은 이 기기에서만 유지한다(새로고침해도 그대로, 다른 PC 화면은 그대로).
  try { localStorage.setItem('sdi.view', v); } catch (e) { }
}

function updateBrand() {
  const n = (S.data?.channels || []).length;
  const extra = Math.max(0, n - BASE_COUNT);
  if (S.view === 'diagram') {
    $('#brand-title').textContent = '주조정실 SDI 입출력 계통도';
    return;
  }
  $('#brand-title').textContent = extra
    ? `주조정실 SDI 8채널 + 보조 ${extra} 멀티뷰어`
    : '주조정실 SDI 8채널 멀티뷰어';
  const plan = gridPlan(n);
  $('#tag-multiview').textContent = `${plan.cols}×${plan.rows}`
    + (extra ? ` + 보조 ${extra} · 실시간` : ' · 실시간');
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
  if (p === 'input') { renderInputPanel(); if (!S.dl) scanDecklink(); }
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
    <p class="note">제목·부제를 고치면 멀티뷰어·계통도·알림·리포트에 바로 반영됩니다.
      소스·입력 종류는 <b>입력</b> 탭에서 채널별로 고르고 [적용]을 누릅니다.</p>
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
            ${ch.ch > BASE_COUNT ? `<button class="btn small danger" data-del-ch="${ch.ch}" data-badge="${ch.badge}">보조 소스 삭제</button>` : ''}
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
    const ch = +b.dataset.src;
    switchPanel('input');
    if (!S.dl) await scanDecklink();
    const row = $(`#panel-input [data-row="${ch}"]`);
    if (row) row.scrollIntoView({ block: 'center' });
  });
  $$('#panel-channels [data-reset]').forEach(b => b.onclick = async () => {
    await fetch(`/api/channels/${b.dataset.reset}/reset`, { method: 'POST' });
    fetchState();
  });
  $$('#panel-channels [data-del-ch]').forEach(b => b.onclick = () =>
    removeExtraChannel(+b.dataset.delCh, b.dataset.badge));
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

    <h4 style="margin-top:18px">저장 폴더 — 녹화 클립·스냅샷·이력</h4>
    <div class="store">
      <div class="kv" id="st-now">${escapeAttr(STORE.current || '')}</div>
      <div class="kv" id="st-meta">${escapeAttr(STORE.meta || '')}</div>
    </div>
    <div class="field" style="margin-top:6px">
      <label>저장 폴더 경로</label>
      <div class="inline"><input id="st-path" value="${escapeAttr(STORE.current || '')}" placeholder="예: D:\\SDI_기록 · /Volumes/외장/SDI_기록">
        <button class="btn small" id="st-save">변경</button>
        <button class="btn small" id="st-open">폴더 열기</button></div>
      <div class="msg" id="st-msg">${escapeAttr(STORE.note || '')}</div>
    </div>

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
  $('#st-save').onclick = async () => {
    const path = $('#st-path').value.trim();
    const m = $('#st-msg');
    if (!path) { m.className = 'msg err'; m.textContent = '저장 폴더 경로를 입력하세요.'; return; }
    m.className = 'msg'; m.textContent = '폴더를 확인하고 바꾸는 중…';
    try {
      const r = await fetch('/api/storage', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path }),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) { m.className = 'msg err'; m.textContent = j.detail || '바꾸지 못했습니다.'; return; }
      m.className = 'msg ok';
      m.textContent = j.message || '저장 폴더를 바꿨습니다.';
      await loadSettings();
      renderSettings();
    } catch (e) {
      m.className = 'msg err'; m.textContent = '요청 실패 — 서버 연결을 확인하세요.';
    }
  };
  $('#st-open').onclick = async () => {
    const m = $('#st-msg');
    try {
      const r = await fetch('/api/storage/open', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ path: $('#st-path').value.trim() || STORE.current }),
      });
      const j = await r.json().catch(() => ({}));
      m.className = 'msg' + (j.ok ? '' : ' err');
      m.textContent = j.ok ? '탐색기에서 폴더를 열었습니다.' : (j.message || '폴더를 열지 못했습니다.');
    } catch (e) { m.className = 'msg err'; m.textContent = '요청 실패'; }
  };
}

function escapeAttr(s) {
  return String(s == null ? '' : s).replace(/&/g, '&amp;').replace(/"/g, '&quot;').replace(/</g, '&lt;');
}

/* ---------------- 입력 (입력 종류: 테스트 영상 / 로컬 파일 / URL / SDI 보드) ----------------
   채널마다 "입력 종류"를 하나 고르고, 종류에 맞는 칸만 보여 준 뒤 [적용]을 눌러야 반영한다.
   선택만으로는 절대 적용하지 않는다(장치가 없는데 SDI로 바뀌어 무신호 알림이 나가는 일 방지). */
const KIND_LABEL = { sample: '테스트 영상', file: '로컬 파일', url: '유튜브·스트림 URL', decklink: 'SDI 보드' };
const KIND_ORDER = ['sample', 'file', 'url', 'decklink'];
const IN_STATE_CLASS = { receiving: 'ok', connecting: 'wait', stalled: 'warn', error: 'bad' };

function boardDevices() { return (S.dl && S.dl.devices) || []; }
function boardReady() { return boardDevices().length > 0; }

function pendingOf(ch) {
  const cur = (S.data?.channels || []).find(c => c.ch === ch) || {};
  const p = (S.pending && S.pending[ch]) || {};
  return {
    kind: p.kind || cur.kind || (ch > BASE_COUNT ? 'url' : 'sample'),
    path: p.path !== undefined ? p.path : (cur.kind === 'file' ? (cur.source_full || '') : ''),
    url: p.url !== undefined ? p.url : (cur.kind === 'url' ? (cur.origin || cur.source_full || '') : ''),
    device: p.device !== undefined ? p.device : (cur.device || ''),
    port_no: p.port_no !== undefined ? p.port_no : (cur.port_no || ch),
    format: p.format || cur.format_code || 'Hi59',
  };
}
function setPending(ch, patch) {
  S.pending[ch] = Object.assign(pendingOf(ch), patch);
  renderInputPanel();
  const el = $('#panel-input [data-row="' + ch + '"]');
  if (el) el.scrollIntoView({ block: 'nearest' });
}

async function scanDecklink() {
  const m = $('#in-status');
  if (m) { m.className = 'msg'; m.textContent = '장치 검색 중…'; }
  try {
    const j = await (await fetch('/api/decklink/devices', { cache: 'no-store' })).json();
    S.dl = S.dl || {};
    S.dl.devices = j.devices || [];
    S.dl.ports = j.ports || [];
    S.dl.ffmpeg = j.ffmpeg;
    S.dl.error = j.error || '';
    if (m) {
      m.className = 'msg' + (j.ok ? '' : ' err');
      m.textContent = j.ok
        ? `SDI 보드 장치 ${j.devices.length}개 발견 · FFmpeg ${j.ffmpeg}`
        : (j.error || 'SDI 보드가 감지되지 않았습니다');
    }
    renderInputPanel();
  } catch (e) {
    if (m) { m.className = 'msg err'; m.textContent = '검색 요청 실패'; }
  }
}

function portConflict(ch, port) {
  return (S.data?.channels || [])
    .filter(c => c.ch !== ch && Number(c.port_no) === Number(port))
    .map(c => c.badge);
}

function inputFields(ch) {
  const p = pendingOf(ch.ch);
  if (p.kind === 'sample') {
    return `<div class="in-fields"><span class="in-hint">기본 테스트 영상 <b>samples/ch${ch.ch}.mp4</b> — 적용하면 이전 주소는 지워지고 이 파일로 돌아갑니다.</span></div>`;
  }
  if (p.kind === 'file') {
    return `<div class="in-fields">
      <input data-in-path="${ch.ch}" value="${escapeAttr(p.path)}" placeholder="예: D:\\SDI_samples\\ch1.mp4 또는 /Users/me/video/ch1.mp4">
      <span class="in-hint">로컬 영상 파일 경로(MP4/MOV/MKV/TS). 없는 파일은 적용되지 않습니다.</span></div>`;
  }
  if (p.kind === 'url') {
    return `<div class="in-fields">
      <input data-in-url="${ch.ch}" value="${escapeAttr(p.url)}" placeholder="https://www.youtube.com/watch?v=… · https://…/live.m3u8 · rtsp://…">
      <span class="in-hint">유튜브·페이지 주소는 yt-dlp로 실제 스트림 주소를 뽑아 연결합니다. 주소가 만료되면 저장한 원래 주소로 자동 재해석합니다.</span></div>`;
  }
  const devOpts = ['<option value="">장치 선택</option>'].concat(
    boardDevices().map(d => `<option value="${escapeAttr(d.name)}" ${p.device === d.name ? 'selected' : ''}>${escapeAttr(d.name)}</option>`)
  ).join('');
  const portOpts = [1, 2, 3, 4, 5, 6, 7, 8].map(n =>
    `<option value="${n}" ${Number(p.port_no) === n ? 'selected' : ''}>포트 ${n}</option>`).join('');
  const fmt = [['Hi59', '1080i59.94'], ['Hp59', '1080p59.94'], ['Hi50', '1080i50'], ['Hp50', '1080p50'],
    ['Hp30', '1080p30'], ['Hp25', '1080p25'], ['Hp24', '1080p24'], ['ntsc', '525i59.94'], ['pal', '625i50']];
  const fmtOpts = fmt.map(([c, l]) => `<option value="${c}" ${p.format === c ? 'selected' : ''}>${l}</option>`).join('');
  const dup = portConflict(ch.ch, p.port_no);
  return `<div class="in-fields">
      <div class="in-line">
        <label>보드 포트</label>
        <select data-in-port="${ch.ch}">${portOpts}</select>
        <label>포맷</label>
        <select data-in-fmt="${ch.ch}">${fmtOpts}</select>
      </div>
      <div class="in-line">
        <select data-in-dev="${ch.ch}" class="grow">${devOpts}</select>
        <input class="dev-name grow" data-in-devname="${ch.ch}" value="${escapeAttr(p.device)}"
          placeholder="장치명 직접 입력 (예: DeckLink SDI Micro)">
      </div>
      <span class="in-hint${dup.length ? ' err' : ''}">${dup.length
        ? `경고: 보드 포트 ${p.port_no}을 ${dup.join(', ')}도 쓰고 있습니다. 적용 후 서버가 중복을 다시 알려 줍니다.`
        : '보드 포트 기본값은 CH 번호입니다. 실장비 연결·동작은 아직 미검증입니다.'}</span>
    </div>`;
}

function renderInputPanel() {
  const p = $('#panel-input');
  if (!S.data) return;
  const dl = S.dl || {};
  const ready = boardReady();
  const rows = S.data.channels.map(ch => {
    const extra = ch.ch > BASE_COUNT;
    const pend = pendingOf(ch.ch);
    const st = ch.input_state || {};
    const stCls = IN_STATE_CLASS[st.state] || 'wait';
    const cur = ch.kind === 'decklink'
      ? (ch.device || '장치 미지정')
      : (ch.source_full || ch.source || '소스 없음');
    const kinds = extra ? ['url', 'file'] : KIND_ORDER;
    const kindOpts = kinds.map(k => {
      const off = k === 'decklink' && !ready;
      return `<option value="${k}" ${pend.kind === k ? 'selected' : ''} ${off ? 'disabled' : ''}>` +
        `${KIND_LABEL[k]}${off ? ' (보드 미감지)' : ''}</option>`;
    }).join('');
    return `<div class="in-row${extra ? ' extra-row' : ''}" data-row="${ch.ch}">
      <div class="in-h">
        <span class="bd">${ch.badge}</span><b>${escapeAttr(ch.title)}</b>
        <span class="kb">${KIND_LABEL[ch.kind] || ch.kind}</span>
        <span class="ist ${stCls}" title="${escapeAttr(st.detail || '')}">${st.text || '-'}</span>
        ${extra ? `<button class="btn small danger" data-del-ch="${ch.ch}" data-badge="${ch.badge}" title="이 보조 소스 지우기">삭제</button>` : ''}
      </div>
      <div class="in-ctl">
        <select data-in-kind="${ch.ch}" aria-label="${ch.badge} 입력 종류">${kindOpts}</select>
        <span class="in-cur" title="${escapeAttr(cur)}">${escapeAttr(cur)}</span>
      </div>
      ${inputFields(ch)}
      <div class="in-foot">
        <button class="btn small go" data-in-apply="${ch.ch}" ${pend.kind === 'decklink' && !ready ? 'disabled' : ''}>적용</button>
        <span class="msg" id="in-msg-${ch.ch}"></span>
      </div>
    </div>`;
  }).join('');

  const warn = (S.data.channels || []).length ? portWarnings(S.data.channels) : '';
  p.innerHTML = `<h4>입력 선택 — 채널마다 종류를 고르고 [적용]</h4>
    <div class="bulk" style="margin-top:0">
      <button class="btn small primary" id="in-add-extra">+ 보조 소스 추가 (CH9~)</button>
      <span class="msg" style="flex:1 1 auto">SDI 8채널은 그대로 두고 유튜브·RTMP·RTSP·HLS·로컬 파일을 덧붙입니다.</span>
    </div>
    <p class="note">입력 종류는 <b>테스트 영상 · 로컬 파일 · 유튜브·스트림 URL · SDI 보드</b> 네 가지입니다.
      종류를 고르면 그에 맞는 칸만 나오고, <b>[적용]을 눌러야 실제로 바뀝니다</b>(고르기만 하면 그대로).
      ${ready ? '' : '<b>SDI 보드는 지금 감지되지 않아 선택할 수 없습니다</b>(코드는 그대로 두고 비활성만).'}</p>
    <div class="field"><label>FFmpeg 경로 (SDI 보드용 · 비우면 자동 탐색)</label>
      <div class="inline"><input id="in-ffmpeg" value="${escapeAttr(S.settings?.decklink?.ffmpeg_path || '')}"
        placeholder="예: /opt/homebrew/bin/ffmpeg">
        <button class="btn small" id="in-scan">장치 검색</button></div>
      <div class="msg${dl.error ? ' err' : ''}" id="in-status">${dl.error ? escapeAttr(dl.error)
        : (dl.devices ? 'SDI 보드 장치 ' + dl.devices.length + '개' : '장치 검색을 눌러 SDI 보드를 찾으세요')}</div>
    </div>
    <div class="bulk">
      <button class="btn small" id="in-all-sample">전체 테스트 영상</button>
      <button class="btn small" id="in-all-board" ${ready ? '' : 'disabled'}
        title="${ready ? '감지된 장치를 포트 1~8에 배정' : 'SDI 보드가 감지되지 않았습니다'}">전체 SDI 보드</button>
      <button class="btn small" id="in-apply-all">선택 일괄 적용</button>
      <span class="msg${S.bulkMsg.ok ? '' : ' err'}" id="in-bulk-msg">${escapeAttr(S.bulkMsg.text)}</span>
    </div>
    ${warn ? `<div class="msg warn" id="in-port-warn">${escapeAttr(warn)}</div>` : '<div class="msg" id="in-port-warn"></div>'}
    <div class="field" style="margin:10px 0 12px">
      <label>주소·경로 하나를 여러 채널에 (빠른 지정)</label>
      <div class="inline">
        <input id="in-url" placeholder="https://www.youtube.com/watch?v=… · https://…/live.m3u8 · D:\\영상.mp4">
        <select id="in-url-ch"><option value="all">8채널 모두</option>
          ${[1, 2, 3, 4, 5, 6, 7, 8].map(n => `<option value="${n}">CH${n}</option>`).join('')}</select>
        <button class="btn small" id="in-url-go">불러오기</button>
      </div>
      <div class="msg" id="in-url-msg">실제 성공·실패 건수를 그대로 보여 줍니다.</div>
    </div>
    ${rows}
    <p class="note" style="margin-top:10px">SDI 보드(DeckLink)는 장치 이름 순서가 곧 포트 순서입니다
      (예: DeckLink Quad 2 → “DeckLink Quad (1)” … “DeckLink Quad (8)”).
      <code>-draw_bars 0</code>은 ffmpeg이 신호 없음에 컬러바를 만들지 않게 하는 설정이지만,
      케이블이 빠졌을 때 실제로 무신호로 잡히는지는 <b>실장비에서 미검증</b>입니다.</p>`;

  const addExtraBtn = $('#in-add-extra');
  if (addExtraBtn) addExtraBtn.onclick = openAddSource;
  $$('#panel-input [data-del-ch]').forEach(b => b.onclick = () =>
    removeExtraChannel(+b.dataset.delCh, b.dataset.badge));
  $('#in-scan').onclick = async () => {
    const path = $('#in-ffmpeg').value.trim();
    await fetch('/api/settings', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ decklink: { ffmpeg_path: path } })
    });
    await loadSettings();
    scanDecklink();
  };

  $$('#panel-input select[data-in-kind]').forEach(sel => sel.onchange = () => {
    // 고르기만 한다 — 적용은 [적용] 버튼에서만.
    setPending(+sel.dataset.inKind, { kind: sel.value });
  });
  $$('#panel-input input[data-in-path]').forEach(inp => inp.oninput = () => {
    S.pending[+inp.dataset.inPath] = Object.assign(pendingOf(+inp.dataset.inPath), { path: inp.value });
  });
  $$('#panel-input input[data-in-url]').forEach(inp => inp.oninput = () => {
    S.pending[+inp.dataset.inUrl] = Object.assign(pendingOf(+inp.dataset.inUrl), { url: inp.value });
  });
  $$('#panel-input select[data-in-port]').forEach(sel => sel.onchange = () => {
    setPending(+sel.dataset.inPort, { port_no: Number(sel.value) });
  });
  $$('#panel-input select[data-in-fmt]').forEach(sel => sel.onchange = () => {
    S.pending[+sel.dataset.inFmt] = Object.assign(pendingOf(+sel.dataset.inFmt), { format: sel.value });
  });
  $$('#panel-input select[data-in-dev]').forEach(sel => sel.onchange = () => {
    const ch = +sel.dataset.inDev;
    setPending(ch, { device: sel.value });
  });
  $$('#panel-input input[data-in-devname]').forEach(inp => inp.oninput = () => {
    S.pending[+inp.dataset.inDevname] = Object.assign(pendingOf(+inp.dataset.inDevname), { device: inp.value });
  });
  $$('#panel-input [data-in-apply]').forEach(b => b.onclick = () => applyChannelInput(+b.dataset.inApply));
  $('#in-all-sample').onclick = () => bulkInput({ mode: 'file' });
  $('#in-all-board').onclick = () => bulkBoard();
  $('#in-apply-all').onclick = () => bulkPending();
  $('#in-url-go').onclick = () => quickSource();
}

function portWarnings(channels) {
  const by = {};
  channels.forEach(c => { (by[c.port_no] = by[c.port_no] || []).push(c.badge); });
  return Object.keys(by).filter(k => by[k].length > 1)
    .map(k => `SDI 보드 포트 ${k}에 ${by[k].join(', ')}가 함께 배정됨(중복)`).join(' · ');
}

function bulkText(j) {
  const s = j.summary || {};
  const bits = [`성공 ${s.ok != null ? s.ok : 0}건`];
  if (s.fail) bits.push(`실패 ${s.fail}건`);
  const errs = (j.errors || []).slice(0, 3).map(e =>
    typeof e === 'string' ? e : `CH${e.ch}: ${e.error}`);
  if (errs.length) bits.push(errs.join(' / '));
  return bits.join(' · ');
}

function showBulk(msg, ok) {
  S.bulkMsg = { text: msg, ok: !!ok };
  const m = $('#in-bulk-msg');
  if (!m) return;
  m.className = 'msg' + (ok ? '' : ' err');
  m.textContent = msg;
}

async function refreshState() {
  await fetchState();                       // 최신 /api/state를 받은 뒤에 다시 그린다
  if (S.drawer === 'input') renderInputPanel();
  if (S.drawer === 'channels') renderChannelPanel();
}

async function applyChannelInput(ch) {
  const p = pendingOf(ch);
  const body = { kind: p.kind };
  if (p.kind === 'file') body.path = p.path;
  if (p.kind === 'url') body.path = p.url;
  if (p.kind === 'decklink') {
    body.device = p.device;
    body.format_code = p.format;
    body.port_no = Number(p.port_no);
  }
  const msg = () => $('#in-msg-' + ch);
  if (msg()) { msg().className = 'msg'; msg().textContent = '적용 중…'; }
  let r, j;
  try {
    r = await fetch(`/api/channels/${ch}/input`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
    });
    j = await r.json();
  } catch (e) {
    if (msg()) { msg().className = 'msg err'; msg().textContent = '요청 실패 — 서버 연결을 확인하세요'; }
    return false;
  }
  if (!r.ok) {
    if (msg()) { msg().className = 'msg err'; msg().textContent = j.detail || '적용 실패'; }
    return false;
  }
  delete S.pending[ch];
  await refreshState();                     // 서버 응답 + 최신 상태로 배지·소스명 즉시 갱신
  const st = (j.input && j.input.input_state) || {};
  if (msg()) {
    msg().className = 'msg ok';
    msg().textContent = `적용됨 · ${KIND_LABEL[j.input?.kind] || ''} · ${st.text || ''}`.trim();
  }
  if (j.warning_text) {
    const w = $('#in-port-warn');
    if (w) { w.className = 'msg warn'; w.textContent = j.warning_text; }
  }
  return true;
}

async function bulkInput(body) {
  const r = await fetch('/api/input/mode', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body)
  });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) { showBulk(j.detail || '일괄 적용 실패', false); return; }
  showBulk(`${body.mode === 'file' ? '전체 테스트 영상' : '전체 SDI 보드'} · ${bulkText(j)}`, j.ok);
  await refreshState();
}

async function bulkBoard() {
  if (!boardReady()) {
    showBulk('SDI 보드가 감지되지 않았습니다. 장치 검색을 먼저 실행하세요.', false);
    return;
  }
  const devs = boardDevices().map(d => d.name);
  showBulk('전체 SDI 보드 적용 중…', true);
  await bulkInput({ mode: 'decklink', devices: devs });
}

async function bulkPending() {
  // 화면에서 채널별로 고른 내용을 그대로 모아 한 번에 적용한다.
  const specs = S.data.channels.filter(c => c.ch <= BASE_COUNT).map(c => {
    const p = pendingOf(c.ch);
    const spec = { ch: c.ch, kind: p.kind };
    if (p.kind === 'file') spec.path = p.path;
    if (p.kind === 'url') spec.path = p.url;
    if (p.kind === 'decklink') {
      spec.device = p.device; spec.format_code = p.format; spec.port_no = Number(p.port_no);
    }
    return spec;
  });
  showBulk('선택 일괄 적용 중…', true);
  const r = await fetch('/api/input/apply', {
    method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ channels: specs })
  });
  const j = await r.json().catch(() => ({}));
  if (!r.ok) { showBulk(j.detail || '일괄 적용 실패', false); return; }
  Object.keys(S.pending).forEach(k => delete S.pending[k]);
  showBulk(`선택 일괄 적용 · ${bulkText(j)}`, j.ok);
  await refreshState();
}

async function quickSource() {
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
  msg.className = 'msg' + (j.ok === false ? ' err' : '');
  const note = j.note ? `${j.note} · ` : '';
  msg.textContent = ch === 'all'
    ? `${note}8채널 일괄 · ${bulkText(j)}`
    : `${note}CH${j.ch} 적용 완료`;
  await refreshState();
}

/* ---------------- 모달: 클립 재생 / 채널 확대 + 실시간 오디오 ----------------
   확대 모달의 영상은 기존 /ws/video 흐름을 그대로 받아 canvas에 그린다(연결 추가 없음).
   소리는 /ws/audio/{ch}로 48kHz·16bit·스테레오 PCM을 받아 AudioBuffer로 이어 붙인다. */
const Z = {
  ch: null, on: false, ws: null, ctx: null, gain: null,
  next: 0, rate: 48000, vol: 0.8, bytes: 0,
};

function addCanvas(ch, cv) {
  const list = canvases[ch] = canvases[ch] || [];
  if (cv && !list.includes(cv)) list.push(cv);
}
function removeCanvas(ch, cv) {
  const list = canvases[ch];
  if (!list) return;
  const i = list.indexOf(cv);
  if (i >= 0) list.splice(i, 1);
}
function setAudioState(text, cls) {
  const el = $('#audio-state');
  if (!el || el.textContent === text && !cls) return;
  el.textContent = text;
  el.className = 'audio-state' + (cls ? ' ' + cls : '');
}
function audioUI() {
  const b = $('#audio-toggle');
  if (!b) return;
  b.textContent = Z.on ? '소리 끄기' : '소리 켜기';
  b.classList.toggle('on', Z.on);
  b.setAttribute('aria-pressed', Z.on ? 'true' : 'false');
  b.disabled = !Z.ch;
}
async function audioStart() {
  if (!Z.ch) return;
  audioStop(true);
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) { setAudioState('이 브라우저는 소리 재생을 지원하지 않습니다', 'err'); return; }
  try { Z.ctx = new AC({ sampleRate: 48000 }); } catch (e) { Z.ctx = new AC(); }
  try { if (Z.ctx.state === 'suspended') await Z.ctx.resume(); } catch (e) { }
  Z.rate = Z.ctx.sampleRate || 48000;
  Z.gain = Z.ctx.createGain();
  Z.gain.gain.value = Z.vol;
  Z.gain.connect(Z.ctx.destination);
  Z.next = 0; Z.bytes = 0; Z.on = true;
  audioUI();
  setAudioState('연결 중…');
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const ws = new WebSocket(`${proto}://${location.host}/ws/audio/${Z.ch}`);
  ws.binaryType = 'arraybuffer';
  Z.ws = ws;
  ws.onmessage = ev => {
    if (typeof ev.data === 'string') {
      try {
        const j = JSON.parse(ev.data);
        if (j.type === 'error') setAudioState(j.message || '이 채널의 소리를 받을 수 없습니다', 'err');
      } catch (e) { }
      return;
    }
    playPCM(ev.data);
  };
  ws.onopen = () => { if (Z.on) setAudioState('재생 중'); };
  ws.onclose = () => { if (Z.on) setAudioState('오디오 연결이 끊겼습니다 — 다시 켜 보세요', 'err'); };
  ws.onerror = () => { };
  window.__sdiAudioState = () => ({ ch: Z.ch, on: Z.on, bytes: Z.bytes, rate: Z.rate,
                                    ctx: Z.ctx ? Z.ctx.state : '' });
}
function audioStop(silent) {
  if (Z.ws) { try { Z.ws.onclose = null; Z.ws.close(); } catch (e) { } Z.ws = null; }
  if (Z.ctx) { try { Z.ctx.close(); } catch (e) { } Z.ctx = null; }
  Z.gain = null; Z.next = 0; Z.on = false;
  audioUI();
  if (!silent && Z.ch) setAudioState('소리 꺼짐 — [소리 켜기]');
}
function resample(x, from, to) {
  if (from === to) return x;
  const n = Math.max(1, Math.round(x.length * to / from));
  const out = new Float32Array(n);
  const step = from / to;
  for (let i = 0; i < n; i++) {
    const pos = i * step, i0 = Math.floor(pos), i1 = Math.min(x.length - 1, i0 + 1);
    const f = pos - i0;
    out[i] = x[i0] * (1 - f) + x[i1] * f;
  }
  return out;
}
function playPCM(buf) {
  if (!Z.ctx || !Z.gain || !buf) return;
  const i16 = new Int16Array(buf);
  const n = i16.length >> 1;
  if (!n) return;
  let l = new Float32Array(n), r = new Float32Array(n);
  for (let i = 0; i < n; i++) {
    l[i] = i16[2 * i] / 32768;
    r[i] = i16[2 * i + 1] / 32768;
  }
  if (Z.rate !== 48000) { l = resample(l, 48000, Z.rate); r = resample(r, 48000, Z.rate); }
  const ab = Z.ctx.createBuffer(2, l.length, Z.rate);
  ab.copyToChannel(l, 0);
  ab.copyToChannel(r, 1);
  const src = Z.ctx.createBufferSource();
  src.buffer = ab;
  src.connect(Z.gain);
  const now = Z.ctx.currentTime;
  if (Z.next < now + 0.02 || Z.next > now + 0.7) Z.next = now + 0.06;   // 밀리면 따라잡는다
  src.start(Z.next);
  Z.next += ab.duration;
  Z.bytes += buf.byteLength || 0;
  setAudioState(`재생 중 · ${Math.round(Z.rate / 100) / 10}kHz`);
}

function openClip(inc) {
  audioStop(true);
  if (Z.ch) removeCanvas(Z.ch, $('#zoom-canvas'));
  Z.ch = null;
  const m = $('#modal');
  m.hidden = false;
  $('#zoom-stage').hidden = true;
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
function openLive(chNo) {
  const ch = (S.data?.channels || []).find(c => c.ch === chNo);
  if (!ch) return;
  const m = $('#modal');
  m.hidden = false;
  $('#zoom-stage').hidden = false;
  const v = $('#modal-video');
  v.hidden = true; v.pause(); v.removeAttribute('src');
  const img = $('#modal-img');
  img.hidden = true; img.removeAttribute('src');
  Z.ch = chNo;
  addCanvas(chNo, $('#zoom-canvas'));
  audioStop(true);
  audioUI();
  renderZoom();
  setAudioState(ch.audio_available ? '소리 꺼짐 — [소리 켜기]' : '이 채널은 소리가 없습니다');
}
function closeModal() {
  audioStop(true);
  if (Z.ch) removeCanvas(Z.ch, $('#zoom-canvas'));
  Z.ch = null;
  $('#modal').hidden = true;
  $('#zoom-stage').hidden = true;
  const v = $('#modal-video'); v.pause(); v.removeAttribute('src');
  $('#modal-img').removeAttribute('src');
}

/* ---------------- 보조 소스(CH9~) 추가·삭제 ---------------- */
function openAddSource() {
  $('#addsrc').hidden = false;
  $('#as-msg').className = 'msg';
  $('#as-msg').textContent = '';
  setTimeout(() => { try { $('#as-title').focus(); } catch (e) { } }, 30);
}
function closeAddSource() { $('#addsrc').hidden = true; }

async function submitAddSource() {
  const title = $('#as-title').value.trim();
  const kind = $('#as-kind').value;
  const path = $('#as-path').value.trim();
  const msg = $('#as-msg');
  if (!path) { msg.className = 'msg err'; msg.textContent = '주소나 파일 경로를 입력하세요.'; return; }
  msg.className = 'msg'; msg.textContent = '추가하는 중… (유튜브 주소는 몇 초 걸립니다)';
  $('#as-go').disabled = true;
  try {
    const r = await fetch('/api/channels/extras', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ title, kind, path }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) {
      msg.className = 'msg err';
      msg.textContent = j.detail || '추가하지 못했습니다.';
      return;
    }
    msg.className = 'msg ok';
    msg.textContent = `${j.channel?.badge || 'CH'} ${j.channel?.title || ''} 추가됨` + (j.note ? ` · ${j.note}` : '');
    $('#as-title').value = ''; $('#as-path').value = '';
    await refreshState();
    await loadDiagram(true);
    setTimeout(closeAddSource, 900);
  } catch (e) {
    msg.className = 'msg err';
    msg.textContent = '요청 실패 — 서버 연결을 확인하세요.';
  } finally {
    $('#as-go').disabled = false;
  }
}

async function removeExtraChannel(ch, badge) {
  if (!confirm(`${badge} 보조 소스를 지울까요? 감시·녹화에서 빠집니다.`)) return;
  try {
    const r = await fetch(`/api/channels/${ch}`, { method: 'DELETE' });
    if (!r.ok) {
      alert((await r.json().catch(() => ({}))).detail || '지우지 못했습니다.');
      return;
    }
    await refreshState();
    await loadDiagram(true);
    if (S.drawer === 'input') renderInputPanel();
    if (S.drawer === 'channels') renderChannelPanel();
  } catch (e) {
    alert('요청 실패 — 서버 연결을 확인하세요.');
  }
}

/* ---------------- 업데이트 (v1.0.4) ----------------
   서버가 GitHub 릴리즈를 조회하고(/api/update/check), 내려받기 진행률을 알려 주면
   (/api/update/status) 화면이 그대로 보여 준다. 적용은 조정실 PC(로컬)에서만 된다. */
const U = { info: null, status: null, timer: null, checking: false };

function updMsg(text, cls) {
  const el = $('#upd-state');
  el.className = 'upd-state' + (cls ? ' ' + cls : '');
  el.textContent = text;
}

function stopUpdPoll() {
  if (U.timer) clearInterval(U.timer);
  U.timer = null;
}

function startUpdPoll() {
  stopUpdPoll();
  U.timer = setInterval(refreshUpdateStatus, 800);
}

function updKindLabel(ctx) {
  const names = { installer: '윈도우 설치형', portable: '윈도우 포터블', bundle: 'macOS 앱', source: '소스 실행' };
  const name = names[ctx?.kind] || ctx?.kind || '';
  return name + (ctx?.supported ? ' · 자동 적용 가능' : ' · 자동 적용 불가');
}

function showUpdFile(path, visible) {
  const box = $('#upd-file');
  if (!box) return;
  const p = path || '';
  box.hidden = !(visible && p);
  $('#upd-file-path').textContent = p;
  // 폴더 열기는 조정실 PC에서만 — 원격 화면은 읽기 전용(서버도 403).
  $('#upd-open').hidden = !!S.readOnly;
}

async function openUpdFolder() {
  if (S.readOnly) { updMsg('폴더 열기는 조정실 PC에서만 할 수 있습니다.', 'err'); return; }
  try {
    const j = await (await fetch('/api/update/open-folder', { method: 'POST' })).json();
    if (!j.ok) updMsg(j.error || '폴더를 열지 못했습니다.', 'err');
    else if (j.path) $('#upd-file-path').textContent = j.path;
  } catch (e) {
    updMsg('폴더를 열지 못했습니다 — 서버 연결을 확인하세요.', 'err');
  }
}

async function openUpdate() {
  $('#upd').hidden = false;
  $('#upd-cur').textContent = 'v' + (S.data?.version || '');
  $('#upd-notes').hidden = true;
  $('#upd-notes').textContent = '';
  $('#upd-bar').hidden = true;
  $('#upd-apply').hidden = true;
  $('#upd-apply').disabled = false;
  $('#upd-download').disabled = false;
  showUpdFile('', false);
  $('#upd-ro').hidden = !S.readOnly;
  try {
    const j = await (await fetch('/api/update/info', { cache: 'no-store' })).json();
    $('#upd-kind').textContent = updKindLabel(j.context);
    if (j.context && !j.context.supported && j.context.reason) {
      $('#upd-sub').textContent = j.context.reason;
    }
  } catch (e) { }
  await refreshUpdateStatus();
  if (!U.status || ['idle', 'error', 'checking'].includes(U.status.state)) checkUpdate();
  else renderUpdateStatus(U.status);
}

function closeUpdate() {
  $('#upd').hidden = true;
  stopUpdPoll();
}

async function checkUpdate() {
  if (U.checking) return;
  U.checking = true;
  $('#upd-check').disabled = true;
  updMsg('최신 버전을 확인하는 중…');
  try {
    const j = await (await fetch('/api/update/check', { cache: 'no-store' })).json();
    U.info = j;
    renderUpdateInfo(j);
  } catch (e) {
    updMsg('확인하지 못했습니다 — 서버 연결을 확인하세요.', 'err');
  } finally {
    U.checking = false;
    $('#upd-check').disabled = false;
  }
}

function renderUpdateInfo(j) {
  $('#upd-cur').textContent = 'v' + (j.current || '');
  if (!j.ok) {
    updMsg(j.error || '최신 버전을 확인하지 못했습니다.', 'err');
    return;
  }
  $('#upd-latest').textContent = 'v' + j.latest;
  $('#upd-date').textContent = (j.published || '').slice(0, 10);
  if (j.page) $('#upd-release').href = j.page;
  const notes = $('#upd-notes');
  if (j.notes) { notes.hidden = false; notes.textContent = j.notes; }
  if (j.has_update) {
    const a = j.asset || {};
    const size = a.size ? ` · ${(a.size / 1048576).toFixed(1)}MB` : '';
    updMsg(`새 버전 v${j.latest} 이 있습니다.` + (a.name ? `\n받을 파일: ${a.name} (${j.install_kind === 'portable' ? '포터블' : (j.install_kind === 'bundle' ? 'macOS' : '설치형')}${size})` : ''), 'ok');
    $('#upd-download').hidden = !a.url;
  } else {
    updMsg(`최신 버전입니다 (v${j.current}).`);
    $('#upd-download').hidden = true;
  }
}

async function downloadUpdate() {
  $('#upd-download').disabled = true;
  try {
    const j = await (await fetch('/api/update/download', { method: 'POST' })).json();
    if (!j.ok) {
      updMsg(j.error || '내려받기를 시작하지 못했습니다.', 'err');
      $('#upd-download').disabled = false;
      return;
    }
    $('#upd-bar').hidden = false;
    $('#upd-progress').style.width = '0%';
    $('#upd-pct').textContent = '0%';
    $('#upd-apply').hidden = true;
    showUpdFile('', false);
    updMsg('내려받는 중…');
    startUpdPoll();
  } catch (e) {
    updMsg('내려받기를 시작하지 못했습니다 — 서버 연결을 확인하세요.', 'err');
    $('#upd-download').disabled = false;
  }
}

async function refreshUpdateStatus() {
  try {
    const j = await (await fetch('/api/update/status', { cache: 'no-store' })).json();
    U.status = j;
    renderUpdateStatus(j);
  } catch (e) { }
}

function renderUpdateStatus(j) {
  const bar = $('#upd-bar'), fill = $('#upd-progress'), pct = $('#upd-pct');
  if (!j) return;
  if (j.state === 'downloading') {
    bar.hidden = false;
    const p = Math.max(0, Math.min(100, j.progress || 0));
    fill.style.width = p + '%';
    pct.textContent = `${p.toFixed(0)}%` + (j.total ? ` · ${j.received_text}/${j.total_text}` : '');
    updMsg(j.message || '내려받는 중…');
    $('#upd-download').hidden = false;
    $('#upd-download').disabled = true;
    startUpdPoll();
  } else if (j.state === 'ready') {
    stopUpdPoll();
    bar.hidden = false; fill.style.width = '100%';
    pct.textContent = '100% · ' + (j.verified || '확인');
    updMsg(j.message || '내려받기 완료 — [적용하고 재시작]을 누르세요.', 'ok');
    showUpdFile(j.downloaded, true);
    $('#upd-download').hidden = true;
    $('#upd-download').disabled = false;
    $('#upd-apply').hidden = false;
  } else if (j.state === 'applying') {
    stopUpdPoll();
    updMsg(j.message || '앱을 닫고 새 버전으로 다시 엽니다…', 'ok');
    showUpdFile(j.downloaded, true);
    $('#upd-apply').disabled = true;
  } else if (j.state === 'error') {
    stopUpdPoll();
    bar.hidden = true;
    updMsg(j.error || j.message || '오류가 발생했습니다.', 'err');
    // 적용이 실패해도 다시 내려받지 않고 받아 둔 파일을 찾아갈 수 있게 경로를 남긴다.
    showUpdFile(j.downloaded, true);
    $('#upd-download').disabled = false;
    $('#upd-download').hidden = false;
  }
}

async function applyUpdate() {
  if (S.readOnly) { updMsg('적용은 조정실 PC에서만 할 수 있습니다.', 'err'); return; }
  if (!confirm('앱을 닫고 새 버전으로 다시 엽니다. 지금 적용할까요?')) return;
  $('#upd-apply').disabled = true;
  try {
    const j = await (await fetch('/api/update/apply', { method: 'POST' })).json();
    if (!j.ok) {
      updMsg(j.error || '적용하지 못했습니다.', 'err');
      showUpdFile(U.status && U.status.downloaded, true);
      $('#upd-apply').disabled = false;
      return;
    }
    updMsg(j.message || '적용 중… 잠시 뒤 앱이 다시 열립니다.', 'ok');
  } catch (e) {
    updMsg('적용하지 못했습니다 — 서버 연결을 확인하세요.', 'err');
    $('#upd-apply').disabled = false;
  }
}

/* ---------------- 설정 로드 ---------------- */
async function loadSettings() {
  try {
    const j = await (await fetch('/api/settings', { cache: 'no-store' })).json();
    S.settings = j.settings; S.local = j.local;
    S.readOnly = !j.local || new URLSearchParams(location.search).get('view') === 'remote';
    const st = j.storage || {};
    STORE.current = st.current || '';
    STORE.meta = `클립 ${st.clips_count ?? 0}개 · 남은 공간 ${st.free_text || '-'}`
      + (st.pointer ? ` · 위치 기억 파일: ${st.pointer}` : '');
    STORE.note = '경로를 바꾸면 바로 적용됩니다(다음 저장부터 새 폴더). 위치는 기억되어 다음 실행에도 유지됩니다.';
    applyRole();
  } catch (e) { }
}
function applyRole() {
  $('#ro-pill').hidden = !S.readOnly;
  $('#btn-fault').hidden = S.readOnly;
  $('#btn-settings').hidden = S.readOnly;
  /* [프로그램 종료]는 조정실 PC 화면에서만 — 사내망 화면은 서버를 끝낼 수 없다 */
  const quit = $('#btn-quit');
  if (quit) quit.hidden = !S.local || S.readOnly;
  const add = $('#btn-add-source');
  if (add) add.hidden = S.readOnly;
  const ed = $('#btn-edit-diagram');
  if (ed) ed.hidden = S.readOnly;
}

/* 프로그램 종료 — 서버·수신 스레드까지 끝낸다. 실수 방지를 위해 확인을 먼저 받는다. */
async function quitApp() {
  if (!confirm('프로그램을 종료할까요?\n감시 서버와 수신 스레드가 모두 끝나고, 사내망 화면도 끊깁니다.')) return;
  const btn = $('#btn-quit');
  if (btn) { btn.disabled = true; btn.textContent = '종료 중…'; }
  try {
    const r = await fetch('/api/shutdown', { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j.ok) throw new Error(j.detail || ('HTTP ' + r.status));
    const q = $('#quit-screen');
    if (q) q.hidden = false;
  } catch (err) {
    if (btn) { btn.disabled = false; btn.textContent = '프로그램 종료'; }
    alert('종료하지 못했습니다: ' + (err && err.message ? err.message : err));
  }
}

function clock() {
  const d = new Date(), p = n => String(n).padStart(2, '0');
  $('#clock').textContent = `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  $('#today').textContent = `${d.getMonth() + 1}-${p(d.getDate())} ${'일월화수목금토'[d.getDay()]}요일`;
}

async function boot() {
  clock(); setInterval(clock, 1000);
  try {
    const g = localStorage.getItem('sdi.grid');
    if (GRID_MODES.includes(g)) S.grid = g;          // 격자 선택은 이 기기에 기억
  } catch (e) { }
  await loadSettings();
  await loadDiagram();               // 저장된 배치·화살표를 먼저 받아 첫 화면부터 같은 도면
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
  $('#btn-add-source').onclick = openAddSource;
  $('#grid-pick').onclick = e => {
    const b = e.target.closest('button[data-grid]');
    if (b && b.dataset.grid) setGridMode(b.dataset.grid);
  };
  $('#btn-edit-diagram').onclick = () => setDiagramEditing(!DG.editing);
  $('#btn-diagram-reset').onclick = resetDiagram;
  $('#dgb-link').onclick = () => dgConnect(!DG.connect);
  $('#dgb-flip').onclick = flipEdge;
  $('#dgb-del').onclick = deleteEdge;
  $('#dgb-cancel').onclick = cancelPick;
  $('#links').addEventListener('click', e => {
    const hit = e.target.closest('[data-edge]');
    if (!hit || !DG.editing) return;
    DG.selEdge = Number(hit.dataset.edge);
    DG.selNode = 0;
    refreshSel();
    drawLinks(true);
  });
  document.addEventListener('pointermove', dgMove);
  document.addEventListener('pointerup', dgUp);
  document.addEventListener('pointercancel', dgUp);
  $('#addsrc-close').onclick = closeAddSource;
  $('#as-cancel').onclick = closeAddSource;
  $('#as-go').onclick = submitAddSource;
  $('#addsrc').onclick = e => { if (e.target.id === 'addsrc') closeAddSource(); };
  $('#audio-toggle').onclick = () => { if (Z.on) audioStop(false); else audioStart(); };
  const vol = $('#audio-vol');
  try {
    const savedVol = localStorage.getItem('sdi.vol');
    if (savedVol != null) { vol.value = savedVol; Z.vol = Number(savedVol) / 100; }
  } catch (e) { }
  $('#audio-vol-tx').textContent = vol.value + '%';
  vol.oninput = () => {
    Z.vol = Number(vol.value) / 100;
    $('#audio-vol-tx').textContent = vol.value + '%';
    if (Z.gain) Z.gain.gain.value = Z.vol;
    try { localStorage.setItem('sdi.vol', vol.value); } catch (e) { }
  };
  $('#drawer-close').onclick = closeDrawer;
  $('#scrim').onclick = closeDrawer;
  $('#modal-close').onclick = closeModal;
  $('#modal').onclick = e => { if (e.target.id === 'modal') closeModal(); };
  $('#btn-update').onclick = openUpdate;
  $('#btn-quit').onclick = quitApp;
  $('#upd-close').onclick = closeUpdate;
  $('#upd').onclick = e => { if (e.target.id === 'upd') closeUpdate(); };
  $('#upd-check').onclick = checkUpdate;
  $('#upd-download').onclick = downloadUpdate;
  $('#upd-apply').onclick = applyUpdate;
  $('#upd-open').onclick = openUpdFolder;
  $('#upd-copy').onclick = async () => {
    const btn = $('#upd-copy'), text = $('#upd-cmd').textContent;
    try {
      await navigator.clipboard.writeText(text);
      btn.textContent = '복사됨';
    } catch (e) {
      const r = document.createRange();
      r.selectNodeContents($('#upd-cmd'));
      const sel = getSelection(); sel.removeAllRanges(); sel.addRange(r);
      btn.textContent = '선택됨 — Ctrl/⌘+C';
    }
    setTimeout(() => { btn.textContent = '명령 복사'; }, 1800);
  };
  $$('.dtab').forEach(b => b.onclick = () => switchPanel(b.dataset.panel));
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && DG.editing && (DG.connect || DG.selNode || DG.selEdge >= 0)) {
      cancelPick(); return;
    }
    if (e.key === 'Escape') { closeModal(); closeDrawer(); closeUpdate(); closeAddSource(); }
    if (e.target && /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) return;
    if (e.key === '1') setView('multiview');
    if (e.key === '2') setView('diagram');
  });
  window.addEventListener('resize', () => { if (DGDRAG) dgUp(); layoutNodes(); drawLinks(true); });
  let saved = 'multiview';
  try { saved = localStorage.getItem('sdi.view') || 'multiview'; } catch (e) { }
  setView(saved === 'diagram' ? 'diagram' : 'multiview');
}

boot();
