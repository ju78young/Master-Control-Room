'use strict';
/* SDI 주조정실 출력 감시 — PC/사내망 웹 화면.
   상태: /ws/state (JSON 1초) · 영상: /ws/video (채널 1바이트 + 시각 4바이트 + JPEG) */

const $ = (s, r = document) => r.querySelector(s);
const $$ = (s, r = document) => Array.from(r.querySelectorAll(s));

/* 핵심 버튼 방어(v1.1.10): 화면 일부가 없거나 시작 중 다른 코드가 오류를 내도
   메뉴 닫기·업데이트 확인은 살아 있어야 한다. 요소가 없으면 조용히 건너뛴다. */
function safeBind(selector, handler, event = 'click') {
  try {
    const el = typeof selector === 'string' ? $(selector) : selector;
    if (!el || typeof el.addEventListener !== 'function') {
      // 스크립트보다 뒤에 있는 요소는 아직 DOM에 없을 수 있다. 조용히 버리면
      // 창은 뜨는데 안의 버튼만 안 먹는 사고가 나므로, DOM 완성 뒤 다시 연결한다.
      if (typeof selector === 'string' && document.readyState === 'loading') {
        document.addEventListener('DOMContentLoaded', () => safeBind(selector, handler, event), { once: true });
        return true;
      }
      return false;
    }
    el.addEventListener(event, handler);
    return true;
  } catch (e) {
    console.error('버튼 연결 실패:', selector, e);
    return false;
  }
}
function safeRun(label, fn) {
  try { return fn(); } catch (e) { console.error(label + ' 실패:', e); return undefined; }
}
function setHidden(selector, hidden) {
  const el = $(selector);
  if (el) el.hidden = !!hidden;
  return el;
}
function setDisabled(selector, disabled) {
  const el = $(selector);
  if (el) el.disabled = !!disabled;
  return el;
}
function setText(selector, text) {
  const el = $(selector);
  if (el) el.textContent = text;
  return el;
}

/* 장애 이력 방어(v1.1.10): 옛 형식·깨진 기록 하나 때문에 이력 화면과
   메뉴 전체가 멈추지 않게, 화면에 쓰기 전에 모든 칸에 기본값을 채운다.
   긴 글도 잘라 거대한 DOM이 화면을 얼리지 않게 한다. */
function incidentObject(value) {
  return value && typeof value === 'object' && !Array.isArray(value) ? value : {};
}
function incidentText(value, fallback = '', maxLength = 500) {
  let text = '';
  if (typeof value === 'string') text = value.trim();
  else if (typeof value === 'number' && Number.isFinite(value)) text = String(value);
  if (!text) text = fallback;
  return text.length > maxLength ? text.slice(0, maxLength) + '…' : text;
}
function incidentNumber(value, fallback = 0) {
  if (typeof value === 'boolean') return fallback;
  const n = Number(value);
  return Number.isFinite(n) ? n : fallback;
}
function incidentView(raw) {
  const valid = !!raw && typeof raw === 'object' && !Array.isArray(raw);
  const i = incidentObject(raw);
  const verdict = incidentObject(i.verdict);
  const media = incidentObject(i.media);
  const gradeNumber = incidentNumber(i.grade, 0);
  const grade = [0, 1, 2].includes(gradeNumber) ? gradeNumber : 0;
  const startedAt = incidentText(i.started_at, '', 80);
  const timeMatch = startedAt.match(/T(\d{2}:\d{2}:\d{2})/);
  const label = incidentText(i.label, '증상 정보 없음', 200);
  return {
    invalid: !valid,
    id: incidentText(i.id, '', 200),
    ch: incidentNumber(i.ch, 0),
    grade,
    grade_text: incidentText(i.grade_text, grade === 1 ? '1등급' : grade === 2 ? '2등급' : '경고', 50),
    badge: incidentText(i.badge, valid ? 'CH?' : '기록', 50),
    title: incidentText(i.title, valid ? '제목 없음' : '형식 오류', 200),
    label,
    label_display: incidentText(i.label_display, label, 250),
    status: incidentText(i.status, '상태 없음', 50),
    duration_sec: Math.max(0, incidentNumber(i.duration_sec, 0)),
    started_at: startedAt,
    started_time: timeMatch ? timeMatch[1] : '--:--:--',
    test: !!i.test,
    verdict: {
      cause: incidentText(verdict.cause, '판정 정보 없음'),
      note: incidentText(verdict.note),
      action: incidentText(verdict.action),
      chain: incidentText(verdict.chain),
    },
    media: {
      clip: incidentText(media.clip, '', 1000),
      snapshot: incidentText(media.snapshot, '', 1000),
      graph: incidentText(media.graph, '', 1000),
    },
  };
}
function incidentList() {
  return Array.isArray(S.data?.incidents) ? S.data.incidents : [];
}
const FAULT_LABEL = { black: '블랙', freeze: '프리즈', nosignal: '무신호', mute: '무음', subtitle: '자막 정지', clip: '클리핑' };

const S = {
  data: null, settings: null, local: true, readOnly: false,
  previewProfiles: [],
  view: 'multiview', drawer: null, pending: {}, dl: null, bulkMsg: { text: '', ok: true },
  layout: 'even-2x4', display: null, layoutMeta: [],
  alarmOpen: false, alarmAck: new Set(),
  // v1.1.0 — 파일 찾기·일괄 넣기·텔레그램 창
  pick: { paths: [], channels: [] }, demoMsg: { text: '', ok: true },
  tg: { open: false, timer: 0 },
  // v1.1.2 — 장애 기준 표(항목 정의·제외 세부 기준)
  issueMeta: [], exclFields: [], rulesMsg: { text: '', ok: true },
};
const STORE = { current: '', meta: '', note: '' };
const canvases = {};   // ch -> [canvas...]
const cells = {};      // ch -> element
const nodes = {};      // ch -> element
const timelines = {};  // ch -> [60 segments]

/* ---------------- 셀·계통도 노드 구성 (기본 8채널 + 보조 소스) ---------------- */
const BASE_COUNT = 8;
let chanSig = '';

/* ---------------- 멀티뷰어 레이아웃 템플릿 (v1.1.16) --------------
   방송 주조정실 멀티뷰어 프리셋 15종. 정의는 서버(sdi_monitor/layouts.py) 한 곳에 있고,
   화면은 /api/settings의 `layout_templates`로 받아 그대로 그린다 — 목록이 어긋나지 않는다.
     균등   2×2 · 3×2 · 4×2(기본) · 3×3 · 4×3 · 4×4
     대형   듀얼(1×2) · 메인1+우3 · 1+우4 · 1+우·하5 · 1+우·하7 · 대형2+하단8
     PGM    PGM 대형 좌측 · PGM 대형 중앙 · PGM + Preview 대형
   타일 하나 = [c1, r1, c2, r2] — 1부터 세는 격자 칸의 포함 범위(칸 단위).
   대형 타일은 여러 칸을 차지하므로, 배치는 CSS grid에 그대로 옮겨 그린다. */
const LAYOUT_KEYS = ['even-2x2', 'even-3x2', 'even-2x4', 'even-3x3', 'even-4x3', 'even-4x4',
  'mv-dual', 'mv-1plus3', 'mv-1plus4', 'mv-1plus5', 'mv-1plus7', 'mv-2plus8',
  'pgm-left', 'pgm-center', 'pgm-preview'];
const LAYOUT_ALIASES = {
  'even-4x2': 'even-2x4', '4x2': 'even-2x4', '4x4': 'even-4x4', '4x3': 'even-4x3',
  '3x2': 'even-3x2', '2x2': 'even-2x2', '3x3': 'even-3x3', 'auto': 'even-2x4',
};
const LAYOUT_DEFAULT = 'even-2x4';
const GRID_MODES = LAYOUT_KEYS;   // 예전 이름 — 호환용
let LAYOUT_DEFS = {};             // 서버 목록으로 채운다(indexLayoutDefs)

function evenTiles(cols, rows) {
  const out = [];
  for (let r = 1; r <= rows; r++) for (let c = 1; c <= cols; c++) out.push([c, r, c, r]);
  return out;
}
function gridFromKey(key) {           // 'even-4x3' → {cols:4, rows:3}
  const m = /^even-(\d)x(\d)$/.exec(key || '');
  return m ? { cols: +m[1], rows: +m[2] } : null;
}
function indexLayoutDefs(list) {
  // 서버가 준 목록으로 화면용 표를 채운다(타일이 없으면 even 격자로 계산).
  const out = {};
  (list || []).forEach(t => {
    if (!t || !t.key) return;
    const cols = +t.cols || 4, rows = +t.rows || 2;
    const tiles = (Array.isArray(t.tiles) && t.tiles.length)
      ? t.tiles.map(r => r.slice(0, 4)) : evenTiles(cols, rows);
    out[t.key] = { key: t.key, label: t.label || t.key, desc: t.desc || '',
      group: t.group || '', group_label: t.group_label || '', cols, rows, tiles,
      big_slots: t.big_slots || [], pvw_slot: (t.pvw_slot == null ? -1 : +t.pvw_slot) };
  });
  LAYOUT_DEFS = out;
  return out;
}
function layoutDef(key) {
  if (LAYOUT_DEFS[key]) return LAYOUT_DEFS[key];
  const g = gridFromKey(key);
  if (g) return { key, label: `${g.cols}×${g.rows} 균등`, desc: '', cols: g.cols, rows: g.rows,
                  tiles: evenTiles(g.cols, g.rows), big_slots: [], pvw_slot: -1 };
  return LAYOUT_DEFS[LAYOUT_DEFAULT]
    || { key: LAYOUT_DEFAULT, label: '4×2 균등', cols: 4, rows: 2,
         tiles: evenTiles(4, 2), big_slots: [], pvw_slot: -1 };
}
function layoutKey() {
  const raw = (S.display && S.display.layout) || S.layout || LAYOUT_DEFAULT;
  const k = LAYOUT_ALIASES[raw] || raw;
  return (LAYOUT_DEFS[k] || gridFromKey(k) || LAYOUT_KEYS.includes(k)) ? k : LAYOUT_DEFAULT;
}
function pgmChannel() { return (S.display && +S.display.pgm_channel) || 1; }
function pvwChannel() { return (S.display && +S.display.pvw_channel) || 2; }

function layoutPlan(count) {
  const key = layoutKey();
  const def = layoutDef(key);
  const tiles = def.tiles && def.tiles.length ? def.tiles : evenTiles(def.cols, def.rows);
  const slots = tiles.length;
  return { mode: key, label: def.label, cols: def.cols, rows: def.rows, tiles, slots,
           big_slots: def.big_slots || [], pvw_slot: (def.pvw_slot == null ? -1 : def.pvw_slot),
           strip: count > slots, pgm: pgmChannel(), pvw: pvwChannel() };
}
const gridPlan = layoutPlan;   // 예전 이름 — 호환용

function slotMap(chs, plan) {
  // 채널 번호 → 타일 번호. PGM 레이아웃은 PGM/Preview를 대형 타일에 먼저 앉힌다.
  const map = new Map();
  const pinned = new Map();                 // 타일 번호 → 채널
  if (plan.mode.startsWith('pgm') && plan.big_slots.length) {
    const pgm = chs.find(c => c.ch === plan.pgm);
    if (pgm) pinned.set(plan.big_slots[0], pgm.ch);
    if (plan.pvw_slot >= 0) {
      const pv = chs.find(c => c.ch === plan.pvw && !Array.from(pinned.values()).includes(c.ch));
      if (pv) pinned.set(plan.pvw_slot, pv.ch);
    }
  }
  const used = new Set(pinned.values());
  const rest = chs.map(c => c.ch).filter(ch => !used.has(ch));
  let i = 0;
  for (let s = 0; s < plan.tiles.length; s++) {
    if (pinned.has(s)) { map.set(pinned.get(s), s); continue; }
    if (i >= rest.length) break;
    map.set(rest[i++], s);
  }
  return map;
}

function applyGridPlan(count) {
  const plan = layoutPlan(count);
  const g = $('#grid-main');
  if (g) {
    g.style.setProperty('--cols', plan.cols);
    g.style.setProperty('--rows', plan.rows);
    g.dataset.rows = plan.rows;
    g.dataset.cols = plan.cols;
    g.className = 'grid layout-' + plan.mode;
  }
  const em = $('#mv-count');
  if (em) {
    const stripTx = (plan.strip && count > plan.slots) ? ' + 보조 띠' : '';
    em.textContent = `${count}채널 · ${plan.label}${stripTx}`;
  }
  const tab = $('#tab-mv-name');
  if (tab) tab.textContent = `${plan.label} 멀티뷰어`;
  const sel = $('#layout-select');
  if (sel) sel.value = plan.mode;
  return plan;
}

async function setLayout(mode) {
  const key = LAYOUT_ALIASES[mode] || mode;
  if (!(LAYOUT_DEFS[key] || LAYOUT_KEYS.includes(key)) || key === layoutKey()) return;
  mode = key;
  S.layout = mode;
  if (!S.display) S.display = {};
  S.display.layout = mode;
  try { localStorage.setItem('sdi.layout', mode); } catch (e) { }
  chanSig = '';                    // 다음 render에서 타일을 다시 만든다
  render();
  updateLayoutMini();
  try {
    await fetch('/api/settings', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ display: { layout: mode } }),
    });
  } catch (e) { /* 저장은 다음에 — 화면은 이미 바뀐다 */ }
}
const setGridMode = setLayout;   // 예전 이름 — 호환용

/* ---------------- 레이아웃 미니 미리보기 (v1.1.16) ----------------
   타일 사각형을 작은 격자 그림으로 그린다 — 상단 선택과 설정 카드가 같이 쓰는
   같은 그림이라, 이름만 보지 않고도 모양으로 고를 수 있다. */
function layoutMini(def, extraClass) {
  const cols = +def.cols || 4, rows = +def.rows || 2;
  const tiles = (def.tiles && def.tiles.length) ? def.tiles : evenTiles(cols, rows);
  const parts = tiles.slice(0, 24).map(([c1, r1, c2, r2]) =>
    `<i class="${(c2 > c1 || r2 > r1) ? 'big' : ''}"` +
    ` style="grid-column:${c1} / ${c2 + 1};grid-row:${r1} / ${r2 + 1}"></i>`).join('');
  return `<span class="lv-mini${extraClass ? ' ' + extraClass : ''}" aria-hidden="true"` +
    ` style="grid-template-columns:repeat(${cols},minmax(0,1fr));` +
    `grid-template-rows:repeat(${rows},minmax(0,1fr))">${parts}</span>`;
}
function updateLayoutMini() {
  const box = $('#layout-mini');
  if (box) box.innerHTML = layoutMini(layoutDef(layoutKey()));
}
function fillLayoutSelect() {
  // 상단 레이아웃 선택 — 서버 목록을 묶음(균등·대형·PGM)으로 나눠 채운다.
  const sel = $('#layout-select');
  const list = (S.layoutMeta && S.layoutMeta.length) ? S.layoutMeta : null;
  if (sel && list) {
    const groups = [];
    list.forEach(t => {
      const name = t.group_label || '레이아웃';
      let g = groups.find(x => x.name === name);
      if (!g) { g = { name, items: [] }; groups.push(g); }
      g.items.push(t);
    });
    sel.innerHTML = groups.map(g =>
      `<optgroup label="${escapeAttr(g.name)}">` + g.items.map(t =>
        `<option value="${escapeAttr(t.key)}">${escapeAttr(t.label)}` +
        `${t.slots ? ` · ${t.slots}채널` : ''}</option>`).join('') + '</optgroup>').join('');
    sel.value = layoutKey();
  }
  updateLayoutMini();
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
  const slots = slotMap(chs, plan);      // 채널 → 타일 번호(없으면 아래 보조 띠)
  // v1.1.17 — 화면을 다시 만들기 전에 돌던 <video>·hls를 정리한다(메모리·연결 누수 방지)
  Object.keys(HV.hls).forEach(k => { try { HV.hls[k].destroy(); } catch (e) { } delete HV.hls[k]; });
  grid.innerHTML = '';
  strip.innerHTML = '';
  for (let i = 0; i < chs.length; i++) {
    const ch = chs[i];
    const extra = ch.ch > BASE_COUNT;
    const slot = slots.has(ch.ch) ? slots.get(ch.ch) : -1;
    const toStrip = slot < 0;            // 격자에 안 들어가면 아래 띠로
    const el = document.createElement('div');
    el.className = 'cell' + (extra ? ' extra' : '')
      + (slot >= 0 && (plan.big_slots || []).includes(slot) ? ' pgm-big' : '')
      + (slot >= 0 && plan.pvw_slot === slot ? ' pvw-big' : '');
    if (slot >= 0 && plan.tiles[slot]) {
      // 타일 사각형 → CSS grid 위치(칸 단위). 대형 타일은 여러 칸을 차지한다.
      const [c1, r1, c2, r2] = plan.tiles[slot];
      el.style.gridColumn = `${c1} / ${c2 + 1}`;
      el.style.gridRow = `${r1} / ${r2 + 1}`;
    }
    el.id = 'cell-' + ch.ch;
    el.innerHTML = `
      <div class="cv">
        <canvas width="640" height="360"></canvas>
        <video class="hv" hidden playsinline muted preload="auto" disablepictureinpicture></video>
        <span class="video-tag" hidden>GPU 재생</span>
        <div class="cell-head">
          <span class="badge">CH${ch.ch}</span>
          <span class="title"></span>
          <span class="in-st"></span>
          <span class="role"></span>
          <button class="cell-demo" data-demo="${ch.ch}" title="이 채널 신호를 실제로 끊긴 것처럼 만듭니다(시험) — 계통도 장애·알람까지 그대로 흐릅니다" aria-label="${ch.badge} 신호 끊기(테스트)">끊기</button>
          <button class="cell-alarm" data-alarm="${ch.ch}" aria-pressed="false" title="${ch.badge} 알람 끄기 — 이 채널만 텔레그램 알림을 멈춥니다(감시는 그대로)" aria-label="${ch.badge} 알림 켜기/끄기">🔔</button>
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
    const tileCv = el.querySelector('canvas');
    canvases[ch.ch] = [tileCv];
    dgWatchCanvas(tileCv);
    // v1.1.17 — 타일의 <video>(GPU 직접 재생) 이벤트를 물려 둔다
    const hvEl = el.querySelector('video.hv');
    if (hvEl) hvWatchPlaying(ch.ch, hvEl);
    delete HV.on[ch.ch];
    delete HV.fail[ch.ch];
    delete HV.el[ch.ch];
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
    // 신호 끊기 — 이 채널만 신호를 끊어 계통도·알람을 시험한다(카드 클릭=확대와 겹치지 않게 막는다)
    const demo = $('.cell-demo', el);
    if (demo) demo.addEventListener('click', e => {
      e.stopPropagation();
      toggleDemo(ch.ch);
    });
    // 알림 켜기/끄기 — 이 채널만 텔레그램 알람을 멈춘다(v1.1.17)
    const alb = $('.cell-alarm', el);
    if (alb) alb.addEventListener('click', e => {
      e.stopPropagation();
      toggleAlarmMute(ch.ch);
    });
  }
  // 남는 칸은 ‘빈 칸’으로 그려 둔다 — 레이아웃이 몇 채널까지 담는지 한눈에 보이게(v1.1.16).
  const filled = new Set(slots.values());
  plan.tiles.forEach((t, idx) => {
    if (filled.has(idx)) return;
    const ph = document.createElement('div');
    ph.className = 'cell empty';
    ph.dataset.slot = idx;
    ph.setAttribute('aria-hidden', 'true');
    const [c1, r1, c2, r2] = t;
    ph.style.gridColumn = `${c1} / ${c2 + 1}`;
    ph.style.gridRow = `${r1} / ${r2 + 1}`;
    ph.innerHTML = '<span>빈 칸</span>';
    grid.appendChild(ph);
  });
  strip.hidden = !plan.strip || slots.size >= chs.length;   // 격자에 못 넣은 채널이 있을 때만 띠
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
    // v1.2.3 — innerHTML을 다시 쓰면 캔버스가 새 DOM으로 교체된다. 옛 캔버스·컨텍스트 캐시를 버린다.
    delete DGV.cv[ch.ch];
    delete DGV.ctx[ch.ch];
    const nodeCv = el.querySelector('canvas');
    (canvases[ch.ch] = canvases[ch.ch] || []).push(nodeCv);
    dgWatchCanvas(nodeCv);
    if (!el._wired) { el._wired = true; wireNode(el, ch.ch); }
  }
  for (const key of Object.keys(nodes)) {
    if (!keep.has(Number(key))) {
      nodes[key].remove();
      delete nodes[key];
      delete DGV.cv[key];
      delete DGV.ctx[key];
    }
  }
  const aux = $('#lane-aux');
  if (aux) aux.hidden = chs.length <= BASE_COUNT;   // 보조 소스가 있을 때만 입력 띠 배경
  layoutNodes();
}

function ensureBoards(chs) {
  const sig = layoutKey() + '|' + pgmChannel() + ':' + pvwChannel() + '|'
    + chs.map(c => `${c.ch}:${c.title}`).join('|');
  if (sig === chanSig) return;
  if (Z.ch) closeModal();          // 채널 구성이 바뀌면 확대 화면은 닫는다
  chanSig = sig;
  for (const k of Object.keys(canvases)) delete canvases[k];
  for (const k of Object.keys(DGV.cv)) delete DGV.cv[k];
  for (const k of Object.keys(DGV.ctx)) delete DGV.ctx[k];
  dgVisReset();
  buildCells(chs);
  buildNodes(chs);
  drawLinks._sig = '';
  if (S.view === 'diagram') dgVideoKick();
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
  // v1.2.2 — 채널마다 이력 전체를 다시 해석하지 않는다(장애가 많을 때 O(채널×이력)).
  //   스냅샷이 바뀔 때 한 번만 '진행 중 장애' 표를 만들어 쓴다.
  const map = openCauseMap();
  const cause = map.get(ch) || '';
  return cause && cause !== '판정 정보 없음' ? cause : '';
}
let _causeCache = { src: null, map: new Map() };
function openCauseMap() {
  const list = incidentList();
  if (_causeCache.src === list) return _causeCache.map;
  const map = new Map();
  for (const raw of list) {
    const i = incidentView(raw);
    if (i.status === '진행' && !map.has(i.ch)) map.set(i.ch, i.verdict.cause);
  }
  _causeCache = { src: list, map };
  return map;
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
    // v1.1.17 — 로컬 파일·HLS는 브라우저 <video>가 GPU로 직접 재생(립싱크 일치).
    // 재생이 안 되는 입력은 이 함수가 조용히 물러나고 canvas(MJPEG)가 그대로 보인다.
    safeRun('영상 직접 재생', () => { void hvSync(ch.ch); });
  }
  safeRun('재생 상태 알림', hvHeartbeat);
  safeRun('장애 배너 표시', () => renderBanner(d.latest_incident));
  safeRun('알람 카드 표시', renderAlarmDock);
  renderDemoBar(d.channels);
  // 이력 한 건이 깨져도 1초 주기 갱신과 메뉴 닫기가 함께 멈추지 않게 격리한다.
  if (S.drawer === 'history') safeRun('이력 화면 표시', renderHistory);
  renderZoom();
  drawLinks();
  // 로고감지 켜기/끄기 버튼(상단 메뉴) — 지금 켜졌는지 표시만 한다
  // 알람 켜기/끄기 버튼(상단 바) — 지금 켜졌는지 크게 표시한다
  S.alarmOn = d.alarm_on !== false;
  const atb = $('#btn-alarm-toggle');
  if (atb) {
    atb.textContent = S.alarmOn ? '알람 켜짐' : '알람 꺼짐';
    atb.classList.toggle('on', S.alarmOn);
    atb.classList.toggle('off', !S.alarmOn);
    atb.setAttribute('aria-pressed', S.alarmOn ? 'true' : 'false');
  }
  const pm = $('#btn-program-mode');
  if (pm) {
    const on = !!d.logo_program_mode;
    pm.textContent = on ? '로고감지: 켜짐' : '로고감지: 꺼짐';
    pm.classList.toggle('on', on);
    pm.setAttribute('aria-pressed', on ? 'true' : 'false');
  }
}

/* ---------------- 데모 바 — 신호 강제 끊김 (v1.1.0) ----------------
   케이블을 뽑은 것과 같게 만든다: 무신호 1초 → 1등급 장애 → 계통도 강조 +
   판정 → 텔레그램 알람([시험])까지 실제 파이프라인을 그대로 탄다. */
function renderDemoBar(chs) {
  const box = $('#demo-chips');
  if (!box) return;
  const sig = chs.map(c => `${c.ch}:${c.demo_cut ? 1 : 0}`).join(',');
  if (box.dataset.sig === sig) return;
  box.dataset.sig = sig;
  box.innerHTML = chs.map(c =>
    `<button class="ds-chip${c.demo_cut ? ' on' : ''}" data-demo="${c.ch}" aria-pressed="${c.demo_cut ? 'true' : 'false'}"` +
    ` title="${escapeAttr(c.badge)} ${escapeAttr(c.title)} — ${c.demo_cut ? '신호 복구' : '신호 끊기(시험)'}">` +
    `${escapeAttr(c.badge)}${c.demo_cut ? ' ·끊김' : ''}</button>`).join('');
  $$('#demo-chips [data-demo]').forEach(b => b.onclick = () => toggleDemo(+b.dataset.demo));
}

function showDemoMsg(text, ok) {
  S.demoMsg = { text, ok: !!ok };
  const m = $('#demo-msg');
  if (!m) return;
  m.className = 'ds-msg' + (ok ? '' : ' err');
  m.textContent = text;
}

async function toggleDemo(ch) {
  const cur = (S.data?.channels || []).find(c => c.ch === ch);
  await setDemoCut([ch], !(cur && cur.demo_cut));
}

async function setDemoCut(channels, on) {
  if (S.readOnly) { showDemoMsg('원격 화면은 읽기 전용입니다 — 조정실 PC에서 시험하세요.', false); return; }
  showDemoMsg(on ? '신호를 끊는 중…' : '신호를 복구하는 중…', true);
  try {
    const r = await fetch('/api/demo-cut', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ channels, on }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || ('HTTP ' + r.status));
    const s = j.summary || {};
    showDemoMsg(`${on ? '신호 끊김' : '신호 복구'} · ${s.ok || 0}채널`
      + (s.fail ? ` · 실패 ${s.fail}` : '')
      + (on ? ' — 1초 뒤 장애·계통도·알람으로 이어집니다' : ''), j.ok);
    await fetchState();
    if (on) setTimeout(() => { if (S.demoMsg.text === $('#demo-msg')?.textContent) showDemoMsg('', true); }, 7000);
  } catch (e) {
    showDemoMsg('시험 요청 실패 — ' + (e && e.message ? e.message : e), false);
  }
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
  const tp = !!ch.test_pattern && !p;      // 그레이+톤 = 정상 테스트 패턴
  $('.st-text', el).textContent = (p ? p.label
    : (tp ? '테스트 패턴' : (ch.status === 'warn' ? '주의' : '정상')))
    + (ch.alarm_mute ? ' · 알림✕' : '');

  const wm = $('.wm', el);
  if (p) {
    wm.hidden = false;
    wm.textContent = (ch.forced && ch.forced.length ? '[시험] ' : '') + p.label;
    wm.className = 'wm' + (p.grade === 2 ? ' amber' : '');
  } else if (tp) {
    wm.hidden = false;
    wm.textContent = '테스트 패턴 (그레이+톤)';
    wm.className = 'wm ok';
  } else if (!ch.signal) {
    wm.hidden = false; wm.textContent = '신호 대기'; wm.className = 'wm amber';
  } else wm.hidden = true;

  $('.i-node', el).textContent = ch.node;
  $('.i-sub', el).textContent = ch.sub;
  // v1.2.2 — 감시 항목 칩은 바뀌었을 때만 다시 그린다(1초마다 innerHTML 재생성 → 레이아웃 손실).
  const chipsEl = $('.i-chips', el);
  if (chipsEl) {
    const chipsTx = (ch.watch || []).map(w => `<span>${w}</span>`).join('');
    if (chipsEl._tx !== chipsTx) { chipsEl._tx = chipsTx; chipsEl.innerHTML = chipsTx; }
  }

  const a = (ch.metrics || {}).audio || {};
  const fill = $$('.vu-fill', el);
  fill[0].style.width = ch.audio_available ? pct(a.l_db) + '%' : '0%';
  fill[1].style.width = ch.audio_available ? pct(a.r_db) + '%' : '0%';
  const isLoud = (ch.title || '').includes('라우드니스');
  $('.db', el).textContent = ch.audio_available
    ? (isLoud && a.lufs != null ? a.lufs + ' LUFS' : (a.l_db ?? -120) + ' dB')
    : 'AUDIO –';

  const iss = $('.i-issue', el);
  // v1.1.16 — 소스 연결 실패 이유를 타일 안에 그대로 보여 준다.
  // (예전에는 화면 어디에도 안 남아 '무신호'만 보였다 — 맥 https 주소가 그랬다)
  const errTx = String(ch.error || '').replace(/\s+/g, ' ').trim();
  if (errTx) el.title = `${ch.badge} ${ch.title}\n${ch.node}\n소스: ${ch.source || '-'}\n오류: ${errTx}`;
  if (p) {
    iss.className = 'i-issue bad' + (p.grade === 2 ? ' amber' : '');
    iss.textContent = `${ch.forced && ch.forced.length ? '[시험] ' : ''}${p.label} ${Number(p.sec).toFixed(1)}초 — ${errTx || causeFor(ch.ch) || ch.node}`;
  } else {
    iss.className = 'i-issue' + (errTx ? ' amber' : '');
    iss.textContent = (tp ? '정상 · 테스트 패턴(그레이+톤)' : '정상')
      + ` · ${ch.fps}p · ${ch.source || '소스 없음'}`
      + (errTx ? ` · ${errTx}` : '');
  }

  const segs = timelines[ch.ch];
  if (segs) {
    for (let i = 0; i < segs.length - 1; i++) segs[i].style.background = segs[i + 1].style.background || TL_COLOR.ok;
    segs[segs.length - 1].style.background = TL_COLOR[ch.status] || TL_COLOR.ok;
  }

  const dbtn = $('.cell-demo', el);
  if (dbtn) {
    dbtn.classList.toggle('on', !!ch.demo_cut);
    dbtn.textContent = ch.demo_cut ? '복구' : '끊기';
    dbtn.setAttribute('aria-label', ch.badge + (ch.demo_cut ? ' 신호 복구' : ' 신호 끊기(테스트)'));
    dbtn.title = ch.demo_cut
      ? `${ch.badge} 신호 복구 — 끊어 둔 신호를 되돌립니다`
      : `${ch.badge} 신호 끊기(테스트) — 계통도 장애·알람까지 시험`;
  }
  // v1.1.17 — 알림 켜기/끄기 상태(🔔 켜짐 · 🔕 꺼짐)
  const alb = $('.cell-alarm', el);
  if (alb) {
    const muted = !!ch.alarm_mute;
    alb.textContent = muted ? '🔕' : '🔔';
    alb.classList.toggle('off', muted);
    alb.setAttribute('aria-pressed', muted ? 'true' : 'false');
    alb.title = muted
      ? `${ch.badge} 알림 꺼짐 — 눌러서 이 채널 알림을 켭니다(감시·판정은 그대로)`
      : `${ch.badge} 알림 켜짐 — 눌러서 이 채널만 알림을 끕니다`;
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
    : (ch.test_pattern ? '테스트 패턴' : (ch.status === 'warn' ? '주의' : '정상'));
  st.textContent = `${head} · ${(ch.timecode || '').slice(0, 8)}`
    + (ch.source ? ` · ${ch.source}` : ' · 소스 없음');
  st.className = 'node-state ' + ch.status;
  nd.title = `${ch.badge} ${ch.title}\n${ch.node}\n${ch.sub}\n소스: ${ch.source || '-'}`;
}

function renderZoom() {
  if (!Z.ch) return;
  const ch = (S.data?.channels || []).find(c => c.ch === Z.ch);
  if (!ch) return;
  setText('#modal-title', `${ch.badge || ''} ${ch.title || ''} — 확대 · 실시간`);
  const a = (ch.metrics || {}).audio || {};
  const zml = $('#zml'), zmr = $('#zmr');
  if (zml) zml.style.height = (ch.audio_available ? pct(a.l_db) : 0) + '%';
  if (zmr) zmr.style.height = (ch.audio_available ? pct(a.r_db) : 0) + '%';
  audioUI();
  if (!Z.on && !Z.err) {
    const hv = typeof HV !== 'undefined' && HV.plan[Z.ch]
      && HV.plan[Z.ch].mode === 'video';
    setAudioState((hv || ch.audio_available) ? '소리 꺼짐 — [소리 켜기]'
                                             : '이 채널은 소리가 없습니다');
  }
  const p = primaryIssue(ch);
  const aud = ch.audio_available
    ? (a.lufs != null ? `${a.lufs} LUFS` : `${a.l_db ?? '-'} dB`)
    : '소리 없음';
  const meta = $('#modal-meta');
  if (meta) {
    meta.innerHTML =
      `${escapeAttr(ch.node || '')} · ${escapeAttr(ch.sub || '')}<br>` +
      `${p ? `<b style="color:#ff9a9b">${escapeAttr(p.label)} ${Number(p.sec || 0).toFixed(1)}초</b> · ${escapeAttr(causeFor(ch.ch) || '')}`
          : '정상'}` +
      `<br>소스 ${escapeAttr(ch.source || '소스 없음')} · TC ${escapeAttr(ch.timecode || '--:--:--:--')} · 오디오 ${escapeAttr(aud)}` +
      `<br><span style="color:#6f8192">클릭한 채널을 크게 보며, [소리 켜기]로 이 채널의 소리를 PC 스피커로 바로 듣습니다.</span>` +
      (qlSaver()
        ? `<br><span style="color:#ffcf6b">절약 모드 — 이 확대 화면만 원본 영상으로 봅니다. 닫으면 타일은 다시 가벼운 프리뷰로 돌아갑니다.</span>`
        : '');
  }
}
function renderBanner(rawInc) {
  const b = $('#banner'), btn = $('#btn-clip');
  if (!b || !btn) return;
  const inc = rawInc ? incidentView(rawInc) : null;
  if (!inc || inc.invalid) {
    b.className = 'banner ok';
    setText('#b-grade', '정상');
    const n = incidentNumber(S.data?.today_count, 0);
    setText('#b-text', n ? `모든 채널 정상 — 오늘 장애 ${n}건 (이력 참조)` : '모든 채널 정상 — 최근 이상 없음');
    btn.hidden = true;
    return;
  }
  b.className = 'banner ' + (inc.grade === 1 ? 'fault' : inc.grade === 2 ? 'warn' : 'ok');
  setText('#b-grade', inc.grade_text);
  const v = inc.verdict;
  const mark = inc.test ? '[시험] ' : '';
  const text = $('#b-text');
  if (text) {
    text.innerHTML =
      `<b>${escapeAttr(mark + inc.badge + ' ' + inc.title)}</b> · ${escapeAttr(inc.label_display)} ${inc.duration_sec}초 · ${escapeAttr(v.chain)} ` +
      `→ <span class="cause">${escapeAttr(v.cause)}</span> / ${escapeAttr(v.note)} ` +
      `<span class="act">· 조치: ${escapeAttr(v.action)}</span>`;
  }
  if (inc.media.clip) { btn.hidden = false; btn.onclick = () => openClip(inc); }
  else btn.hidden = true;
}

/* ---------------- 알람 카드 독 (v1.1.5) ----------------
   진행 중 장애를 카드로 쌓는다. [확인]을 누르면 카드가 사라지고(확인 기록은 이 기기에 저장),
   복구되면 자동으로 사라진다. 1등급이 새로 생기면 독이 자동으로 열린다. */
const _seenAlarmIds = new Set();
function loadAlarmAck() {
  try {
    const arr = JSON.parse(localStorage.getItem('sdi.ack') || '[]');
    S.alarmAck = new Set(Array.isArray(arr) ? arr.slice(-200) : []);
  } catch (e) { S.alarmAck = new Set(); }
}
function saveAlarmAck() {
  try { localStorage.setItem('sdi.ack', JSON.stringify([...S.alarmAck].slice(-200))); } catch (e) { }
}
function activeIncidents() {
  return incidentList()
    .map(incidentView)
    .filter(i => !i.invalid && i.status === '진행' && !S.alarmAck.has(i.id));
}
function renderAlarmDock() {
  const dock = $('#alarm-dock');
  if (!dock) return;
  const act = activeIncidents();
  const cnt = $('#alarm-count');
  if (cnt) {
    cnt.hidden = act.length === 0;
    cnt.textContent = act.length;
    cnt.classList.toggle('zero', act.length === 0);
  }
  // 1등급이 새로 생기면 독을 자동으로 연다
  for (const inc of act) {
    if (inc.grade === 1 && !_seenAlarmIds.has(inc.id) && S.alarmOn !== false) S.alarmOpen = true;
    _seenAlarmIds.add(inc.id);
  }
  const show = S.alarmOpen && S.view === 'multiview';
  dock.hidden = !show;
  if (!show) return;
  setText('#alarm-n', `${act.length}건 진행 중`);
  const list = $('#alarm-list');
  if (!list) return;
  setHidden('#alarm-empty', act.length > 0);
  // 진행 건이 비정상적으로 많아도 카드 DOM은 최근 30개까지만 만든다.
  list.innerHTML = act.slice(0, 30).map(inc => {
    const v = inc.verdict;
    return `<div class="alarm-card g${inc.grade === 1 ? 1 : 2}" data-id="${escapeAttr(inc.id)}">
      <div class="ac-top"><span class="ac-badge">${escapeAttr(inc.badge)}</span>
        <span class="ac-title">${escapeAttr(inc.title)}</span>
        <span class="ac-grade">${escapeAttr(inc.grade_text)}</span></div>
      <div class="ac-label">${escapeAttr(inc.label_display)} · ${escapeAttr(v.cause)}</div>
      <div class="ac-meta">${escapeAttr(inc.started_time)} 시작 · ${inc.duration_sec}초 경과</div>
      <div class="ac-btns">
        <button class="btn small primary" data-ack="${escapeAttr(inc.id)}">확인</button>
        ${inc.media.clip && inc.id ? `<button class="btn small" data-clip="${escapeAttr(inc.id)}">20초 클립</button>` : ''}
      </div>
    </div>`;
  }).join('');
  $$('#alarm-list [data-ack]').forEach(b => b.onclick = () => {
    S.alarmAck.add(b.dataset.ack); saveAlarmAck(); safeRun('알람 카드 표시', renderAlarmDock);
  });
  $$('#alarm-list [data-clip]').forEach(b => b.onclick = () => {
    const inc = incidentList().map(incidentView).find(i => i.id === b.dataset.clip);
    if (inc) safeRun('클립 열기', () => openClip(inc));
  });
}

/* ---------------- 계통도 배치·연결·편집 (v1.0.6) ----------------
   노드 위치(x·y)와 크기(w·h)는 캔버스 대비 비율(0~1)로 /api/diagram에 저장한다 —
   창 크기·해상도가 달라도 같은 배치가 나오고, 새로고침·재실행·사내망 접속에서도 유지된다.
   편집 모드: 네모칸 끌어 옮기기 · 오른쪽 아래 손잡이로 크기 조절 · 채널 두 개를 차례로
   눌러 화살표 잇기 · 화살표를 눌러 주/예비 전환·삭제. */
const DG = {
  editing: false, connect: false, nodes: {}, edges: [], defaults: null, custom: false, ready: false,
  selNode: 0, selEdge: -1, saveTimer: 0, raf: 0, snap: true,
  hist: [], histIdx: -1, clipboard: null, templates: [],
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
    DG.templates = j.templates || DG.templates;
    DG.ready = true;
    if (!DG._histInit) {   // 처음 받은 배치로 실행 취소 기록을 시작한다
      DG._histInit = true;
      DG.hist = [JSON.stringify({ nodes: DG.nodes, edges: DG.edges })];
      DG.histIdx = 0;
    }
    renderDiagramPalette();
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

/* ---------------- 실행 취소·다시 실행 (v1.1.5) ----------------
   바꾼 뒤의 배치를 기록에 쌓는다. Ctrl+Z로 한 단계씩 되돌리고
   Ctrl+Shift+Z(Ctrl+Y)로 다시 앞으로 간다. 최대 50단계. */
function dgPushHistory() {
  const s = JSON.stringify({ nodes: DG.nodes, edges: DG.edges });
  if (DG.hist[DG.histIdx] === s) return;
  DG.hist = DG.hist.slice(0, DG.histIdx + 1);
  DG.hist.push(s);
  if (DG.hist.length > 50) DG.hist.shift();
  DG.histIdx = DG.hist.length - 1;
  updateDiagramBar();
}
function dgApplyHistory() {
  try {
    const s = JSON.parse(DG.hist[DG.histIdx]);
    DG.nodes = s.nodes; DG.edges = s.edges;
  } catch (e) { return; }
  DG.custom = true;
  layoutNodes(); refreshSel(); drawLinks(true);
  saveDiagramSoon();
  updateDiagramBar();
}
function undoDiagram() {
  if (DG.histIdx > 0) { DG.histIdx--; dgApplyHistory(); setDgMsg('되돌렸습니다'); }
}
function redoDiagram() {
  if (DG.histIdx < DG.hist.length - 1) { DG.histIdx++; dgApplyHistory(); setDgMsg('다시 실행했습니다'); }
}

/* ---------------- 템플릿·자동 연결·크기 복사 (v1.1.5) ---------------- */
async function applyDiagramTemplate() {
  const sel = $('#dg-template');
  const name = sel && sel.value;
  if (!name) { setDgMsg('템플릿을 먼저 고르세요', true); return; }
  if (!confirm('계통도를 고른 템플릿으로 통째로 바꿀까요? 지금 배치는 실행 취소로 되돌릴 수 있습니다.')) return;
  try {
    const r = await fetch('/api/diagram/template', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { setDgMsg(j.detail || '템플릿을 적용하지 못했습니다', true); return; }
    DG.nodes = j.diagram.nodes || {}; DG.edges = j.diagram.edges || [];
    DG.custom = true; DG.selNode = 0; DG.selEdge = -1;
    dgPushHistory();
    layoutNodes(); refreshSel(); drawLinks(true);
    setDgMsg('템플릿을 적용했습니다');
  } catch (e) {
    setDgMsg('템플릿 적용 실패 — 서버 연결을 확인하세요', true);
  }
}
async function autoConnectDiagram() {
  try {
    const r = await fetch('/api/diagram/auto-connect', { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { setDgMsg(j.detail || '자동 연결하지 못했습니다', true); return; }
    DG.nodes = j.diagram.nodes || DG.nodes; DG.edges = j.diagram.edges || [];
    DG.custom = true;
    dgPushHistory();
    layoutNodes(); refreshSel(); drawLinks(true);
    setDgMsg('채널 순서대로 화살표를 자동으로 이었습니다');
  } catch (e) {
    setDgMsg('자동 연결 실패 — 서버 연결을 확인하세요', true);
  }
}
function copyNodeSize() {
  const n = DG.nodes[DG.selNode];
  if (!n) return;
  DG.clipboard = { w: n.w, h: n.h };
  setDgMsg(`${dgBadge(DG.selNode)} 크기 복사됨 — 다른 네모칸을 골라 [붙여넣기]`);
  updateDiagramBar();
}
function pasteNodeSize() {
  const n = DG.nodes[DG.selNode];
  if (!n || !DG.clipboard) return;
  n.w = DG.clipboard.w; n.h = DG.clipboard.h;
  dgPushHistory();
  applyNodeRect(nodes[DG.selNode], n);
  drawLinks(true); saveDiagramSoon();
  setDgMsg(`${dgBadge(DG.selNode)}에 복사한 크기를 붙여넣었습니다`);
}

/* ---------------- 채널 팔레트 (v1.1.5) ----------------
   편집 모드에서 채널 칩을 끌어다 계통도 위에 놓으면 그 자리로 옮긴다.
   칩을 클릭하면 해당 네모칸이 선택된다. */
function renderDiagramPalette() {
  const pal = $('#dg-palette');
  if (!pal) return;
  pal.hidden = !DG.editing;
  const chips = $('#dg-pal-chips');
  if (chips) {
    const chs = (S.data?.channels || []).map(c => c.ch);
    chips.innerHTML = chs.map(ch =>
      `<button class="dg-pal-chip" draggable="true" data-pal="${ch}" title="끌어다 놓으면 그 자리로 이동 · 클릭하면 선택">CH${ch}</button>`).join('');
    $$('#dg-pal-chips [data-pal]').forEach(b => {
      b.addEventListener('click', () => { DG.selNode = +b.dataset.pal; DG.selEdge = -1; refreshSel(); drawLinks(true); });
      b.addEventListener('dragstart', e => { e.dataTransfer.setData('text/plain', b.dataset.pal); b.classList.add('dragging'); });
      b.addEventListener('dragend', () => b.classList.remove('dragging'));
    });
  }
  const sel = $('#dg-template');
  if (sel && DG.templates.length) {
    sel.innerHTML = '<option value="">템플릿 선택…</option>' + DG.templates.map(t =>
      `<option value="${escapeAttr(t.key)}">${escapeAttr(t.label)} — ${escapeAttr(t.desc)}</option>`).join('');
  }
}
function wirePaletteDrop() {
  const host = dgHost();
  if (!host || host._palWired) return;
  host._palWired = true;
  host.addEventListener('dragover', e => { if (DG.editing) e.preventDefault(); });
  host.addEventListener('drop', e => {
    if (!DG.editing) return;
    const ch = +((e.dataTransfer && e.dataTransfer.getData('text/plain')) || 0);
    const n = DG.nodes[ch];
    if (!ch || !n) return;
    e.preventDefault();
    const hr = host.getBoundingClientRect();
    const px = (e.clientX - hr.left) / Math.max(1, hr.width);
    const py = (e.clientY - hr.top) / Math.max(1, hr.height);
    const grid = DG.snap ? 0.05 : (DG.limits.grid || 0.005);
    const snap = v => Math.round(v / grid) * grid;
    n.x = Math.min(Math.max(0, snap(px - n.w / 2)), Math.max(0, 1 - n.w));
    n.y = Math.min(Math.max(0, snap(py - n.h / 2)), Math.max(0, 1 - n.h));
    dgPushHistory();
    applyNodeRect(nodes[ch], n);
    drawLinks(true); saveDiagramSoon();
    setDgMsg(`${dgBadge(ch)}를 여기로 옮겼습니다`);
  });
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
    dgPushHistory();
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
  renderDiagramPalette();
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
  const un = $('#dgb-undo'), re = $('#dgb-redo');
  if (un) un.disabled = DG.histIdx <= 0;
  if (re) re.disabled = DG.histIdx >= DG.hist.length - 1;
  const cp = $('#dgb-copy'), pa = $('#dgb-paste');
  if (cp) cp.disabled = !DG.selNode;
  if (pa) pa.disabled = !DG.selNode || !DG.clipboard;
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
  dgPushHistory();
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
  dgPushHistory();
  refreshSel();
  drawLinks(true);
  saveDiagramSoon();
  setDgMsg(`화살표 ${dgBadge(e.a)} → ${dgBadge(e.b)} — ${dgKindTx(e.kind)}으로 바꿨습니다`);
}

function deleteEdge() {
  if (DG.selEdge < 0 || DG.selEdge >= DG.edges.length) return;
  const [e] = DG.edges.splice(DG.selEdge, 1);
  DG.selEdge = -1;
  dgPushHistory();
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
  const grid = DG.snap ? 0.05 : (DG.limits.grid || 0.005);   // 격자 맞춤이 켜져 있으면 5% 단위로 붙인다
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
    dgPushHistory();
    drawLinks(true);
    setDgMsg('저장 중…');
    saveDiagramSoon();
  }
}

/* ---------------- 영상 ---------------- */
/* 계통도 노드 캔버스에 <video> 프레임을 그대로 복사한다 (v1.1.18 · v1.2.0은 30fps).

   왜: v1.1.17에서 <video> 직접 재생을 넣으며 `HV.on[ch]`이면 canvas 그리기를
   건너뛰게 햄는데, 멀티뷰어 타일에는 <video>가 있지만 **계통도 노드 안에는
   <canvas>밖에 없다**. 그래서 계통도 화면에서 영상 채널은 직전 JPEG에서 멈춘
   스틸 사진처럼 보였다.

   브라우저가 GPU에 올려 둔 영상 프레임을 캔버스로 복사하는 것이라 CPU 부하는
   작다. v1.2.0 — 화면 주사율(60fps)마다 8채널을 복사하면 GPU·메모리 대역폭을
   두 배로 쓰게 되어, 방송 프레임에 맞춰 **33ms(30fps) 간격으로만** 복사한다. */
const DGV = { raf: 0, drew: 0, cv: {}, ctx: {}, last: 0, gap: 33, cost: 0, ema: 0,
              split: 1, cursor: 0, calm: 0, hold: 0 };
const DGV_MIN_MS = 33;                                   // v1.2.0 — 30fps 상한(가장 빠른 경우)
// v1.2.2 — 화면이 버벅이던 진짜 원인: 복사 한 바퀴(8채널)에 640×360 원본은 30ms,
//   1080p 원본은 60~100ms가 걸리는데 33ms 고정 간격으로 돌려 메인 스레드가 쉬지
//   못했다(점유율 90~300%). 그동안 누른 버튼·탭 전환은 줄을 서서 0.5~1초씩 늦었다.
//   이제 ① 한 바퀴에 걸린 시간의 2배를 다음 간격으로 잡아 점유율을 50% 아래로 두고,
//   ② 한 바퀴가 45ms를 넘으면 채널을 절반씩 나눠 돌며(라운드로빈) 한 번에 50ms를
//   넘기지 않게 한다. 빠른 PC에서는 예전처럼 33ms(30fps)로 돌아간다.
// v1.2.3 — 순간 비용 튐으로 분할/통합이 진동하지 않게 이동평균(EMA)·히스테리시스·쿨다운을 둔다.
const DGV_BUDGET_MS = 45;                                // 한 번에 메인 스레드를 잡는 상한
const DGV_SPLIT_OFF_MS = 30;                             // 분할 해제 기준(한 바퀴 추정 비용) — 진입(45)과 분리
const DGV_COOLDOWN_PASSES = 8;                           // 분할/통합 뒤 최소 유지 횟수
const DGV_EMA_ALPHA = 0.25;                              // 비용 이동평균 가중치
const DGV_MAX_MS = 1000;                                 // 아무리 무거워도 이보다 자주는 돌린다
/* v1.2.3 — 화면 밖 캔버스는 그리지 않는다(스크롤로 뷰포트 밖·숨은 화면).
   IntersectionObserver가 있으면 관찰 결과를 캐시하고, 없으면 사각형으로 가볍게 확인한다. */
let dgVisObserver = null;
let dgVisMap = new WeakMap();
function dgWatchCanvas(cv) {
  if (!cv || typeof IntersectionObserver === 'undefined') return;
  if (dgVisMap.has(cv)) return;
  if (!dgVisObserver) {
    dgVisObserver = new IntersectionObserver(entries => {
      for (const e of entries) dgVisMap.set(e.target, !!e.isIntersecting);
    });
  }
  dgVisMap.set(cv, true);                                // 첫 관찰 결과 전에는 그린다(깜빡임 방지)
  try { dgVisObserver.observe(cv); } catch (e) { }
}
function dgVisReset() {
  if (dgVisObserver) { try { dgVisObserver.disconnect(); } catch (e) { } }
  dgVisObserver = null;
  dgVisMap = new WeakMap();
}
function dgCanvasVisible(cv) {
  if (!cv) return false;
  if (typeof IntersectionObserver !== 'undefined') {
    if (!dgVisMap.has(cv)) dgWatchCanvas(cv);
    return dgVisMap.has(cv) ? dgVisMap.get(cv) : true;
  }
  if (typeof cv.getBoundingClientRect !== 'function') return true;
  const r = cv.getBoundingClientRect();
  if (!r || (!r.width && !r.height)) return true;       // 측정 불가·숨김은 기존 offsetParent 검사에 맡긴다
  const vw = window.innerWidth || document.documentElement.clientWidth || 0;
  const vh = window.innerHeight || document.documentElement.clientHeight || 0;
  if (!vw || !vh) return true;
  return r.bottom > 0 && r.right > 0 && r.top < vh && r.left < vw;
}
function dgHasVisibleCanvas(ch) {
  for (const cv of canvases[ch] || []) {
    if (cv && cv.offsetParent !== null && dgCanvasVisible(cv)) return true;
  }
  return false;
}
function dgNodeCanvas(ch) {
  const el = nodes[ch];
  const cv = el ? el.querySelector('canvas.node-canvas') : null;
  if (cv && DGV.cv[ch] !== cv) {
    DGV.cv[ch] = cv;
    delete DGV.ctx[ch];                                  // v1.2.3 — 캔버스가 바뀌면 옛 컨텍스트 캐시도 버린다
  }
  return cv || null;
}
function dgCtx(ch, cv) {
  const entry = DGV.ctx[ch];
  if (entry && entry.canvas === cv && entry.ctx) return entry.ctx;
  const ctx = cv.getContext('2d');
  DGV.ctx[ch] = { canvas: cv, ctx };                     // v1.2.3 — 캔버스와 컨텍스트를 한 쌍으로 캐시
  return ctx;
}
/* 노드 캔버스의 실제 크기에 맞춰 그리기 판(백킹 스토어)을 맞춘다.
   기본 배치의 네모칸은 폭 250px 안팎인데 640×360에 복사하면 4배 픽셀을 버린다.
   화면에 보이는 크기만큼만 복사하면 drawImage 비용이 그만큼 줄어든다. */
function dgFitCanvas(cv) {
  const dpr = Math.min(2, window.devicePixelRatio || 1);
  const w = Math.max(160, Math.min(640, Math.round((cv.clientWidth || 320) * dpr)));
  const h = Math.max(90, Math.round(w * 9 / 16));
  if (cv.width !== w || cv.height !== h) {
    cv.width = w;
    cv.height = h;
  }
  return cv;
}
function dgVideoDraw(now) {
  DGV.raf = 0;
  // 계통도를 보고 있지 않거나 창이 가려져 있으면 그리지 않는다(낭비·발열 방지)
  if (S.view !== 'diagram' || document.hidden) { DGV.drew = 0; DGV.last = 0; return; }
  const t = (typeof now === 'number') ? now : performance.now();
  if (DGV.last && (t - DGV.last) < DGV.gap) {                      // 다음 화면 주사에 미룬다
    DGV.raf = requestAnimationFrame(dgVideoDraw);
    return;
  }
  DGV.last = t;
  // 그릴 수 있는 채널만 모은다(화면 밖·크기 0·뷰포트 밖 네모칸은 건너뛴다)
  const chans = [];
  for (const key of Object.keys(nodes)) {
    const ch = Number(key);
    if (!hvDrawing(ch)) continue;
    const cv = dgNodeCanvas(ch);
    if (!cv || !cv.clientWidth) continue;
    if (!dgCanvasVisible(cv)) continue;                // v1.2.3 — 스크롤로 화면 밖이면 그리지 않는다
    chans.push(ch);
  }
  const n = chans.length;
  // 무거운 PC에서는 한 번에 절반(1/2·1/4)씩만 복사해 한 번에 잡는 시간을 줄인다.
  const perPass = n ? Math.max(1, Math.ceil(n / Math.max(1, DGV.split))) : 0;
  let drew = 0;
  for (let k = 0; k < perPass; k++) {
    const ch = chans[(DGV.cursor + k) % n];
    try {
      const v = HV.el[ch];
      const cv = dgNodeCanvas(ch);
      if (!v || !cv || !dgCanvasVisible(cv)) continue;
      dgFitCanvas(cv);
      const ctx = dgCtx(ch, cv);
      ctx.drawImage(v, 0, 0, cv.width, cv.height);
      drew++;
    } catch (e) { /* 한 프레임을 놓쳐도 다음 프레임에 다시 그린다 */ }
  }
  if (n) DGV.cursor = (DGV.cursor + perPass) % n;
  DGV.drew = drew;
  DGV.cost = Math.max(0.1, Math.round((performance.now() - t) * 10) / 10);
  // v1.2.3 — 순간 비용 튐에 흔들리지 않게 이동평균(EMA)으로 판단하고,
  //   분할 진입(45ms)과 해제(30ms) 기준을 나눈 히스테리시스 + 최소 유지 쿨다운을 둔다.
  DGV.ema = DGV.ema > 0 ? DGV.ema * (1 - DGV_EMA_ALPHA) + DGV.cost * DGV_EMA_ALPHA : DGV.cost;
  if (DGV.hold > 0) DGV.hold--;
  const fullCost = DGV.ema * DGV.split;                // 분할 전 한 바퀴 추정 비용
  if (DGV.hold === 0) {
    if (fullCost > DGV_BUDGET_MS && DGV.split < 4) {
      DGV.split *= 2;
      DGV.hold = DGV_COOLDOWN_PASSES;
      DGV.calm = 0;
      DGV.ema = 0;                                     // 분할 뒤 1바퀴 비용 척도가 달라져 다시 잰다
    } else if (DGV.split > 1 && fullCost < DGV_SPLIT_OFF_MS) {
      if (++DGV.calm >= 6) {
        DGV.split = Math.max(1, DGV.split / 2);
        DGV.hold = DGV_COOLDOWN_PASSES;
        DGV.calm = 0;
        DGV.ema = 0;
      }
    } else {
      DGV.calm = 0;
    }
  }
  // 다음 간격 — 현재 1바퀴(pass) 비용의 2배로 점유율 50% 이하, 최소 33ms.
  DGV.gap = Math.max(DGV_MIN_MS, Math.min(DGV_MAX_MS, Math.round(DGV.ema * 2)));
  DGV.raf = requestAnimationFrame(dgVideoDraw);
}
function dgVideoKick() {
  if (S.view !== 'diagram' || DGV.raf) return;
  DGV.raf = requestAnimationFrame(dgVideoDraw);
}
function dgVideoStop() {
  if (!DGV.raf) return;
  cancelAnimationFrame(DGV.raf);
  DGV.raf = 0;
  DGV.drew = 0;
  DGV.last = 0;
  DGV.gap = DGV_MIN_MS;          // 다시 열었을 때는 가벼운 상태로 시작한다(v1.2.2)
  DGV.cost = 0;
  DGV.ema = 0;
  DGV.hold = 0;
  // DGV.split은 그대로 둔다 — 이 PC의 속도를 이미 배웠으므로 다시 열 때 첫 프레임부터 나눠 그린다.
  DGV.cursor = 0;
  DGV.calm = 0;
}

function drawFrame(ch, bmp) {
  // <video>가 **실제로 그리고 있는** 채널만 건너뛴다(CPU·GPU 이중 작업 방지).
  if (hvDrawing(ch)) return;
  for (const cv of canvases[ch] || []) {
    // v1.2.2 — 지금 보이지 않는 화면(멀티뷰어 ↔ 계통도)의 캔버스에는 그리지 않는다.
    //   전에는 멀티뷰어에서도 숨은 계통도 노드 캔버스까지 매 프레임 덮어썼다(8채널 × 15fps).
    // v1.2.3 — 스크롤로 뷰포트 밖에 있는 캔버스에도 그리지 않는다.
    if (!cv || cv.offsetParent === null) continue;
    if (!dgCanvasVisible(cv)) continue;
    const ctx = cv.getContext('2d');
    ctx.drawImage(bmp, 0, 0, cv.width, cv.height);
  }
}
/* 채널마다 디코딩은 한 번에 하나, 밀리면 가장 최신 프레임만 그린다.
   화면이 느릴 때 디코딩이 쌓여 지연·메모리가 늘고 순서가 뒤바뀌는 것을 막는다. */
const videoQ = {};   // ch -> { next: Blob|null, busy: bool }
async function paintLatest(ch) {
  const q = videoQ[ch];
  q.busy = true;
  while (q.next) {
    const blob = q.next;
    q.next = null;
    // <video>가 실제로 그리고 있는 채널만 JPEG 디코딩도 건너뛴다(브라우저 CPU 절약).
    if (hvDrawing(ch)) continue;
    // v1.2.3 — 보이는 캔버스가 하나도 없으면(스크롤 밖·숨은 화면) 디코딩도 건너뛴다.
    if (!dgHasVisibleCanvas(ch)) continue;
    try {
      const bmp = await createImageBitmap(blob);
      drawFrame(ch, bmp);
      bmp.close && bmp.close();
    } catch (e) {
      const url = URL.createObjectURL(blob);
      try {
        const img = new Image();
        img.src = url;
        await img.decode();
        drawFrame(ch, img);
      } catch (e2) { /* 깨진 한 장은 버린다 */ }
      URL.revokeObjectURL(url);
    }
  }
  q.busy = false;
}
/* ---------------- 저장 주소 목록(프리셋) (v1.1.17) ----------------
   인터넷 주소를 매번 치지 않도록 이름+주소를 저장해 두고, 탭 한 번으로 넣는다.
   기본값은 지역민영방송 온에어 8개이고, 이름·주소를 고치고 지우고 추가할 수 있다.
   저장은 서버 settings.json에 남으므로 앱을 껄다 켜도 그대로다. */
const PR = { list: [], target: 0, editId: '', loaded: false, open: false };

async function loadPresets(force) {
  if (PR.loaded && !force) return PR.list;
  try {
    const j = await (await fetch('/api/presets', { cache: 'no-store' })).json();
    PR.list = Array.isArray(j.presets) ? j.presets : [];
    PR.loaded = true;
  } catch (e) { PR.list = PR.list || []; }
  return PR.list;
}

function presetChipsHtml() {
  if (!PR.list.length) return '<span class="in-hint">저장된 주소가 없습니다 — 아래에 주소를 넣고 [이 주소 저장]을 누르면 목록에 남습니다.</span>';
  return PR.list.map(p =>
    `<button class="preset-chip" data-preset="${escapeAttr(p.id)}" role="option" title="${escapeAttr(p.url)}">`
    + (p.tag ? `<span class="tg">${escapeAttr(p.tag)}</span>` : '')
    + `${escapeAttr(p.name)}</button>`).join('');
}

async function renderPresetChips() {
  await loadPresets();
  const box = $('#as-presets');
  if (!box) return;
  box.innerHTML = presetChipsHtml();
  $$('#as-presets [data-preset]').forEach(b => b.onclick = () => {
    const p = PR.list.find(x => x.id === b.dataset.preset);
    if (!p) return;
    const kind = $('#as-kind');
    if (kind) { kind.value = 'url'; syncAddSourceKind(); }
    const path = $('#as-path'), title = $('#as-title');
    if (path) path.value = p.url;
    if (title && !title.value.trim()) title.value = p.name;
    const msg = $('#as-msg');
    if (msg) { msg.className = 'msg ok'; msg.textContent = `${p.name} — 주소를 넣었습니다. [추가]를 누르세요`; }
  });
}

async function saveCurrentAsPreset() {
  const url = ($('#as-path')?.value || '').trim();
  const name = ($('#as-title')?.value || '').trim();
  const msg = $('#as-msg');
  if (!url) { if (msg) { msg.className = 'msg err'; msg.textContent = '저장할 주소가 비었습니다'; } return; }
  try {
    const r = await fetch('/api/presets', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, url, tag: '' }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || ('HTTP ' + r.status));
    PR.loaded = false;
    await renderPresetChips();
    if (msg) { msg.className = 'msg ok'; msg.textContent = `저장 목록에 넣었습니다 — ${j.preset?.name || name || url}`; }
  } catch (e) {
    if (msg) { msg.className = 'msg err'; msg.textContent = '저장하지 못했습니다 — ' + (e.message || e); }
  }
}

function presetRowHtml(p) {
  const editing = PR.editId === p.id;
  return `
    <div class="preset-row" data-row="${escapeAttr(p.id)}">
      <span class="tg">${escapeAttr(p.tag || '—')}</span>
      <span><span class="nm">${escapeAttr(p.name)}</span><br><span class="ur">${escapeAttr(p.url)}</span></span>
      <span class="btns">
        <button class="btn small primary" data-use="${escapeAttr(p.id)}" title="이 주소를 ${PR.target ? 'CH' + PR.target + '에' : '새 보조 소스로'} 바로 넣습니다">사용</button>
        <button class="btn small" data-edit="${escapeAttr(p.id)}" title="이름·주소 고치기">✏️ 수정</button>
        <button class="btn small" data-del="${escapeAttr(p.id)}" title="저장 목록에서 지우기">🗑 삭제</button>
      </span>
    </div>`;
}
function renderPresetList() {
  const box = $('#preset-list');
  if (!box) return;
  box.innerHTML = PR.list.length ? PR.list.map(presetRowHtml).join('')
    : '<div class="in-hint">저장된 주소가 없습니다. 아래에서 추가하세요.</div>';
  $$('#preset-list [data-use]').forEach(b => b.onclick = () => usePreset(b.dataset.use));
  $$('#preset-list [data-edit]').forEach(b => b.onclick = () => startPresetEdit(b.dataset.edit));
  $$('#preset-list [data-del]').forEach(b => b.onclick = () => deletePreset(b.dataset.del));
  const sub = $('#preset-sub');
  if (sub) {
    sub.textContent = PR.target
      ? `CH${PR.target}에 넣을 주소를 고르세요 — [사용]을 누르면 바로 적용됩니다`
      : '기본 지역민방 온에어 · 저장한 주소 — [수정]으로 이름·주소를 바로 고칩니다';
  }
}

async function openPresetDlg(targetCh) {
  PR.target = Number(targetCh) || 0;
  PR.editId = '';
  await loadPresets(true);
  const dlg = $('#presetdlg');
  if (!dlg) return;
  dlg.hidden = false;
  PR.open = true;
  const msg = $('#preset-msg');
  if (msg) { msg.className = 'msg'; msg.textContent = ''; }
  const addBtn = $('#preset-add-go'), saveBtn = $('#preset-save-edit'), cancelBtn = $('#preset-cancel-edit');
  if (addBtn) addBtn.hidden = false;
  if (saveBtn) saveBtn.hidden = true;
  if (cancelBtn) cancelBtn.hidden = true;
  renderPresetList();
  setTimeout(() => { try { $('#preset-name').focus(); } catch (e) { } }, 30);
}
function closePresetDlg() { PR.open = false; setHidden('#presetdlg', true); }

function presetMsg(text, ok) {
  const m = $('#preset-msg');
  if (!m) return;
  m.className = 'msg' + (ok ? ' ok' : ' err');
  m.textContent = text;
}

async function usePreset(pid) {
  const p = PR.list.find(x => x.id === pid);
  if (!p) return;
  if (!PR.target) {
    // 채널을 고르지 않고 열었으면 보조 소스 추가 창에 넣는다
    closePresetDlg();
    openAddSource();
    const kind = $('#as-kind');
    if (kind) { kind.value = 'url'; syncAddSourceKind(); }
    if ($('#as-path')) $('#as-path').value = p.url;
    if ($('#as-title') && !$('#as-title').value.trim()) $('#as-title').value = p.name;
    return;
  }
  const ch = PR.target;
  presetMsg(`${p.name} — CH${ch}에 적용 중…`, true);
  try {
    const r = await fetch(`/api/channels/${ch}/input`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ kind: 'url', path: p.url }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || ('HTTP ' + r.status));
    presetMsg(`${p.name} — CH${ch}에 적용했습니다`, true);
    closePresetDlg();
    await refreshState();
    if (S.drawer === 'input') renderInputPanel();
  } catch (e) {
    presetMsg('적용하지 못했습니다 — ' + (e.message || e), false);
  }
}

function startPresetEdit(pid) {
  const p = PR.list.find(x => x.id === pid);
  if (!p) return;
  PR.editId = pid;
  if ($('#preset-name')) $('#preset-name').value = p.name;
  if ($('#preset-url')) $('#preset-url').value = p.url;
  if ($('#preset-tag')) $('#preset-tag').value = p.tag || '';
  const addBtn = $('#preset-add-go'), saveBtn = $('#preset-save-edit'), cancelBtn = $('#preset-cancel-edit');
  if (addBtn) addBtn.hidden = true;
  if (saveBtn) saveBtn.hidden = false;
  if (cancelBtn) cancelBtn.hidden = false;
  presetMsg(`${p.name} — 이름·주소를 고치고 [수정 저장]을 누르세요`, true);
  try { $('#preset-url').focus(); } catch (e) { }
}
function cancelPresetEdit() {
  PR.editId = '';
  if ($('#preset-name')) $('#preset-name').value = '';
  if ($('#preset-url')) $('#preset-url').value = '';
  if ($('#preset-tag')) $('#preset-tag').value = '';
  const addBtn = $('#preset-add-go'), saveBtn = $('#preset-save-edit'), cancelBtn = $('#preset-cancel-edit');
  if (addBtn) addBtn.hidden = false;
  if (saveBtn) saveBtn.hidden = true;
  if (cancelBtn) cancelBtn.hidden = true;
  presetMsg('', true);
}

async function savePresetEdit() {
  if (!PR.editId) return;
  const body = {
    name: ($('#preset-name')?.value || '').trim(),
    url: ($('#preset-url')?.value || '').trim(),
    tag: ($('#preset-tag')?.value || '').trim(),
  };
  if (!body.url) { presetMsg('주소가 비었습니다', false); return; }
  try {
    const r = await fetch('/api/presets/' + encodeURIComponent(PR.editId), {
      method: 'PUT', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || ('HTTP ' + r.status));
    PR.list = j.presets || PR.list;
    cancelPresetEdit();
    renderPresetList();
    renderPresetChips();
    presetMsg('수정했습니다 — 앱을 다시 켜도 그대로 남습니다', true);
  } catch (e) {
    presetMsg('수정하지 못했습니다 — ' + (e.message || e), false);
  }
}

async function addPresetFromDlg() {
  const name = ($('#preset-name')?.value || '').trim();
  const url = ($('#preset-url')?.value || '').trim();
  const tag = ($('#preset-tag')?.value || '').trim();
  if (!url) { presetMsg('주소를 입력하세요', false); return; }
  try {
    const r = await fetch('/api/presets', { method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ name, url, tag }) });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || ('HTTP ' + r.status));
    PR.list = j.presets || PR.list;
    if ($('#preset-name')) $('#preset-name').value = '';
    if ($('#preset-url')) $('#preset-url').value = '';
    if ($('#preset-tag')) $('#preset-tag').value = '';
    renderPresetList();
    renderPresetChips();
    presetMsg('목록에 넣었습니다', true);
  } catch (e) {
    presetMsg('넣지 못했습니다 — ' + (e.message || e), false);
  }
}

async function deletePreset(pid) {
  const p = PR.list.find(x => x.id === pid);
  if (!p) return;
  if (!confirm(`‘${p.name}’ 주소를 저장 목록에서 지울까요?\n(나중에 [기본값 복원]으로 되살릴 수 있습니다)`)) return;
  try {
    const r = await fetch('/api/presets/' + encodeURIComponent(pid), { method: 'DELETE' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || ('HTTP ' + r.status));
    PR.list = j.presets || [];
    renderPresetList();
    renderPresetChips();
    presetMsg('지웠습니다', true);
  } catch (e) {
    presetMsg('지우지 못했습니다 — ' + (e.message || e), false);
  }
}

async function resetPresets() {
  if (!confirm('저장 목록을 기본값(지역민방 온에어 8개)으로 돌릴까요?\n직접 추가한 주소는 사라집니다.')) return;
  try {
    const r = await fetch('/api/presets/reset', { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || ('HTTP ' + r.status));
    PR.list = j.presets || [];
    renderPresetList();
    renderPresetChips();
    presetMsg('기본값으로 돌렸습니다', true);
  } catch (e) {
    presetMsg('복원하지 못했습니다 — ' + (e.message || e), false);
  }
}

/* ---------------- 채널 알림 켜기/끄기 (v1.1.17) ---------------- */
async function toggleAlarmMute(ch) {
  const cur = (S.data?.channels || []).find(c => c.ch === ch);
  const mute = !(cur && cur.alarm_mute);
  try {
    const r = await fetch(`/api/channels/${ch}/alarm`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ mute }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || ('HTTP ' + r.status));
    await fetchState();
  } catch (e) {
    alert('알림 설정을 바꾸지 못했습니다 — ' + (e && e.message ? e.message : e));
  }
}

/* ---------------- 화질 모드 — [고화질] ↔ [절약 모드] (v1.2.0) ----------------

   사옥 두 곳을 잇는 회선(VPN·인터넷)이 좁을 때를 위한 스위치다.

   · 고화질(기본): 지금처럼 `<video>`가 원본 HLS·파일을 직접 받아 GPU로 그린다.
   · 절약 모드: 타일의 `<video>`를 끄고 **가벼운 /ws/video 프리뷰 JPEG만** 받는다.
     서버(`/ws/video?saver=1`)도 채널당 1초 2장만 보내므로 8채널 합쳐 4~5Mbps 수준이다.
     확대(모달) 화면만은 잘 보이도록 원본 영상으로 본다 — 한 채널만 잠깐 쓰는 양이다. */
const QL = { mode: 'full', key: 'sdi.quality', saverGap: 0.5 };
function qlLoad() {
  try { QL.mode = localStorage.getItem(QL.key) === 'saver' ? 'saver' : 'full'; }
  catch (e) { QL.mode = 'full'; }
}
function qlSaver() { return QL.mode === 'saver'; }
function qlPaint() {
  const btn = $('#btn-quality');
  const saver = qlSaver();
  if (btn) {
    btn.textContent = saver ? '절약 모드' : '고화질';
    btn.classList.toggle('saver', saver);
    btn.setAttribute('aria-pressed', saver ? 'true' : 'false');
    btn.title = saver
      ? '절약 모드 — 사옥 간·VPN 회선을 아끼려고 가벼운 프리뷰만 받습니다. 누르면 고화질로 돌아갑니다(확대 화면만 원본)'
      : '고화질 — 영상을 원본으로 받아 GPU로 그립니다. 회선이 좁으면 눌러 [절약 모드]로 바꾸세요';
  }
  document.body.classList.toggle('saver-mode', saver);
}
function qlSet(mode, save) {
  const next = mode === 'saver' ? 'saver' : 'full';
  const changed = next !== QL.mode;
  QL.mode = next;
  if (save !== false) { try { localStorage.setItem(QL.key, next); } catch (e) { } }
  qlPaint();
  if (next === 'saver') {
    // 타일의 <video>를 모두 떼고 대기줄도 비운다 — 남은 연결이 대역폭을 먹지 않게.
    hvPlayQ.q.length = 0;
    Object.keys(HV.on).forEach(k => { if (HV.on[k]) hvStopTile(+k); });
    Object.keys(HV.el).forEach(k => { const el = HV.el[k]; if (el && !el.hidden) hvStopTile(+k); });
  }
  if (changed || save === false) {
    connectVideo();                       // ?saver= 를 붙여 다시 연결한다
    Object.keys(HV.fail).forEach(k => { delete HV.fail[k]; });
    Object.keys(HV.blocked).forEach(k => { delete HV.blocked[k]; });
    (S.data?.channels || []).forEach(c => { safeRun('화질 모드 적용', () => { void hvSync(c.ch); }); });
  }
}

function connectVideo() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  const q = qlSaver() ? '?saver=1' : '';
  try { if (VID.ws) { VID.ws.onclose = null; VID.ws.close(); } } catch (e) { }
  const ws = new WebSocket(`${proto}://${location.host}/ws/video${q}`);
  VID.ws = ws;
  ws.binaryType = 'arraybuffer';
  ws.onmessage = ev => {
    const buf = ev.data;
    if (!buf || buf.byteLength < 10) return;
    const ch = new Uint8Array(buf, 0, 1)[0];
    const q = videoQ[ch] || (videoQ[ch] = { next: null, busy: false });
    q.next = new Blob([new Uint8Array(buf, 5)], { type: 'image/jpeg' });
    if (!q.busy) paintLatest(ch);
  };
  ws.onclose = () => { if (VID.ws === ws) setTimeout(connectVideo, 1500); };
  ws.onerror = () => ws.close();
}
/* 영상 웹소켓 핸들 — 화질 모드를 바꿀 때 새 옵션으로 다시 연다 */
const VID = { ws: null };
/* ---------------- 브라우저 <video> 직접 재생 (v1.1.17) --------------
   왜: 서버가 JPEG로 뿌리면 8채널에서 CPU가 꽉 차고, 소리는 다른 연결로 와서
   립싱크가 1~3초 어긋난다. 로컬 파일·HLS는 브라우저 <video>가 영상+소리를
   한 스트림으로 받아 **GPU로 디코딩·합성**한다 — CCTV 웹 뷰어와 같은 방식이다.
   · 멀티뷰어 타일: 늘 음소거(muted) + autoplay로 부드럽게만 돈다
   · 채널을 클릭해 확대하고 [소리 켜기]를 누르면 그 <video>의 음소거를 풀어
     화면과 소리가 같은 시점에 나간다(립싱크 일치)
   · 재생이 안 되는 형식·DeckLink는 조용히 기존 MJPEG(canvas)로 돌아간다 */
const HV = {
  plan: {},        // ch → 재생 정보(/api/ch/{ch}/play)
  key: {},         // ch → 이 정보를 받아 온 소스 서명
  at: {},          // ch → 받은 시각
  el: {},          // ch → 타일의 <video>
  hls: {},         // ch → hls.js 인스턴스
  on: {},          // ch → 지금 <video>로 재생 중
  fail: {},        // ch → {n, at, msg}
  blocked: {},     // ch → {n, at} 자동재생이 막힌 채널 (v1.1.18)
  beat: 0,
};

function hvChannel(ch) {
  return (S.data?.channels || []).find(c => c.ch === ch) || null;
}
function hvKeyOf(ch) {
  const c = hvChannel(ch);
  return c ? `${c.source_full || ''}|${c.mode || ''}|${c.kind || ''}` : '';
}
function hvAbsolute(src) {
  try { return new URL(src, location.href).href; } catch (e) { return src; }
}
async function hvPlan(ch, force) {
  const key = hvKeyOf(ch);
  const fresh = HV.at[ch] && (Date.now() - HV.at[ch] < 60000);
  if (!force && HV.plan[ch] && HV.key[ch] === key && fresh) return HV.plan[ch];
  try {
    const r = await fetch(`/api/ch/${ch}/play`, { cache: 'no-store' });
    if (!r.ok) throw new Error('HTTP ' + r.status);
    const j = await r.json();
    HV.plan[ch] = j;
    HV.key[ch] = key;
    HV.at[ch] = Date.now();
    if (j.mode !== 'video') hvStopTile(ch);
    return j;
  } catch (e) {
    HV.plan[ch] = { mode: 'mjpeg', reason: '재생 정보를 받지 못했습니다' };
    HV.at[ch] = Date.now();
    return HV.plan[ch];
  }
}
function hvFailed(ch) {
  const f = HV.fail[ch];
  if (!f) return false;
  return Date.now() - f.at < 90000;      // 90초 뒤에는 한 번 더 시도한다
}
function hvTile(ch) {
  const cell = cells[ch] || document.getElementById('cell-' + ch);
  return cell ? cell.querySelector('video.hv') : null;
}
/* 이 채널을 <video>가 지금 실제로 그리고 있는가 (v1.1.18)
   `HV.on`은 '재생을 시작했다'는 표시일 뿐이라, 잠깐 멈췄거나(확대 화면 때문에 pause)
   프레임이 아직 없으면 캔버스가 그려져야 한다. 그 판단을 한 곳에 모은다. */
function hvDrawing(ch) {
  if (typeof HV === 'undefined' || !HV.on[ch]) return false;
  const v = HV.el[ch] || hvTile(ch);
  return !!(v && !v.paused && v.readyState >= 2 && v.videoWidth > 0);
}
function hvBadge(ch) {
  const cell = cells[ch] || document.getElementById('cell-' + ch);
  return cell ? cell.querySelector('.video-tag') : null;
}

/* 타일 하나의 <video>를 보장하고, 소스가 바뀌었으면 새로 물린다 */
function hvEnsure(ch, info) {
  const el = hvTile(ch);
  const cell = cells[ch];
  if (!el || !cell) return null;
  HV.el[ch] = el;
  const src = hvAbsolute(info.src);
  const sig = `${info.kind}|${src}|${info.loop ? 1 : 0}`;
  if (el.dataset.sig === sig) return el;
  hvDetach(ch, el);
  el.dataset.sig = sig;
  el.loop = !!info.loop;
  hvHardenVideo(el);                      // muted·playsinline을 DOM 속성으로도 박아 둔다
  if (info.kind === 'hls' && window.Hls && window.Hls.isSupported()) {
    try {
      const h = new window.Hls({ enableWorker: true, lowLatencyMode: false,
                                 maxBufferLength: 8, backBufferLength: 6 });
      h.on(window.Hls.Events.ERROR, (ev, data) => {
        if (data && data.fatal) hvFail(ch, 'HLS 재생 실패');
      });
      h.loadSource(src);
      h.attachMedia(el);
      HV.hls[ch] = h;
      return el;
    } catch (e) { /* 아래 기본 src로 물러난다 */ }
  }
  el.src = src;
  return el;
}
function hvDetach(ch, el) {
  const h = HV.hls[ch];
  if (h) { try { h.destroy(); } catch (e) { } delete HV.hls[ch]; }
  if (!el) return;
  try { el.pause(); } catch (e) { }
  try { el.removeAttribute('src'); el.load(); } catch (e) { }
  // v1.1.18 — 주소를 떼었으니 '이미 물려 있다'는 표식도 지운다.
  //   남겨 두면 자동재생이 막혔다가 다시 시도할 때 hvEnsure가 주소를 안 붙여
  //   readyState 0(검은 화면)에 머무는 일이 생긴다.
  try { delete el.dataset.sig; } catch (e) { }
}
/* 자동재생이 브라우저에 막히지 않게 하는 최소 조건 (v1.1.18)
   pywebview(WebKit)·Safari는 `el.muted = true`(속성)만으로는 부족하고,
   DOM에 `muted`·`playsinline` 속성이 있어야 소리 없는 자동재생을 허용한다. */
function hvHardenVideo(el) {
  if (!el) return;
  try {
    el.muted = true;
    el.defaultMuted = true;
    el.setAttribute('muted', '');
    el.setAttribute('playsinline', '');
    el.setAttribute('webkit-playsinline', '');
    el.setAttribute('preload', 'auto');
    el.playsInline = true;
  } catch (e) { }
}

function hvMarkTile(ch, on, note) {
  const cell = cells[ch];
  const cv = cell ? cell.querySelector('.cv') : null;
  if (cv) cv.classList.toggle('video-on', !!on);
  const tag = hvBadge(ch);
  if (tag) {
    tag.hidden = !on && !note;
    tag.textContent = on ? 'GPU 재생' : (note || '');
  }
  HV.on[ch] = !!on;
}
async function hvPost(ch, on) {
  try {
    await fetch(`/api/ch/${ch}/html5`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ on: !!on }),
    });
  } catch (e) { /* 서버가 없으면 그냥 MJPEG로 돈다 */ }
}
function hvFail(ch, msg) {
  const n = (HV.fail[ch]?.n || 0) + 1;
  HV.fail[ch] = { n, at: Date.now(), msg: msg || '재생 실패' };
  hvStopTile(ch, msg || 'MJPEG 전환');
  hvPost(ch, false);
}
function hvStopTile(ch, note) {
  const el = hvTile(ch);
  if (el) { hvDetach(ch, el); el.hidden = true; }
  if (HV.on[ch]) hvPost(ch, false);
  hvMarkTile(ch, false, note || '');
  const z = $('#zoom-video');
  if (z && Z.ch === ch && !z.hidden) stopZoomVideo();
}

/* render()가 1초마다 부른다 — 소스가 바뀌지 않았으면 하는 일이 없다 */
async function hvSync(ch) {
  const c = hvChannel(ch);
  if (!c) return;
  // v1.2.0 — [절약 모드]는 타일에서 원본 영상을 받지 않는다(사옥 간 대역폭 절감).
  //   타일은 /ws/video 프리뷰 JPEG로 그리고, 확대 화면만 원본으로 본다.
  if (qlSaver()) {
    const tel = hvTile(ch);
    if (HV.on[ch] || (tel && !tel.hidden)) hvStopTile(ch);
    return;
  }
  const info = await hvPlan(ch);
  const el = hvTile(ch);
  if (!el) return;
  if (info.mode !== 'video' || hvFailed(ch)) {
    if (HV.on[ch] || !el.hidden) hvStopTile(ch);
    const tag = hvBadge(ch);
    if (tag && info.mode !== 'video' && info.reason && !HV.on[ch]) {
      tag.hidden = true;        // MJPEG로 이미 잘 나오면 굳이 표시하지 않는다
    }
    return;
  }
  if (!hvEnsure(ch, info)) return;
  el.hidden = false;
  if (!el.paused && HV.on[ch]) return;
  hvSchedulePlay(ch);
}

/* ---------------- 재생 시작은 한 채널씩, 70ms 간격으로 (v1.1.18) ----------------
   pywebview(WebKit)·Safari는 12개 <video>.play()를 한꺼번에 부르면 미디어 파이프라인이
   감당하지 못해 뒤쪽이 거절(reject)된다. 그래서 대기줄에 넣고 한 번에 하나씩 띄운다. */
const hvPlayQ = { q: [], timer: 0, gap: 70 };
function hvSchedulePlay(ch) {
  if (hvPlayQ.q.includes(ch)) return;
  hvPlayQ.q.push(ch);
  hvDrainPlay();
}
function hvDrainPlay() {
  if (hvPlayQ.timer || !hvPlayQ.q.length) return;
  hvPlayQ.timer = setTimeout(() => {
    hvPlayQ.timer = 0;
    const ch = hvPlayQ.q.shift();
    if (ch != null) hvAttemptPlay(ch);
    hvDrainPlay();
  }, hvPlayQ.gap);
}
function hvAttemptPlay(ch) {
  if (qlSaver()) return;                 // v1.2.0 — 절약 모드
  const el = HV.el[ch] || hvTile(ch);
  if (!el || HV.on[ch]) return;
  HV.el[ch] = el;
  hvHardenVideo(el);
  const fail = msg => hvBlocked(ch, msg);
  try {
    const p = el.play();
    if (p && typeof p.catch === 'function') {
      p.catch(err => {
        const why = (err && (err.name === 'NotAllowedError'
                             || /gesture|allowed|activation/i.test(err.message || '')))
          ? '자동재생 차단' : '재생 시작 실패';
        fail(why);
      });
    }
  } catch (e) { fail('재생 시작 실패'); }
}

/* 자동재생이 막혔을 때 (v1.1.18)
   검은 화면으로 두지 않는다 — 곧바로 <video>를 숨겨 캔버스(MJPEG)로 보여 주고,
   화면을 한 번 누르면(사용자 제스처) 다시 재생을 시도한다. */
function hvBlocked(ch, msg) {
  const b = HV.blocked[ch] || { n: 0, at: 0 };
  b.n += 1;
  b.at = Date.now();
  HV.blocked[ch] = b;
  hvStopTile(ch, b.n === 1 ? 'MJPEG로 보는 중 — 누르면 영상 재생' : 'MJPEG 재생');
  hvPost(ch, false);
  // 두 번까지는 저절로 한 번 더 해 보고, 그 뒤에는 사용자가 누를 때까지 기다린다.
  if (b.n < 2) setTimeout(() => { if (hvChannel(ch)) hvSync(ch); }, 6000);
  else HV.fail[ch] = { n: 1, at: Date.now(), msg: msg || '자동재생 차단' };
}

/* 사용자가 화면을 누르면 막혔던 영상을 다시 시작한다 — 진짜 클릭이 있은 뒤에는
   WebKit도 <video> 재생을 허용한다. */
let hvRetryAt = 0;
function hvRetryFromGesture() {
  if (!Object.keys(HV.blocked).length && !Object.keys(HV.fail).length) return;
  const now = Date.now();
  if (now - hvRetryAt < 2500) return;
  hvRetryAt = now;
  Object.keys(HV.fail).forEach(k => { delete HV.fail[k]; });
  Object.keys(HV.blocked).forEach(k => { delete HV.blocked[k]; });
  (S.data?.channels || []).forEach(c => hvRetryChannel(c.ch));
}
/* 한 채널을 처음부터 다시 물려 재생한다 — 주소가 떨어졌으면 다시 붙인다. */
function hvRetryChannel(ch) {
  if (qlSaver()) return;                 // v1.2.0 — 절약 모드에서는 타일 영상을 다시 켜지 않는다
  const info = HV.plan[ch];
  if (!info || info.mode !== 'video') return;
  const el = hvEnsure(ch, info);
  if (!el) return;
  el.hidden = false;
  hvSchedulePlay(ch);
}

/* render()가 1초마다 부른다 — 소스가 바뀌지 않았으면 하는 일이 없다 */
async function hvSync(ch) {
  const c = hvChannel(ch);
  if (!c) return;
  // v1.2.0 — [절약 모드]는 타일에서 원본 영상을 받지 않는다(사옥 간 대역폭 절감).
  if (qlSaver()) {
    const tel = hvTile(ch);
    if (HV.on[ch] || (tel && !tel.hidden)) hvStopTile(ch);
    return;
  }
  const info = await hvPlan(ch);
  const el = hvTile(ch);
  if (!el) return;
  if (info.mode !== 'video' || hvFailed(ch)) {
    if (HV.on[ch] || !el.hidden) hvStopTile(ch);
    const tag = hvBadge(ch);
    if (tag && info.mode !== 'video' && info.reason && !HV.on[ch]) {
      tag.hidden = true;        // MJPEG로 이미 잘 나오면 굳이 표시하지 않는다
    }
    return;
  }
  if (!hvEnsure(ch, info)) return;
  el.hidden = false;
  if (!el.paused && HV.on[ch]) return;
  hvSchedulePlay(ch);
}

function hvWatchPlaying(ch, el) {
  HV.el[ch] = el;
  const mark = () => {
    if (HV.fail[ch] && Date.now() - HV.fail[ch].at < 90000) return;
    delete HV.blocked[ch];
    hvMarkTile(ch, true);
    hvPost(ch, true);
    dgVideoKick();                 // 계통도 노드 캔버스도 곧바로 영상으로 그린다
    hvHeartbeatSoon();
  };
  el.addEventListener('playing', mark);
  el.addEventListener('loadeddata', () => { if (!el.paused) mark(); });
  el.addEventListener('error', () => hvFail(ch, '영상 재생 실패'));
  el.addEventListener('stalled', () => { if (!el.paused && el.readyState < 2) hvFail(ch, '영상 멈춤'); });
}
/* 재생이 시작되면 서버에 바로 알린다 — 20초 하트비트를 기다리지 않는다 */
function hvHeartbeatSoon() {
  if (hvHeartbeatSoon.t) return;
  hvHeartbeatSoon.t = setTimeout(() => {
    hvHeartbeatSoon.t = 0;
    Object.keys(HV.on).forEach(k => { if (HV.on[k]) hvPost(+k, true); });
  }, 800);
}

/* 20초마다 '아직 보고 있다'고 알린다 — 서버는 그동안 저부하로 감시한다 */
function hvHeartbeat() {
  const now = Date.now();
  if (now - HV.beat < 20000) return;
  HV.beat = now;
  Object.keys(HV.on).forEach(ch => { if (HV.on[ch]) hvPost(+ch, true); });
  // 확대 화면만 <video>로 재생 중인 채널도 알린다
  if (Z.ch && Z.h5) hvPost(Z.ch, true);
}

/* ---------------- 확대 화면의 <video> (소리까지 이 요소에서) ---------------- */
function zoomVideo() { const v = $('#zoom-video'); return v && !v.hidden ? v : null; }
function stopZoomVideo() {
  const v = $('#zoom-video');
  if (!v) return;
  try { v.muted = true; v.pause(); v.removeAttribute('src'); v.load(); } catch (e) { }
  v.hidden = true;
  const st = $('#zoom-stage');
  if (st) st.classList.remove('video-on');
  if (Z.h5) { Z.h5 = false; Z.on = false; Z.gain = null; audioUI(); }
}
async function startZoomVideo(ch) {
  const info = HV.plan[ch] || await hvPlan(ch);
  const v = $('#zoom-video');
  if (!v || !info || info.mode !== 'video' || hvFailed(ch)) { stopZoomVideo(); return false; }
  const src = hvAbsolute(info.src);
  if (v.dataset.sig !== `${info.kind}|${src}`) {
    stopZoomVideo();
    v.dataset.sig = `${info.kind}|${src}`;
    v.loop = !!info.loop;
    v.muted = !Z.on;
    hvHardenVideo(v);
    if (Z.on) { v.muted = false; v.defaultMuted = false; v.removeAttribute('muted'); }
    try { v.volume = Z.vol; } catch (e) { }
    if (info.kind === 'hls' && window.Hls && window.Hls.isSupported()) {
      try {
        const h = new window.Hls({ enableWorker: true, lowLatencyMode: false,
                                   maxBufferLength: 10, backBufferLength: 8 });
        h.on(window.Hls.Events.ERROR, (ev, data) => {
          if (data && data.fatal) { stopZoomVideo(); hvFail(ch, 'HLS 재생 실패'); }
        });
        h.loadSource(src);
        h.attachMedia(v);
        HV.hls['z' + ch] = h;
      } catch (e) { v.src = src; }
    } else {
      v.src = src;
    }
    v.addEventListener('error', () => { if (Z.ch === ch) { stopZoomVideo(); hvFail(ch, '영상 재생 실패'); } },
                       { once: true });
  }
  v.hidden = false;
  const st = $('#zoom-stage');
  if (st) st.classList.add('video-on');
  // 확대하는 동안 타일의 <video>는 잠시 멈춰 GPU·디코더를 한 번만 쓴다(닫으면 1초 안에 다시 돈다)
  const tile = hvTile(ch);
  if (tile) { try { tile.pause(); } catch (e) { } }
  v.muted = !Z.on;
  try { v.volume = Z.vol; } catch (e) { }
  try {
    const p = v.play();
    if (p && typeof p.catch === 'function') p.catch(() => { v.muted = true; const q = v.play(); if (q && q.catch) q.catch(() => { }); });
  } catch (e) { }
  hvPost(ch, true);
  return true;
}

function connectState() {
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';  const ws = new WebSocket(`${proto}://${location.host}/ws/state`);
  ws.onmessage = ev => { try { S.data = JSON.parse(ev.data); render(); } catch (e) { } };
  ws.onclose = () => setTimeout(async () => { await fetchState(); connectState(); }, 1500);
  ws.onerror = () => ws.close();
}
async function fetchState() {
  try { S.data = await (await fetch('/api/state', { cache: 'no-store' })).json(); render(); } catch (e) { }
}

/* 상단 GPU 표시 (v1.1.17) — 디코딩·화면 그리기가 그래픽카드로 가는지 한눈에 */
async function loadGpuPill() {
  const el = $('#gpu-pill');
  if (!el) return;
  try {
    const j = await (await fetch('/api/system/gpu', { cache: 'no-store' })).json();
    const name = j.backend ? String(j.label || '').replace('GPU 자동 ', '').replace(/[()]/g, '') : '';
    el.textContent = j.backend ? `GPU ${name}` : 'CPU';
    el.hidden = false;
    el.classList.toggle('cpu', !j.backend);
    el.title = j.backend
      ? `GPU 가속: ${j.label}${j.verified ? ' (검증됨)' : ''} — 영상 디코딩을 그래픽카드로 넘겨 CPU·발열·팬 소음을 줄입니다`
      : 'CPU로 동작 중 — 이 컴퓨터에서 쓸 수 있는 GPU 가속을 찾지 못했습니다';
  } catch (e) { /* 표시만 생략 — 재생·감시는 그대로 */ }
}
window.__sdiGpu = async refresh => (await (await fetch('/api/system/gpu' + (refresh ? '?refresh=1' : ''), { cache: 'no-store' })).json());
window.__sdiVideoState = () => ({ on: Object.keys(HV.on).filter(k => HV.on[k]).map(Number),
                                   plan: HV.plan, fail: HV.fail,
                                   blocked: Object.keys(HV.blocked).map(Number) });
/* 화질 모드(고화질·절약) 상태 — 화면 시험용 (v1.2.0) */
window.__sdiQuality = () => ({ mode: QL.mode, saver: qlSaver(),
                               ws: VID.ws ? String(VID.ws.url || '') : '',
                               drawing: Object.keys(HV.on).filter(k => hvDrawing(+k)).length });
/* 계통도 노드 캔버스가 <video>를 그리고 있는지 (v1.1.18 / v1.2.0은 30fps 제한) */
window.__sdiDiagramVideo = () => ({ raf: DGV.raf, drew: DGV.drew, last: DGV.last,
                                    minMs: DGV_MIN_MS, gap: DGV.gap, cost: DGV.cost,
                                    nodes: Object.keys(nodes).map(Number) });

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
  // 계통도 화면에서는 <video> 프레임을 노드 캔버스로 계속 복사한다(v1.1.18).
  if (v === 'diagram') dgVideoKick(); else dgVideoStop();
  // 보기 선택은 이 기기에서만 유지한다(새로고침해도 그대로, 다른 PC 화면은 그대로).
  // 단, 듀얼 모니터 두 번째 창(계통도 전용)은 메인 창의 보기 선택을 덮지 않는다.
  if (!document.body.classList.contains('dual-diagram')) {
    try { localStorage.setItem('sdi.view', v); } catch (e) { }
  }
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
// 나가는 길 네 가지 (v1.1.8, v1.1.9에서 바깥 클릭 보강): 머리글 [닫기] 버튼 · ESC ·
// 바깥쪽 클릭 · 같은 메뉴 버튼 다시 누르기(토글). 설정만이 아니라 모든 패널 공통이다.
const PANEL_TITLES = {
  fault: '강제 장애', input: '입력', channels: '채널', history: '이력',
  rules: '장애 기준', logo: '로고', settings: '설정',
};
let drawerCloseTimer = 0;
function syncMenuOffButton() {
  const open = !!S.drawer;
  document.body.classList.toggle('drawer-open', open);
  const b = $('#btn-menu-off');
  if (!b) return;
  b.disabled = !open;
  b.classList.toggle('on', open);
  b.setAttribute('aria-disabled', String(!open));
}
function openDrawer(panel) {
  const d = $('#drawer');
  if (!d) return;
  // 이미 열린 같은 패널의 메뉴 버튼을 다시 누르면 닫는다
  if (S.drawer === panel && !d.hidden) { closeDrawer(); return; }
  clearTimeout(drawerCloseTimer);
  S.drawer = panel;
  d.hidden = false;
  // 오른쪽 메뉴 모드에서는 어두운 막(scrim)을 깔아 바깥 클릭으로 닫는다.
  // 상단 메뉴 모드에서는 막 없이, 문서 클릭 감지로 바깥 클릭을 잡는다.
  setHidden('#scrim', !document.body.classList.contains('menu-right'));
  // 창이 가려져 있으면 requestAnimationFrame이 멈춰 드로어가 화면 밖에
  // 남을 수 있다. 강제 리플로 뒤 바로 열어 애니메이션과 표시를 모두 지킨다.
  void d.offsetWidth;
  d.classList.add('open');
  // 패널 내용 그리기가 실패해도 메뉴 자체와 닫기 버튼은 살아 있게 한다.
  safeRun('메뉴 화면 표시', () => switchPanel(panel));
  syncMenuOffButton();
}
function closeDrawer(keepScrim) {
  const d = $('#drawer');
  if ((!d || d.hidden) && !S.drawer) {
    S.drawer = null;
    syncMenuOffButton();
    return;
  }
  S.drawer = null;
  syncMenuOffButton();
  $$('#menubar [data-panel]').forEach(b => b.classList.remove('on'));
  $$('.dtab').forEach(b => b.classList.remove('on'));
  if (d) d.classList.remove('open');
  clearTimeout(drawerCloseTimer);
  // 텔레그램 창처럼 어두운 막을 이어서 쓰는 모달은 keepScrim=true로 막을 남긴다.
  // (버튼 클릭으로 불리면 첫 인자가 클릭 이벤트라 === true일 때만 적용된다.)
  drawerCloseTimer = setTimeout(() => {
    if (d) d.hidden = true;
    if (keepScrim !== true) setHidden('#scrim', true);
  }, 180);
}
function switchPanel(p) {
  S.drawer = p;
  S.lastPanel = p;
  syncMenuOffButton();
  // 장애 기준 표는 칸이 많아 드로어를 넓게 연다(폰에서는 그대로 전체 폭).
  document.body.classList.toggle('rules-wide', p === 'rules');
  $$('.panel').forEach(x => x.classList.toggle('on', x.id === 'panel-' + p));
  $$('.dtab').forEach(b => b.classList.toggle('on', b.dataset.panel === p));
  $$('#menubar [data-panel]').forEach(b => b.classList.toggle('on', b.dataset.panel === p));
  const dt = $('#drawer-title');
  if (dt) dt.textContent = PANEL_TITLES[p] || '메뉴';
  // 긴 메뉴를 바꿔 열 때는 머리글 아래 본문 맨 위부터 보이게 한다.
  const drawerBody = $('.drawer-body');
  if (drawerBody) drawerBody.scrollTop = 0;
  // 패널 내용 하나가 실패해도 드로어·닫기·다른 메뉴 전환은 계속 동작해야 한다.
  if (p === 'fault') safeRun('강제 장애 화면 표시', renderFaultPanel);
  if (p === 'input') {
    safeRun('입력 화면 표시', () => {
      renderInputPanel();
      if (!S.dl) void Promise.resolve(scanDecklink()).catch(e => console.error('DeckLink 조회 실패:', e));
    });
  }
  if (p === 'channels') safeRun('채널 화면 표시', renderChannelPanel);
  if (p === 'history') safeRun('이력 화면 표시', renderHistory);
  if (p === 'rules') safeRun('장애 기준 화면 표시', renderRules);
  if (p === 'logo') safeRun('로고 화면 표시', renderLogoPanel);
  if (p === 'settings') safeRun('설정 화면 표시', renderSettings);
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
    // 화면 상태도 같이 맞춘다 — 안 그러면 패널을 다시 그릴 때 옛 상태로 돌아간다
    const ch = (S.data?.channels || []).find(c => c.ch === +b.dataset.ch);
    if (ch) {
      ch.forced = (ch.forced || []).filter(k => k !== b.dataset.kind);
      if (on) ch.forced.push(b.dataset.kind);
    }
    await fetch(`/api/channels/${b.dataset.ch}/fault`, {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ kind: b.dataset.kind, on })
    });
  });
  const clr = $('#fault-clear');
  if (clr) clr.onclick = async () => {
    await fetch('/api/faults/clear', { method: 'POST' });
    (S.data?.channels || []).forEach(c => { c.forced = []; });
    await fetchState();
    renderFaultPanel();
  };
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

function historyCardHtml(raw) {
  const i = incidentView(raw);
  const g = i.grade === 1 ? 'g1' : i.grade === 2 ? 'g2' : 'g0';
  return `<div class="hcard">
      <div class="h1"><span class="${g}">${escapeAttr(i.grade_text)}</span><b>${escapeAttr(i.started_time)}</b>
        <span style="color:#9fb0bf">${escapeAttr((i.test ? '[시험] ' : '') + i.badge + ' ' + i.title)}</span>
        <span style="margin-left:auto;color:${i.status === '진행' ? '#ff9a9b' : '#7e8d9b'}">${escapeAttr(i.status)} ${i.duration_sec}초</span></div>
      <div class="h2">${escapeAttr(i.label_display)} · ${escapeAttr(i.verdict.cause)} / ${escapeAttr(i.verdict.note)}<br>조치: ${escapeAttr(i.verdict.action)}</div>
      <div class="acts">
        ${i.media.clip && i.id ? `<a href="#" data-clip="${escapeAttr(i.id)}">클립</a>` : ''}
        ${i.media.snapshot ? `<a href="${escapeAttr(i.media.snapshot)}" target="_blank" rel="noopener">스냅샷</a>` : ''}
        ${i.media.graph ? `<a href="${escapeAttr(i.media.graph)}" target="_blank" rel="noopener">그래프</a>` : ''}
      </div></div>`;
}
function renderHistory() {
  const p = $('#panel-history');
  if (!p) return;
  const body = p.closest ? p.closest('.drawer-body') : null;
  const scrollTop = body ? body.scrollTop : 0;
  const incs = incidentList();
  if (!incs.length) {
    if (p.dataset.sig !== 'empty') { p.dataset.sig = 'empty'; p.innerHTML = '<h4>장애 이력</h4><p class="note">오늘 기록된 장애가 없습니다.</p>'; }
    if (body) body.scrollTop = scrollTop;
    return;
  }
  // 제목의 약속대로 최근 30건만 DOM으로 만든다. 전체가 수천 건이어도 화면이 얼지 않는다.
  const shown = incs.slice(0, 30);
  // v1.2.2 — 내용이 그대로면 다시 그리지 않는다(1초 주기 갱신에 innerHTML 재생성 낭비).
  // v1.2.3 — 카드에 실제로 그리는 필드를 모두 서명에 넣는다(note·action·클립/스냅샷/그래프 링크 등).
  const views = shown.map(incidentView);
  const sig = incs.length + '|' + views.map(i => [
    i.id, i.grade, i.grade_text, i.started_time, i.test ? 1 : 0, i.badge, i.title, i.label_display,
    i.status, i.duration_sec, i.verdict.cause, i.verdict.note, i.verdict.action,
    i.media.clip, i.media.snapshot, i.media.graph,
  ].join('\u001f')).join('\u001e');
  if (p.dataset.sig === sig) return;
  p.dataset.sig = sig;
  const countText = incs.length > shown.length
    ? `오늘 · 전체 ${incs.length}건 중 최근 ${shown.length}건`
    : `오늘 · 최근 ${shown.length}건`;
  p.innerHTML = `<h4>장애 이력 (${countText})</h4><div class="hist">${shown.map(historyCardHtml).join('')}</div>`;
  // 1초 주기 갱신으로 다시 그려도 읽던 위치가 위아래로 튀지 않게 되돌린다.
  if (body) body.scrollTop = scrollTop;
  $$('#panel-history [data-clip]').forEach(a => a.onclick = e => {
    e.preventDefault();
    const inc = views.find(i => i.id === a.dataset.clip);
    if (inc) safeRun('클립 열기', () => openClip(inc));
  });
}

/* ---------------- 장애 기준 (v1.1.2) --------------
   사용자가 “몇 초 이상이면 1등급/2등급인지”를 항목별로 정하고, 그레이+톤 같은
   정상 화면은 장애로 보지 않게 제외 규칙을 둔다. 저장하면 실행 중인 채널에 바로 반영된다. */
const GRADE_TEXT = { 1: '1등급', 2: '2등급', 0: '경고' };
let ruleSaveTimer = 0;

function readRulesFromDom() {
  const issues = {}, exclusions = {}, channel_rules = {};
  $$('#panel-rules [data-key]').forEach(el => {
    const o = {
      enabled: $('[data-on]', el).checked,
      grade: Number($('[data-grade]', el).value),
      alarm: $('[data-alarm]', el).checked,
    };
    const sec = $('[data-sec]', el);
    if (sec) o.sec = Number(sec.value);
    $$('[data-f]', el).forEach(i => { o[i.dataset.f] = Number(i.value); });
    issues[el.dataset.key] = o;
  });
  const gt = $('#ex-gray-tone');
  if (gt) exclusions.ignore_gray_tone = gt.checked;
  $$('#panel-rules [data-ex]').forEach(i => { exclusions[i.dataset.ex] = Number(i.value); });
  $$('#panel-rules .rch').forEach(row => {
    channel_rules[row.dataset.ch] = {
      exclude: $$('.rchip.on', row).map(b => b.dataset.exKey),
      alarm_mute: $('[data-mute]', row).checked,
    };
  });
  return { issues, exclusions, channel_rules };
}

function renderRuleSummary(issues) {
  const box = $('#rule-sum');
  if (!box) return;
  const by = { 1: [], 2: [], 0: [] };
  (S.issueMeta || []).forEach(m => {
    const v = (issues || {})[m.key] || {};
    if (!v.enabled) return;
    const g = Number(v.grade);
    if (!by[g]) return;
    const t = m.no_sec ? ' (횟수)' : ` ${Number(v.sec || 0).toFixed(1)}초`;
    by[g].push(m.label + t);
  });
  const line = (g, cls) => `<div class="rsl ${cls}"><b>${GRADE_TEXT[g]}</b>` +
    `<span>${by[g].length ? by[g].join(' · ') : '없음'}</span></div>`;
  box.innerHTML = line(1, 'g1') + line(2, 'g2') + line(0, 'g0') +
    `<div class="rsl info"><b>알림</b><span>텔레그램은 설정한 알림 등급 이상만 발송합니다 — 지금: ${
      ({ 1: '1등급만', 2: '1·2등급', 3: '경고까지' })[(S.settings?.telegram || {}).min_grade] || '1·2등급'}</span></div>`;
}

function renderRules() {
  const box = $('#panel-rules');
  const s = S.settings;
  if (!s || !(S.issueMeta || []).length) {
    box.innerHTML = '<p class="note">설정을 불러오는 중…</p>';
    return;
  }
  const iss = s.issues || {};
  const ex = s.exclusions || {};
  const cr = s.channel_rules || {};
  const rows = S.issueMeta.map(m => {
    const v = Object.assign({}, m.default, iss[m.key] || {});
    const secCell = m.no_sec
      ? '<span class="rna" title="클리핑은 초가 아니라 60초 안 발생 횟수로 판정합니다">횟수 기준</span>'
      : `<label class="rfld"><span>지속</span><input class="rnum" type="number" data-sec min="0" max="3600" step="0.1" value="${Number(v.sec).toFixed(1)}" aria-label="${m.label} 지속 시간(초)"><em>초 이상</em></label>`;
    const fields = (m.fields || []).map(f => `
      <label class="rfld" title="${escapeAttr(f.label)} ${escapeAttr(f.unit)}">
        <span>${escapeAttr(f.label)}</span>
        <input class="rnum" type="number" data-f="${f.k}" min="${f.min}" max="${f.max}" step="${f.step}"
          value="${v[f.k] ?? m.default[f.k] ?? ''}" aria-label="${m.label} ${escapeAttr(f.label)}">
        <em>${escapeAttr(f.unit)}</em>
      </label>`).join('');
    const g = Number(v.grade);
    return `<div class="rule ${v.enabled ? '' : 'off'}" data-key="${m.key}">
      <div class="rl-top">
        <b>${m.label}</b><small>${m.help}</small>
        <label class="rsw" title="이 항목을 감시할지"><input type="checkbox" data-on ${v.enabled ? 'checked' : ''}> 사용</label>
      </div>
      <div class="rl-row">
        ${secCell}
        <label class="rfld"><span>등급</span><select data-grade aria-label="${m.label} 등급">
          <option value="1" ${g === 1 ? 'selected' : ''}>1등급</option>
          <option value="2" ${g === 2 ? 'selected' : ''}>2등급</option>
          <option value="0" ${g === 0 ? 'selected' : ''}>경고</option>
        </select></label>
        <label class="rsw" title="텔레그램 알림을 보낼지"><input type="checkbox" data-alarm ${v.alarm ? 'checked' : ''}> 알림</label>
      </div>
      ${fields ? `<div class="rl-fx">${fields}</div>` : ''}
    </div>`;
  }).join('');

  const exFields = (S.exclFields || []).map(f => `
    <label class="rfld"><span>${escapeAttr(f.label)}</span>
      <input class="rnum" type="number" data-ex="${f.k}" min="${f.min}" max="${f.max}" step="${f.step}"
        value="${ex[f.k] ?? ''}" aria-label="${escapeAttr(f.label)}"><em>${escapeAttr(f.unit)}</em></label>`).join('');

  const chRows = (S.data?.channels || []).map(ch => {
    const cur = cr[String(ch.ch)] || {};
    const list = cur.exclude || [];
    return `<div class="rch" data-ch="${ch.ch}">
      <div class="rch-h"><span class="bd">${ch.badge}</span><b>${escapeAttr(ch.title)}</b>
        <label class="rch-mute" title="이 채널의 장애는 계속 판정하되 텔레그램 알림만 보내지 않습니다">
          <input type="checkbox" data-mute ${cur.alarm_mute ? 'checked' : ''}> 알림 끄기</label></div>
      <div class="rch-chips">${S.issueMeta.map(m =>
        `<button type="button" class="rchip${list.includes(m.key) ? ' on' : ''}" data-ex-key="${m.key}"
           title="${m.label} — 이 채널에서는 감시·알람에서 뺍니다">${m.label}</button>`).join('')}</div>
    </div>`;
  }).join('');

  box.innerHTML = `
    <h4>장애 기준 <span class="rsum-cap">항목별 지속 시간(초)·등급·알림</span></h4>
    <p class="note">측정값이 <b>정한 시간 이상</b> 이어질 때만 장애로 확정합니다. 등급은 <b>1등급(긴급)</b>·
      <b>2등급(주의)</b>·<b>경고(상태만 표시)</b> 중에서 고르고, 알림을 꺼 두면 기록만 하고 텔레그램은 보내지 않습니다.
      <b>로고 없음은 기본 2등급</b>입니다 — 광고 시간에 로고가 없을 수 있어 1등급으로 올리려면 [로고] 탭에서
      검사 시간대(프로그램 시간)를 먼저 정해 주세요.</p>
    <div class="rsum" id="rule-sum"></div>
    <div class="rules-list">${rows}</div>

    <h4 style="margin-top:16px">제외 규칙 — 정상 신호를 장애로 보지 않기</h4>
    <label class="rgt" title="그레이(회색 단색) 화면에 지속 톤이 함께 나오면 장비 점검용 정파 화면으로 봐 프리즈·화면깨짐·블랙으로 판정하지 않습니다">
      <input type="checkbox" id="ex-gray-tone" ${ex.ignore_gray_tone ? 'checked' : ''}>
      <span><b>그레이 화면 + 톤 신호는 정상</b><small>회색 단색 화면에 1kHz 같은 지속 톤이 들어오면 ‘정상(테스트 패턴)’으로 표시하고 장애·알람에서 뺍니다. 톤이 없으면(무음) 그대로 장애로 잡습니다.</small></span>
    </label>
    <details class="rex" ${''}>
      <summary>제외 판정 세부 기준 (그레이 밝기·편차·톤 레벨)</summary>
      <div class="rflds">${exFields}</div>
      <p class="note">기본값은 50% 회색(밝기 40~215, 편차 8 이내, 채도 14 이하) + −30~−4dBFS에서 거의 변하지 않는 톤입니다.</p>
    </details>

    <h4 style="margin-top:16px">채널별 제외 — 예비·보조 채널 정리</h4>
    <p class="note">항목 칩을 누르면 그 채널에서 그 항목을 <b>감시·알람 모두에서</b> 뺍니다. 알림 끄기는 판정·기록은 그대로 두고 텔레그램만 보내지 않습니다.</p>
    <div class="rchs">${chRows}</div>

    <div class="inline" style="margin-top:12px">
      <button class="btn primary" id="rules-save">저장</button>
      <button class="btn" id="rules-reset" title="항목별 기준·제외 규칙을 배포 기본값으로 되돌립니다">기본값 복원</button>
      <span class="msg" id="rules-msg"></span>
    </div>`;

  renderRuleSummary(iss);
  const msg = $('#rules-msg');
  if (S.rulesMsg.text) {
    msg.className = 'msg' + (S.rulesMsg.ok ? '' : ' err');
    msg.textContent = S.rulesMsg.text;
  }
  // 사용 체크를 풀면 그 줄을 흐리게 — 어떤 항목이 꺼져 있는지 한눈에
  $$('#panel-rules [data-key] [data-on]').forEach(cb => {
    cb.onchange = () => {
      cb.closest('[data-key]').classList.toggle('off', !cb.checked);
      renderRuleSummary(readRulesFromDom().issues);
    };
  });
  $$('#panel-rules [data-key] select, #panel-rules [data-key] input[type=number], #panel-rules [data-ex], #ex-gray-tone')
    .forEach(el => { el.onchange = () => renderRuleSummary(readRulesFromDom().issues); });
  $$('#panel-rules .rchip').forEach(b => {
    b.onclick = () => b.classList.toggle('on');
  });
  $('#rules-save').onclick = saveRules;
  $('#rules-reset').onclick = resetRules;
}

async function saveRules() {
  const msg = $('#rules-msg');
  if (S.readOnly) {
    msg.className = 'msg err';
    msg.textContent = '원격 화면은 읽기 전용입니다 — 조정실 PC에서 바꾸세요.';
    return;
  }
  const body = readRulesFromDom();
  msg.className = 'msg';
  msg.textContent = '저장하는 중…';
  try {
    const r = await fetch('/api/settings', {
      method: 'POST', headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || ('HTTP ' + r.status));
    S.rulesMsg = { text: '저장했습니다 — 실행 중인 채널에 바로 반영했습니다.', ok: true };
    await loadSettings();
    renderRules();
    await fetchState();
    clearTimeout(ruleSaveTimer);
    ruleSaveTimer = setTimeout(() => { S.rulesMsg = { text: '', ok: true }; }, 6000);
  } catch (e) {
    msg.className = 'msg err';
    msg.textContent = '저장하지 못했습니다: ' + (e && e.message ? e.message : e);
  }
}

async function resetRules() {
  if (!confirm('장애 기준과 제외 규칙을 배포 기본값으로 되돌릴까요?')) return;
  const msg = $('#rules-msg');
  try {
    const r = await fetch('/api/settings/issue-defaults', { method: 'POST' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || ('HTTP ' + r.status));
    S.rulesMsg = { text: '기본값으로 되돌렸습니다.', ok: true };
    await loadSettings();
    renderRules();
    await fetchState();
  } catch (e) {
    msg.className = 'msg err';
    msg.textContent = '되돌리지 못했습니다: ' + (e && e.message ? e.message : e);
  }
}

/* ---------------- 로고 검출 (v1.1.6) ----------------
   로고는 프로그램 시간에만 화면에 나옵니다. 광고 시간에 로고가 없다고
   장애로 잡으면 오알람이 나므로, 검사 시간대·로고감지 스위치·EPG(편성표)로
   "지금 프로그램 중인지"를 보고 그때만 로고 검사를 합니다.
   로고 없음은 기본 2등급(경고) — 1등급은 [장애 기준]에서 따로 올립니다. */
const LOGO_MODE_LABEL = { off: '검사 안 함', check: '검사 중', warn: '경고만' };
const LOGO_SCHED_LABEL = { always: '항상 검사', windows: '시간대 지정', program: '로고감지 켜짐일 때만', epg: 'EPG(편성표)' };
const LOGO_DAYS = ['월', '화', '수', '목', '금', '토', '일'];

function logoWindowsText(wins) {
  return (wins || []).map(w => `${w.start}-${w.end}`).join(', ');
}
function parseLogoWindows(text) {
  const out = [];
  for (const part of String(text || '').split(',')) {
    const t = part.trim();
    if (!t) continue;
    const m = t.match(/^(\d{1,2}):(\d{2})\s*-\s*(\d{1,2}):(\d{2})$/);
    if (!m) throw new Error(`시간대 형식이 틀렸습니다: "${t}" (예: 06:00-24:00)`);
    const hh = v => String(Math.min(23, Math.max(0, +v))).padStart(2, '0');
    out.push({ start: `${hh(m[1])}:${m[2]}`, end: `${hh(m[3])}:${m[4]}` });
  }
  return out;
}

async function renderLogoPanel() {
  const box = $('#panel-logo');
  if (!S.data) { box.innerHTML = '<p class="note">채널 상태를 불러오는 중…</p>'; return; }
  let settings = S.settings;
  let model = null;
  try {
    const j = await (await fetch('/api/settings', { cache: 'no-store' })).json();
    settings = j.settings; S.settings = settings;
    S.epgStatus = j.epg_status; S.programMode = j.logo_program_mode;
  } catch (e) { }
  try { model = await (await fetch('/api/logo/model', { cache: 'no-store' })).json(); } catch (e) { }

  const epg = (settings && settings.epg) || {};
  const epgStatus = S.epgStatus || S.data.epg || { sources: [], log: [] };
  const pmOn = !!(S.data.logo_program_mode ?? S.programMode);
  const mapping = epg.mapping || {};

  const srcRows = (epgStatus.sources || []).map(s => `
    <div class="epg-src">
      <b>${escapeAttr(s.label)}</b>
      <span>${s.configured ? '설정됨' : '미설정'}</span>
      <span>${s.programmes ? `프로그램 ${s.programmes}개` : '프로그램 없음'}</span>
      <span>${s.last_fetch ? '가져옴 ' + escapeAttr(s.last_fetch.slice(11, 19)) : '아직 안 가져옴'}</span>
      ${s.error ? `<em class="err">가져오기 실패: ${escapeAttr(s.error)}</em>` : ''}
    </div>`).join('');
  const epgLog = (epgStatus.log || []).slice(-3).map(l =>
    `<div class="epg-log">${escapeAttr(l.at)} · ${escapeAttr(l.source)} · ${escapeAttr(l.error)}</div>`).join('');

  const mapRows = (S.data.channels || []).map(ch => {
    const mid = mapping[String(ch.ch)] || mapping[ch.ch] || '';
    return `<label class="epg-map"><span class="bd">${ch.badge}</span>
      <input data-map-ch="${ch.ch}" value="${escapeAttr(mid)}" placeholder="예: ubc-tv" aria-label="${ch.badge} EPG 채널 ID">
      <em>${escapeAttr(ch.title)}</em></label>`;
  }).join('');

  const chRows = (S.data.channels || []).map(ch => {
    const lg = ch.logo || {};
    const sch = lg.schedule || {};
    const wins = logoWindowsText(sch.windows);
    const days = (sch.days || []).map(Number);
    const meas = (ch.metrics || {});
    const epgInfo = ch.logo_epg || {};
    const modeLabel = LOGO_MODE_LABEL[ch.logo_mode] || ch.logo_mode || '꺼짐';
    const refUrl = ch.logo && ch.logo.reference ? `/media/logos/ch${ch.ch}.png` : null;
    return `<div class="logo-row" data-ch="${ch.ch}">
      <div class="logo-h">
        <span class="bd">${ch.badge}</span><b>${escapeAttr(ch.title)}</b>
        <span class="logo-state ${ch.logo_mode === 'check' ? 'on' : ''}">${modeLabel}</span>
        ${epgInfo.program_now === true ? `<span class="logo-epg-now">지금 프로그램: ${escapeAttr(epgInfo.title || '')}</span>`
        : epgInfo.program_now === false ? '<span class="logo-epg-now off">지금 프로그램 아님(광고 등) — 검사 쉼</span>' : ''}
      </div>
      <div class="logo-grid">
        <label class="rsw"><input type="checkbox" data-lg="enabled" ${lg.enabled ? 'checked' : ''}> 로고 검출 사용</label>
        <label class="rfld"><span>판정 시간</span>
          <input class="rnum" type="number" data-lg="sec" min="1" max="300" step="1" value="${lg.sec ?? 10}"><em>초 안 보이면 장애</em></label>
        <label class="rfld"><span>검출 방식</span><select data-lg="backend">
          <option value="auto" ${lg.backend === 'auto' ? 'selected' : ''}>자동(참조 로고 → YOLO)</option>
          <option value="template" ${lg.backend === 'template' ? 'selected' : ''}>참조 로고만</option>
          <option value="yolo" ${lg.backend === 'yolo' ? 'selected' : ''}>YOLO만</option>
        </select></label>
        <label class="rfld"><span>검사 방식</span><select data-lg="mode">
          ${Object.entries(LOGO_SCHED_LABEL).map(([v, l]) =>
            `<option value="${v}" ${sch.mode === v ? 'selected' : ''}>${l}</option>`).join('')}
        </select></label>
        <label class="rfld"><span>검사 시간대</span>
          <input type="text" data-lg="windows" value="${escapeAttr(wins)}" placeholder="예: 06:00-24:00" aria-label="검사 시간대">
          <em>쉼표로 여러 개</em></label>
        <span class="rfld"><span>요일</span><span class="logo-days">${LOGO_DAYS.map((d, i) =>
          `<label><input type="checkbox" data-lg-day="${i}" ${days.includes(i) ? 'checked' : ''}>${d}</label>`).join('')}</span></span>
        <label class="rfld"><span>시간 밖</span><select data-lg="outside">
          <option value="off" ${sch.outside === 'off' ? 'selected' : ''}>검사 끄기</option>
          <option value="warn" ${sch.outside === 'warn' ? 'selected' : ''}>경고만 띄우기</option>
        </select></label>
        <label class="rfld"><span>로고 자리</span>
          <input type="text" data-lg="region" value="${escapeAttr((lg.region || []).join(', '))}" placeholder="예: 0.8, 0.02, 0.18, 0.12" aria-label="로고 자리">
          <em>x, y, 너비, 높이 (0~1)</em></label>
      </div>
      <div class="logo-ref">
        ${refUrl ? `<img src="${refUrl}" alt="${ch.badge} 참조 로고" class="logo-thumb">` : '<span class="logo-noref">참조 로고 없음 — YOLO만으로 검사합니다</span>'}
        <label class="btn small">이미지 올리기<input type="file" accept="image/*" data-lg-file="${ch.ch}" hidden></label>
        <button class="btn small" data-lg-capture="${ch.ch}" title="지금 화면에서 로고 자리를 잘라 참조 로고로 등록합니다">지금 화면에서 등록</button>
        ${refUrl ? `<button class="btn small danger" data-lg-del="${ch.ch}">참조 로고 지우기</button>` : ''}
        <span class="logo-meas">로고 ${meas.logo_seen ? '보임' : '안 보임'} · 점수 ${meas.logo_score ?? '-'} · 안 보인 시간 ${meas.logo_missing_sec ?? 0}초 · 방식 ${meas.logo_backend || '-'}</span>
      </div>
      <div class="inline" style="margin-top:6px">
        <button class="btn small" data-lg-save="${ch.ch}">저장</button>
        <span class="msg" data-lg-msg="${ch.ch}"></span>
      </div>
    </div>`;
  }).join('');

  box.innerHTML = `
    <h4>로고 검출 <span class="rsum-cap">프로그램 시간에만 검사 — 광고 시간 오알람 방지</span></h4>
    <p class="note">로고는 <b>프로그램이 나갈 때만</b> 화면에 나옵니다. 광고 시간에는 로고가 없어도
      장애가 아니므로, 검사 시간대·로고감지 스위치·EPG(편성표)로 <b>지금 프로그램 중일 때만</b> 검사합니다.
      로고가 정한 시간(기본 10초) 안 보이면 <b>기본 2등급</b> 장애로 잡고, 알림·클립 저장 흐름을 그대로 탑니다.
      1등급으로 올리려면 [장애 기준] 탭에서 등급을 바꾸세요.</p>

    <div class="logo-pm ${pmOn ? 'on' : ''}">
      <b>로고감지 ${pmOn ? '켜짐' : '꺼짐'}</b>
      <span>켜면 프로그램 시간에만 로고를 검사합니다. 광고·정파 시간에는 꺼 두세요.</span>
      <button class="btn small" id="logo-pm-toggle">${pmOn ? '끄기' : '켜기'}</button>
    </div>

    <h4 style="margin-top:16px">EPG(편성표) — 지금 프로그램 중인지 자동으로 판단</h4>
    <p class="note">우선순위: <b>UBC 홈페이지 편성표 자동 가져오기 → XMLTV 파일(epg2xml 등) → 채널별 시간대 수동 설정</b>.
      홈페이지 구조가 바뀌어 못 가져오면 실패 로그를 남기고 아래 단계로 폴백합니다. 지역 방송 자체 편성은
      인터넷 EPG에 없을 수 있으니, 사내 플레이아웃·자동화 편성표가 있으면 그게 가장 정확합니다
      (파일·URL을 아래에 넣어 두면 나중에 연결합니다).</p>
    <div class="epg-srcs">${srcRows || '<p class="note">EPG 소스가 아직 없습니다.</p>'}</div>
    ${epgLog ? `<div class="epg-logs">${epgLog}</div>` : ''}
    <div class="field" style="margin-top:8px">
      <label>UBC 편성표 주소</label>
      <input id="epg-ubc-url" value="${escapeAttr(epg.ubc_url || '')}" placeholder="https://www.ubc.co.kr/onair/tv">
      <div class="note">UBC 홈페이지 TV 편성표 페이지를 주기적으로 가져옵니다. 주소가 바뀌면 여기에 새 주소를 넣으세요.</div>
    </div>
    <div class="field">
      <label>XMLTV 파일 경로 (epg2xml 등으로 받은 xmltv.xml)</label>
      <input id="epg-xmltv" value="${escapeAttr(epg.xmltv_path || '')}" placeholder="예: D:\\epg\\xmltv.xml">
      <div class="note">epg2xml로 네이버 편성표를 받아 xmltv.xml을 만들고, 주기적으로 갱신해 두면 이 파일을 읽습니다.</div>
    </div>
    <div class="field">
      <label>플레이아웃 편성표 (나중에 연결 — 파일 또는 주소, JSON 형식)</label>
      <input id="epg-playout" value="${escapeAttr(epg.playout_path || epg.playout_url || '')}" placeholder="파일 경로 또는 http 주소">
    </div>
    <div class="field">
      <label>가져오기 간격</label>
      <div class="inline"><input class="rnum" type="number" id="epg-refresh-min" min="5" max="240" value="${epg.refresh_minutes ?? 30}"><em>분마다</em></div>
    </div>
    <div class="field">
      <label>채널–EPG 채널 연결 (우리 채널 ↔ EPG 채널 ID)</label>
      <div class="epg-maps">${mapRows}</div>
      <div class="note">비워 두면 기본 UBC 채널(ubc-tv)로 봅니다. XMLTV 채널 ID는 xmltv.xml 안의 &lt;channel id="..."&gt; 값을 쓰세요.</div>
    </div>
    <div class="inline">
      <button class="btn small" id="epg-save">EPG 설정 저장</button>
      <button class="btn small" id="epg-refresh">지금 새로 가져오기</button>
      <span class="msg" id="epg-msg"></span>
    </div>

    <h4 style="margin-top:16px">로고 검출 모델</h4>
    <p class="note">참조 로고가 있으면 그 모양으로 먼저 찾고, 없으면 YOLO 로고 모델로 찾습니다.
      모델이 없어도 참조 로고만으로 동작하고, 둘 다 없으면 로고 검사는 쉽니다(다른 판정은 그대로).</p>
    <div class="logo-model">
      <span>YOLO: ${model ? (model.yolo_installed ? '설치됨' : '미설치(선택 사항)') : '확인 중…'}</span>
      <span>모델 파일: ${model ? (model.model_downloaded ? '받음' : model.model_downloading ? '받는 중…' : '없음') : '-'}</span>
      ${model && model.model_error ? `<em class="err">받기 실패: ${escapeAttr(model.model_error)}</em>` : ''}
      ${model && !model.model_downloaded ? `<button class="btn small" id="logo-model-dl">YOLO 모델 받기 (약 ${model.model_size_mb}MB)</button>` : ''}
    </div>

    <h4 style="margin-top:16px">채널별 로고 설정</h4>
    <div class="logo-rows">${chRows}</div>`;

  const pmBtn = $('#logo-pm-toggle');
  if (pmBtn) pmBtn.onclick = async () => {
    const r = await fetch('/api/logo/program', { method: 'POST',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ on: !pmOn }) });
    if (r.ok) { S.data.logo_program_mode = !pmOn; renderLogoPanel(); fetchState(); }
  };

  const epgSave = $('#epg-save');
  if (epgSave) epgSave.onclick = async () => {
    const mapping = {};
    $$('#panel-logo [data-map-ch]').forEach(inp => {
      const v = inp.value.trim();
      if (v) mapping[inp.dataset.mapCh] = v;
    });
    const playout = $('#epg-playout').value.trim();
    const body = { epg: {
      ubc_url: $('#epg-ubc-url').value.trim(),
      xmltv_path: $('#epg-xmltv').value.trim(),
      playout_path: playout && !/^https?:\/\//i.test(playout) ? playout : '',
      playout_url: /^https?:\/\//i.test(playout) ? playout : '',
      refresh_minutes: +$('#epg-refresh-min').value || 30,
      mapping } };
    const msg = $('#epg-msg');
    const r = await fetch('/api/settings', { method: 'POST',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
    if (r.ok) {
      await renderLogoPanel();
      const m2 = $('#epg-msg');
      if (m2) { m2.className = 'msg'; m2.textContent = '저장했습니다'; }
    }
    else { msg.className = 'msg err'; msg.textContent = (await r.json()).detail || '저장 실패'; }
  };
  const epgRef = $('#epg-refresh');
  if (epgRef) epgRef.onclick = async () => {
    const msg = $('#epg-msg');
    msg.className = 'msg'; msg.textContent = '가져오는 중…';
    const r = await fetch('/api/epg/refresh', { method: 'POST' });
    if (r.ok) {
      await renderLogoPanel(); fetchState();
      const m2 = $('#epg-msg');
      if (m2) { m2.className = 'msg'; m2.textContent = '가져왔습니다'; }
    }
    else { msg.className = 'msg err'; msg.textContent = '가져오기 실패'; }
  };
  const dlBtn = $('#logo-model-dl');
  if (dlBtn) dlBtn.onclick = async () => {
    await fetch('/api/logo/model/download', { method: 'POST' });
    setTimeout(renderLogoPanel, 500);
  };

  $$('#panel-logo [data-lg-save]').forEach(b => b.onclick = async () => {
    const row = b.closest('.logo-row');
    const ch = +row.dataset.ch;
    const msg = $(`[data-lg-msg="${ch}"]`);
    const get = k => row.querySelector(`[data-lg="${k}"]`);
    try {
      const regionText = get('region').value.trim();
      const region = regionText ? regionText.split(',').map(v => +v.trim()) : null;
      if (region && (region.length !== 4 || region.some(v => Number.isNaN(v) || v < 0 || v > 1)))
        throw new Error('로고 자리는 0~1 사이 숫자 4개입니다 (예: 0.8, 0.02, 0.18, 0.12)');
      const days = $$('#panel-logo [data-lg-day]').length
        ? [...row.querySelectorAll('[data-lg-day]:checked')].map(x => +x.dataset.lgDay) : [];
      const body = {
        enabled: get('enabled').checked,
        sec: +get('sec').value || 10,
        backend: get('backend').value,
        region,
        schedule: {
          mode: get('mode').value,
          windows: parseLogoWindows(get('windows').value),
          days,
          outside: get('outside').value,
        },
      };
      const r = await fetch(`/api/channels/${ch}/logo`, { method: 'POST',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify(body) });
      if (!r.ok) throw new Error((await r.json()).detail || '저장 실패');
      msg.className = 'msg'; msg.textContent = '저장했습니다';
      fetchState();
    } catch (e) { msg.className = 'msg err'; msg.textContent = e.message; }
  });
  $$('#panel-logo [data-lg-file]').forEach(inp => inp.onchange = async () => {
    const ch = inp.dataset.lgFile;
    if (!inp.files.length) return;
    const fd = new FormData();
    fd.append('file', inp.files[0]);
    const r = await fetch(`/api/channels/${ch}/logo/reference`, { method: 'POST', body: fd });
    if (r.ok) { renderLogoPanel(); fetchState(); }
    else { const m = $(`[data-lg-msg="${ch}"]`); if (m) { m.className = 'msg err'; m.textContent = (await r.json()).detail || '올리기 실패'; } }
  });
  $$('#panel-logo [data-lg-capture]').forEach(b => b.onclick = async () => {
    const ch = +b.dataset.lgCapture;
    const row = b.closest('.logo-row');
    const regionText = row.querySelector('[data-lg="region"]').value.trim();
    const region = regionText ? regionText.split(',').map(v => +v.trim()) : null;
    const r = await fetch(`/api/channels/${ch}/logo/reference/capture`, { method: 'POST',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ region }) });
    if (r.ok) { renderLogoPanel(); fetchState(); }
    else { const m = $(`[data-lg-msg="${ch}"]`); if (m) { m.className = 'msg err'; m.textContent = (await r.json()).detail || '캡처 실패'; } }
  });
  $$('#panel-logo [data-lg-del]').forEach(b => b.onclick = async () => {
    const ch = +b.dataset.lgDel;
    await fetch(`/api/channels/${ch}/logo/reference`, { method: 'DELETE' });
    renderLogoPanel(); fetchState();
  });
}

function renderSettings() {
  const s = S.settings;
  if (!s) { $('#panel-settings').innerHTML = '<p class="note">설정을 불러오는 중…</p>'; return; }
  const tg = s.telegram;
  const botUser = String(tg.bot_username || '').trim();
  const botLink = botUser ? `https://t.me/${botUser}` : '';
  const tgMode = (S.data && S.data.telegram && S.data.telegram.mode) || '';
  const modeText = tgMode === 'live' ? '실제 발송 중' : tgMode === 'mock' ? '시험 모드 — 실제로 보내지 않습니다' : '꺼짐';
  /* 감시 화면 화질·부하 모드(v1.1.3) — 지금 모드가 맨 위에 보인다 */
  const pvList = (S.previewProfiles && S.previewProfiles.length) ? S.previewProfiles : [
    { key: 'low', label: '저부하 · 권장', short: '480p', fps: 15, desc: '480p · 15fps — 일반 PC, 8채널 상시 감시에 권장' },
    { key: 'medium', label: '보통', short: '720p', fps: 20, desc: '720p · 20fps — 화질과 부하의 균형' },
    { key: 'high', label: '고화질 원본', short: '1080p', fps: 30, desc: '1080p · 30fps — 고성능 PC, 정밀 확인용' }];
  const pvKey = (s.preview && s.preview.profile) || 'low';
  const pvCur = pvList.find(p => p.key === pvKey) || pvList[0];
  const pvNow = `${pvCur.short} · ${pvCur.fps}fps`;
  const pvCards = pvList.map(p => `
      <label class="pv-card${p.key === pvKey ? ' on' : ''}" data-pv="${escapeAttr(p.key)}"
             title="${escapeAttr(p.desc)}">
        <input type="radio" name="pv" value="${escapeAttr(p.key)}"${p.key === pvKey ? ' checked' : ''}>
        <span class="pv-t"><b>${escapeAttr(p.label)}</b><em>${escapeAttr(p.short)} · ${p.fps}fps</em></span>
        <span class="pv-d">${escapeAttr(p.desc)}</span>
      </label>`).join('');
  /* 화면 표시 (v1.1.5) — 레이아웃·PGM/Preview·메뉴·알람 위치·듀얼 모니터 */
  const d = S.display || {};
  const curLayout = layoutKey();
  const layoutList = S.layoutMeta.length
    ? S.layoutMeta
    : LAYOUT_KEYS.map(k => ({ key: k, label: layoutDef(k).label, desc: layoutDef(k).desc,
                              group_label: '', slots: layoutDef(k).tiles.length }));
  const layGroups = [];
  layoutList.forEach(t => {
    const name = t.group_label || '레이아웃';
    let g = layGroups.find(x => x.name === name);
    if (!g) { g = { name, items: [] }; layGroups.push(g); }
    g.items.push(t);
  });
  const chOpts = sel => Array.from({ length: 16 }, (_, i) =>
    `<option value="${i + 1}"${sel === i + 1 ? ' selected' : ''}>CH${i + 1}</option>`).join('');
  $('#panel-settings').innerHTML = `
    <h4>화면 표시 — 레이아웃·메뉴·알람 위치</h4>
    <p class="note">레이아웃·메뉴·알람창 위치는 바로 저장돼 다음 실행 때도 그대로입니다.
      핵심 정보(채널 상태·장애 알림·클립)만 보이도록 화면은 간결하게 유지합니다.</p>
    <div class="field"><label>멀티뷰어 레이아웃 <em class="lv-note">${layoutList.length}종</em></label>
      <div class="layout-wrap" id="layout-wrap" role="radiogroup" aria-label="멀티뷰어 레이아웃">
        ${layGroups.map(g => `
        <div class="lv-group">
          <span class="lv-group-t">${escapeAttr(g.name)}</span>
          <div class="lv-grid">
            ${g.items.map(t => `
            <label class="pv-card lv-card${t.key === curLayout ? ' on' : ''}" data-layout="${escapeAttr(t.key)}"
                   title="${escapeAttr(t.desc || '')}">
              <input type="radio" name="layout" value="${escapeAttr(t.key)}"${t.key === curLayout ? ' checked' : ''}>
              ${layoutMini(t)}
              <span class="pv-t"><b>${escapeAttr(t.label)}</b><em>${t.slots || ''}${t.slots ? '채널' : ''}</em></span>
              ${t.desc ? `<span class="pv-d">${escapeAttr(t.desc)}</span>` : ''}
            </label>`).join('')}
          </div>
        </div>`).join('')}
      </div></div>
    <div class="field inline" style="gap:10px">
      <label>PGM 채널 <select id="ds-pgm">${chOpts(+d.pgm_channel || 1)}</select></label>
      <label>Preview 채널 <select id="ds-pvw">${chOpts(+d.pvw_channel || 2)}</select></label>
    </div>
    <div class="field"><label>메뉴 위치</label>
      <div class="inline">
        <label style="font-size:12px"><input type="radio" name="ds-menu" value="top"${d.menu !== 'right' ? ' checked' : ''}> 상단</label>
        <label style="font-size:12px"><input type="radio" name="ds-menu" value="right"${d.menu === 'right' ? ' checked' : ''}> 오른쪽</label>
      </div></div>
    <div class="field"><label>알람창 위치</label>
      <select id="ds-alarm">
        <option value="right"${d.alarm_position === 'right' ? ' selected' : ''}>오른쪽</option>
        <option value="left"${d.alarm_position === 'left' ? ' selected' : ''}>왼쪽</option>
        <option value="top"${d.alarm_position === 'top' ? ' selected' : ''}>위쪽</option>
        <option value="bottom"${d.alarm_position === 'bottom' ? ' selected' : ''}>아래쪽</option>
      </select></div>
    <div class="field"><label style="font-size:12px"><input type="checkbox" id="ds-dual"${d.dual_monitor ? ' checked' : ''}> 듀얼 모니터 — 계통도를 두 번째 창으로 따로 띄우기</label>
      <div class="inline" style="margin-top:6px"><button class="btn small" id="ds-dual-open">계통도 창 지금 열기</button></div></div>
    <div class="inline" style="margin:8px 0 4px"><button class="btn primary" id="ds-save">화면 표시 저장</button><span class="msg" id="ds-msg"></span></div>

    <h4>감시 화면 화질·부하
      <span class="pv-now" id="pv-now">${escapeAttr(pvNow)}</span>
    </h4>
    <p class="note">8채널을 한 화면에 받는 <b>감시 화면</b>의 해상도·초당 프레임입니다.
      원본 영상과 장애 판정 기준은 그대로라서, 화면이 끊기면 <b>저부하</b>로 내리면 됩니다.</p>
    <div class="pv-wrap" id="pv-wrap" role="radiogroup" aria-label="감시 화면 화질·부하 모드">
      ${pvCards}
    </div>
    <div class="inline" style="margin:8px 0 4px">
      <button class="btn primary" id="pv-save">이 모드로 적용</button>
      <span class="msg" id="pv-msg"></span>
    </div>

    <h4>텔레그램 장애 알림
      <span class="tg-mode ${tgMode}">${modeText}</span>
      <button class="btn small tg-open" id="tg-open" title="앱이 보낸 알람 기록과 봇이 받은 메시지를 함께 봅니다">텔레그램 창</button>
    </h4>
    <div class="tg-guide">
      <b>처음 한 번만 하면 됩니다 — 4단계</b>
      <ol>
        <li>텔레그램 앱에서 <b>@BotFather</b>를 검색해 대화를 열고 <code>/newbot</code>를 보냅니다.
          봇 이름을 정하면 <b>Bot Token</b>(예: <code>8123456789:AAH…</code>)이 나옵니다.</li>
        <li>그 토큰을 아래 <b>봇 토큰</b> 칸에 붙여넣습니다.</li>
        <li>방금 만든 내 봇 대화방에 들어가 <code>/start</code> 나 아무 메시지나 <b>한 번</b> 보냅니다.
          ${botLink ? `<a href="${escapeAttr(botLink)}" target="_blank" rel="noopener">@${escapeAttr(botUser)}</a> 방 열기`
                     : '(토큰을 넣고 자동 연결을 누르면 봇 링크가 여기 표시됩니다)'}</li>
        <li><b>[🔍 토큰으로 자동 연결]</b>을 누르면 대화방(chat_id)이 자동으로 채워지고 연결이 끝납니다.</li>
      </ol>
    </div>
    <div class="field"><label>봇 토큰 (Bot Token)</label>
      <input id="tg-token" value="${escapeAttr(tg.bot_token === '***' ? '' : tg.bot_token)}" placeholder="8123456789:AAH…"></div>
    <div class="inline" style="margin-bottom:9px">
      <button class="btn primary" id="tg-discover" title="토큰만으로 봇 확인 + 대화방 찾기 + 저장을 한 번에">🔍 토큰으로 자동 연결</button>
      <span class="msg" id="tg-disc-msg"></span>
    </div>
    <div class="field"><label>Chat ID (자동으로 채워집니다 — 직접 넣어도 됩니다)</label>
      <div class="inline"><input id="tg-chat" value="${escapeAttr(tg.chat_id)}" placeholder="-1001234567890">
        <button class="btn small" id="tg-find">최근 메시지에서 조회</button></div>
      <div class="msg" id="tg-msg"></div>
    </div>
    <div class="field"><label>봇 주소 (QR 코드용 — 텔레그램 봇 초대 링크)</label>
      <input id="tg-bot-url" value="${escapeAttr(tg.bot_url || '')}" placeholder="https://t.me/UBC_master_bot">
      <div class="note">이 주소의 QR 코드가 아래 [QR 코드]에 뜹니다. 봇을 바꾸면 주소도 바꾸세요.
        봇 초대 링크(t.me/…) QR입니다 — 텔레그램 로그인용 QR이 아닙니다.</div></div>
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

    <h4 style="margin-top:18px">QR 코드 — 사내망 접속 · 외부 접속(Tailscale) · 텔레그램 봇</h4>
    <p class="note">사내망 QR을 찍으면 사내망에서 모니터링 화면이 열립니다. Tailscale이 켜져 있으면
      외부 접속 QR이 함께 뜨고, 텔레그램 QR을 찍으면 알림 봇으로 들어갑니다(봇 초대 링크 t.me/… — 로그인용 QR이 아닙니다).</p>
    <div class="qr-pair">
      <div class="qrbox"><img id="qr-img" src="/qr.png" alt="사내망 접속 QR">
        <div><div class="kv">${s.web_url || ''}</div>
        <div class="note" style="margin:6px 0 0">사내망 접속 — 휴대폰·태블릿 브라우저에서 주소 입력 또는 QR 촬영.
          설치 없이 열리며 원격은 읽기 전용입니다. <span id="qr-auto-note"></span></div></div></div>
      <div class="qrbox" id="ts-qrbox"><img id="tsqr-img" alt="Tailscale 외부 접속 QR" style="display:none">
        <div><div class="kv" id="ts-url">Tailscale 확인 중…</div>
        <div class="note" style="margin:6px 0 0" id="ts-note">외부 접속(Tailscale) — 이 PC와 폰에 Tailscale을 켜 두면
          주소가 바뀌지 않는 고정 주소로 어디서든 열립니다. 내 계정에 등록된 기기만 들어올 수 있습니다.</div></div></div>
      <div class="qrbox"><img id="botqr-img" src="/api/telegram/qr" alt="텔레그램 봇 QR">
        <div><div class="kv"><a href="${escapeAttr(tg.bot_url || '')}" target="_blank" rel="noopener">${escapeAttr(tg.bot_url || '')}</a></div>
        <div class="note" style="margin:6px 0 0">텔레그램 알림 봇 — QR을 찍거나 주소를 눌러 봇으로 들어가 [시작]을 누르면 알림을 받을 수 있습니다.</div></div></div>
    </div>
    <!-- v1.2.0 — 다른 지역·외부에서 보는 방법(회사 VPN) -->
    <div class="note vpn-note" id="vpn-note" style="margin-top:10px;border-left:3px solid #2f89a8;padding:8px 10px;background:#0b1720;border-radius:4px">
      <b style="color:#cfe9f7">다른 지역·외부에서 보기 (회사 VPN)</b><br>
      ① 외부에 있는 폰·노트북에서 <b>회사 VPN을 먼저 연결</b>합니다.<br>
      ② 그 상태에서 위 사내망 주소 <b style="font-family:var(--mono)">${escapeAttr(s.web_url || 'http://<이 PC의 사내 IP>:8080')}</b> 를 브라우저에 그대로 칩니다.<br>
      ③ <b>안 열리면</b> 이 PC의 Windows 방화벽에서 <b>8080 포트</b>가 허용됐는지 확인합니다(제어판 → Windows Defender 방화벽 → 고급 설정 → 인바운드 규칙 → 새 규칙 → 포트 8080).<br>
      <span style="color:#8fa4b6">사내망 밖에서 VPN 없이 열려면 공유기 포트포워딩·외부 터널이 필요한데, 방송국 사내망은 보안상 막혀 있는 경우가 대부분입니다. 회선이 좁으면 상단 <b>[절약 모드]</b>를 쓰세요 — 원본 영상 대신 가벼운 프리뷰만 받아 대역폭을 크게 줄입니다.</span>
    </div>
    <div class="field" style="margin-top:8px"><label>사내 접속 주소 직접 입력 (비워 두면 이 PC의 사내 IP로 자동 생성)</label>
      <div class="inline"><input id="web-internal-url" value="${escapeAttr((s.web || {}).internal_url || '')}" placeholder="예: http://192.168.1.50:8080">
        <button class="btn small" id="web-url-save">주소 저장</button></div>
      <div class="msg" id="web-url-msg">아직 주소를 모르면 비워 두세요 — 설치 후 프로그램이 실행 중인 PC의 사내 IP로 자동 만듭니다.</div></div>

    <h4 style="margin-top:18px">운영</h4>
    <div class="note">버전 ${S.data?.version || ''} · 클립 보관 ${s.retention_days}일 · 상태 갱신 1초 · 영상 WebSocket 8채널 다중화</div>
    <div class="inline"><button class="btn small" id="open-report">오늘 일일 리포트</button>
      <button class="btn small" id="open-input">입력 구성(DeckLink)</button></div>`;
  $('#qr-img').src = '/qr.png?t=' + Date.now();
  $('#botqr-img').src = '/api/telegram/qr?t=' + Date.now();
  // 사내 접속 주소가 자동 생성인지 직접 입력인지 표시한다
  fetch('/api/qr', { cache: 'no-store' }).then(r => r.json()).then(j => {
    const n = $('#qr-auto-note');
    if (n) n.textContent = j.auto ? '이 PC의 사내 IP로 자동 생성된 주소입니다.'
                                  : '직접 입력한 주소입니다.';
    // v1.2.1 — Tailscale이 켜져 있으면 전용 QR을, 꺼져 있으면 안내만 띄운다.
    const ts = j.tailscale || {};
    const img = $('#tsqr-img'), urlEl = $('#ts-url'), noteEl = $('#ts-note');
    if (img && urlEl && noteEl) {
      if (ts.on && ts.url) {
        img.src = '/api/tailscale/qr?t=' + Date.now();
        img.style.display = '';
        urlEl.textContent = ts.url;
        noteEl.textContent = '외부 접속(Tailscale 켜짐) — 폰에도 Tailscale을 켜고 이 QR을 찍으면 '
          + '어디서든 열립니다. 주소가 바뀌지 않고, 내 계정에 등록된 기기만 들어올 수 있습니다.';
      } else {
        img.style.display = 'none';
        urlEl.textContent = 'Tailscale 꺼짐';
        noteEl.textContent = '외부 접속(Tailscale) — 이 PC에서 Tailscale을 켜면 여기에 전용 QR이 자동으로 뜹니다. '
          + '폰에도 같은 계정으로 Tailscale을 켜 두세요.';
      }
    }
  }).catch(() => { });
  const webSave = $('#web-url-save');
  if (webSave) webSave.onclick = async () => {
    const m = $('#web-url-msg');
    m.className = 'msg'; m.textContent = '저장 중…';
    const r = await fetch('/api/settings', { method: 'POST',
      headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ web: { internal_url: $('#web-internal-url').value.trim() } }) });
    if (r.ok) {
      m.className = 'msg ok'; m.textContent = '저장했습니다 — QR 코드도 새 주소로 바뀌었습니다.';
      await loadSettings(); renderSettings();
    } else {
      m.className = 'msg err';
      m.textContent = (await r.json().catch(() => ({}))).detail || '저장하지 못했습니다.';
    }
  };

  /* 화면 표시 저장 (v1.1.5) */
  $$('#layout-wrap .pv-card').forEach(el => el.onclick = () => {
    $$('#layout-wrap .pv-card').forEach(o => o.classList.toggle('on', o === el));
  });
  const dsSave = $('#ds-save');
  if (dsSave) dsSave.onclick = async () => {
    const m = $('#ds-msg');
    const sel = $('#layout-wrap input[name="layout"]:checked');
    const menuSel = document.querySelector('input[name="ds-menu"]:checked');
    const patch = {
      layout: sel ? sel.value : layoutKey(),
      pgm_channel: +($('#ds-pgm').value || 1),
      pvw_channel: +($('#ds-pvw').value || 2),
      menu: menuSel ? menuSel.value : 'top',
      alarm_position: $('#ds-alarm').value || 'right',
      dual_monitor: $('#ds-dual').checked,
    };
    m.className = 'msg'; m.textContent = '저장 중…';
    try {
      const r = await fetch('/api/settings', {
        method: 'POST', headers: { 'Content-Type': 'application/json' },
        body: JSON.stringify({ display: patch }),
      });
      const j = await r.json().catch(() => ({}));
      if (!r.ok) throw new Error(j.detail || ('HTTP ' + r.status));
      await loadSettings();
      chanSig = '';                    // 레이아웃·PGM이 바뀌면 타일을 다시 만든다
      render();
      m.className = 'msg ok'; m.textContent = '저장됨 — 다음 실행 때도 그대로입니다.';
    } catch (e) {
      m.className = 'msg err'; m.textContent = '저장하지 못했습니다 — ' + (e.message || e);
    }
  };
  const dsDualOpen = $('#ds-dual-open');
  if (dsDualOpen) dsDualOpen.onclick = openDiagramWindow;

  const openTg = $('#tg-open');
  if (openTg) openTg.onclick = openTelegram;
  const pvSave = $('#pv-save');
  if (pvSave) {
    $$('#pv-wrap .pv-card').forEach(el => el.onclick = () => {
      $$('#pv-wrap .pv-card').forEach(o => o.classList.toggle('on', o === el));
    });
    pvSave.onclick = async () => {
      const sel = $('#pv-wrap input[name="pv"]:checked');
      const key = sel ? sel.value : pvKey;
      const m = $('#pv-msg');
      m.className = 'msg'; m.textContent = '적용 중…';
      try {
        const r = await fetch('/api/settings', {
          method: 'POST', headers: { 'Content-Type': 'application/json' },
          body: JSON.stringify({ preview: { profile: key } }),
        });
        const j = await r.json().catch(() => ({}));
        if (!r.ok) {
          m.className = 'msg err';
          m.textContent = j.detail || '적용하지 못했습니다.';
          return;
        }
        await loadSettings();
        renderSettings();
        const mm = $('#pv-msg');
        if (mm) {
          const n = ((j.preview && j.preview.applied) || []).length;
          mm.className = 'msg ok';
          mm.textContent = `적용했습니다 — 실행 중인 ${n}개 채널에 바로 반영.`;
        }
      } catch (e) {
        m.className = 'msg err'; m.textContent = '요청 실패 — 서버 연결을 확인하세요.';
      }
    };
  }
  const disc = $('#tg-discover');
  if (disc) disc.onclick = discoverTelegram;

  $('#tg-save').onclick = async () => {
    const body = { telegram: {
      bot_token: $('#tg-token').value.trim(),
      bot_url: $('#tg-bot-url').value.trim(),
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
  return String(s == null ? '' : s)
    .replace(/&/g, '&amp;').replace(/"/g, '&quot;')
    .replace(/</g, '&lt;').replace(/>/g, '&gt;');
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
      <div class="in-line">
        <input data-in-path="${ch.ch}" value="${escapeAttr(p.path)}" placeholder="예: D:\\SDI_samples\\ch1.mp4 또는 /Users/me/video/ch1.mp4">
        <button class="btn small" data-in-pick="${ch.ch}" title="이 PC에서 영상 파일을 찾아 경로를 채웁니다">파일 찾기</button>
      </div>
      <span class="in-hint">로컬 영상 파일 경로(MP4/MOV/MKV/TS). 없는 파일은 적용되지 않습니다. 여러 채널에 한꺼번에 넣으려면 위의 <b>로컬 파일 일괄 넣기</b>를 쓰세요.</span></div>`;
  }
  if (p.kind === 'url') {
    return `<div class="in-fields">
      <div class="in-line">
        <input data-in-url="${ch.ch}" value="${escapeAttr(p.url)}" placeholder="https://www.youtube.com/watch?v=… · https://…/live.m3u8 · rtsp://…">
        <button class="btn small" data-preset-pick="${ch.ch}" title="저장해 둔 주소 목록에서 골라 바로 넣습니다">저장 목록</button>
      </div>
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
  const allChs = S.data.channels.map(c => c.ch);
  const sel = new Set(S.pick.channels.filter(n => allChs.includes(n)));
  S.pick.channels = Array.from(sel);
  const pickNames = (S.pick.paths || []).map(p => p.split(/[\\/]/).pop());
  const pickList = S.pick.paths.length
    ? `<b>${S.pick.paths.length}개 선택</b> · ` + pickNames.slice(0, 8).map(n => `<em>${escapeAttr(n)}</em>`).join(' · ')
      + (pickNames.length > 8 ? ` 외 ${pickNames.length - 8}개` : '')
    : '<em>아직 고른 파일이 없습니다. [파일 찾기(여러 개)]로 고르면 여기에 표시됩니다.</em>';
  p.innerHTML = `<h4>입력 선택 — 채널마다 종류를 고르고 [적용]</h4>
    <div class="bulk" style="margin-top:0">
      <button class="btn small primary" id="in-add-extra">+ 보조 소스 추가 (CH9~)</button>
      <span class="msg" style="flex:1 1 auto">SDI 8채널은 그대로 두고 유튜브·RTMP·RTSP·HLS·로컬 파일을 덧붙입니다.</span>
    </div>
    <p class="note">입력 종류는 <b>테스트 영상 · 로컬 파일 · 유튜브·스트림 URL · SDI 보드</b> 네 가지입니다.
      종류를 고르면 그에 맞는 칸만 나오고, <b>[적용]을 눌러야 실제로 바뀝니다</b>(고르기만 하면 그대로).
      ${ready ? '' : '<b>SDI 보드는 지금 감지되지 않아 선택할 수 없습니다</b>(코드는 그대로 두고 비활성만).'}</p>
    <div class="pick-box" id="in-pick-box">
      <div class="pb-head"><b>로컬 파일 일괄 넣기 (테스트)</b>
        <button class="btn small" id="in-pick-many" title="이 PC의 파일 선택 창을 열어 여러 영상을 한 번에 고릅니다">파일 찾기(여러 개)</button>
        <span class="msg" id="in-pick-msg"></span></div>
      <div class="chk-list" id="in-chk">
        <button class="btn small" id="in-chk-all">전체 선택</button>
        <button class="btn small" id="in-chk-none">선택 해제</button>
        ${allChs.map(n => `<label class="${sel.has(n) ? 'on' : ''}"><input type="checkbox" data-bulk-ch="${n}" ${sel.has(n) ? 'checked' : ''}>CH${n}</label>`).join('')}
      </div>
      <div class="inline" style="margin-bottom:4px">
        <select id="in-bulk-mode" aria-label="일괄 넣기 방식">
          <option value="map" ${S.pick.mode !== 'same' ? 'selected' : ''}>순서대로 — 첫 파일부터 차례로</option>
          <option value="same" ${S.pick.mode === 'same' ? 'selected' : ''}>동일 소스 — 첫 파일을 모두에</option>
        </select>
      </div>
      <div class="inline">
        <button class="btn small primary" id="in-bulk-apply">선택 채널에 일괄 적용</button>
      </div>
      <div class="pick-file-name" id="in-pick-list">${pickList}</div>
    </div>
    <div class="field"><label>FFmpeg 경로 (SDI 보드용 · 비우면 앱에 들어 있는 FFmpeg 사용)</label>
      <div class="inline"><input id="in-ffmpeg" value="${escapeAttr(S.settings?.decklink?.ffmpeg_path || '')}"
        placeholder="SDI 보드는 DeckLink 지원 ffmpeg 경로 (예: /opt/homebrew/bin/ffmpeg)">
        <button class="btn small" id="in-scan">장치 검색</button></div>
      <div class="msg${dl.error ? ' err' : ''}" id="in-status">${dl.error ? escapeAttr(dl.error)
        : (dl.devices ? 'SDI 보드 장치 ' + dl.devices.length + '개' : '장치 검색을 눌러 SDI 보드를 찾으세요')}</div>
      <div class="msg" id="in-ffmpeg-note">영상 파일·유튜브·RTMP는 앱에 들어 있는 FFmpeg로 바로 돌아갑니다 — 따로 설치하지 않아도 됩니다. SDI 보드만 DeckLink 지원 FFmpeg가 필요합니다.</div>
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

  // 지금 쓰는 FFmpeg가 어디서 왔는지(v1.1.1) — 앱 내장 / PATH / 설정 경로를 화면에 그대로.
  (async () => {
    try {
      const f = await (await fetch('/api/system/ffmpeg', { cache: 'no-store' })).json();
      const el = $('#in-ffmpeg-note');
      if (!el) return;
      if (f.path) {
        const ver = String(f.version || '').replace(/\s*Copyright.*$/, '');
        const gpu = (f.gpu && f.gpu.label) ? ` · 가속: ${f.gpu.label}` : '';
        el.className = 'msg ok';
        el.textContent = `지금 쓰는 FFmpeg: ${f.source}` + (ver ? ` · ${ver}` : '') + gpu
          + ' — 영상 파일·유튜브·RTMP는 이 FFmpeg로 바로 돌아갑니다.'
          + (f.bundled ? ' SDI 보드만 DeckLink 지원 FFmpeg 경로를 지정하세요.'
                       : ' SDI 보드는 DeckLink 지원 FFmpeg인지 위 경로·[장치 검색]으로 확인하세요.');
      } else {
        el.className = 'msg err';
        el.textContent = 'FFmpeg를 찾지 못했습니다 — 위 칸에 ffmpeg 경로를 지정하세요.';
      }
    } catch (e) { /* 안내만 생략하고 기능은 그대로 */ }
  })();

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
  // v1.1.17 — 저장 주소 목록에서 골라 이 채널에 바로 넣는다
  $$('#panel-input [data-preset-pick]').forEach(b => b.onclick = () => openPresetDlg(+b.dataset.presetPick));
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
  $$('#panel-input [data-in-pick]').forEach(b => b.onclick = () => pickForChannel(+b.dataset.inPick));
  const pickMany = $('#in-pick-many');
  if (pickMany) pickMany.onclick = bulkPickFiles;
  const chkAll = $('#in-chk-all');
  if (chkAll) chkAll.onclick = () => {
    S.pick.channels = (S.data?.channels || []).map(c => c.ch);
    renderInputPanel();
  };
  const chkNone = $('#in-chk-none');
  if (chkNone) chkNone.onclick = () => { S.pick.channels = []; renderInputPanel(); };
  $$('#in-chk [data-bulk-ch]').forEach(inp => inp.onchange = () => {
    const n = +inp.dataset.bulkCh;
    const set = new Set(S.pick.channels);
    if (inp.checked) set.add(n); else set.delete(n);
    S.pick.channels = Array.from(set).sort((a, b) => a - b);
    const lab = inp.closest('label');
    if (lab) lab.classList.toggle('on', inp.checked);
  });
  const bulkMode = $('#in-bulk-mode');
  if (bulkMode) bulkMode.onchange = () => { S.pick.mode = bulkMode.value; };
  const bulkApply = $('#in-bulk-apply');
  if (bulkApply) bulkApply.onclick = bulkApplyFiles;
  $('#in-all-sample').onclick = () => bulkInput({ mode: 'file' });
  $('#in-all-board').onclick = () => bulkBoard();
  $('#in-apply-all').onclick = () => bulkPending();
  $('#in-url-go').onclick = () => quickSource();
}

/* ---------------- 인터넷 주소 연결 확인 (v1.1.16) --------------
   주소를 넣은 직후 "왜 무신호인지"를 바로 보여 준다. 실제 재생은 채널이 따로 하고,
   여기서는 앱 내장 FFmpeg로 첫 프레임을 받아 보기만 한다. */
function looksRemoteUrl(v) {
  return /^(https?|rtsp|rtmps?|udp|srt|rtp):\/\//i.test(String(v || '').trim());
}
function looksDirectStream(v) {   // 페이지(유튜브)가 아니라 그대로 재생하는 주소인지
  const s = String(v || '').trim();
  if (!looksRemoteUrl(s)) return false;
  if (/^(rtsp|rtmp|rtmps|udp|srt|rtp):/i.test(s)) return true;
  return /\.(mp4|mov|mkv|ts|m4v|avi|webm|flv|mpd|m3u8|m3u)([?#]|$)/i.test(s);
}
async function probeSourceMessage(raw, msgEl, prefix) {
  if (!msgEl) return null;
  msgEl.className = 'msg';
  msgEl.textContent = (prefix ? prefix + ' · ' : '') + '연결 확인 중… (주소가 실제로 재생되는지)';
  try {
    const r = await fetch('/api/system/probe-url', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ url: raw }),
    });
    const j = await r.json().catch(() => ({}));
    if (j.ok) {
      msgEl.className = 'msg ok';
      msgEl.textContent = (prefix ? prefix + ' · ' : '') + '연결 확인 — 영상을 받을 수 있습니다.';
    } else {
      msgEl.className = 'msg err';
      msgEl.textContent = (prefix ? prefix + ' · ' : '') + '무신호 원인: '
        + (j.hint || j.detail || '주소를 열지 못했습니다');
    }
    return j;
  } catch (e) {
    msgEl.className = 'msg err';
    msgEl.textContent = (prefix ? prefix + ' · ' : '') + '연결 확인을 하지 못했습니다(서버 응답 없음)';
    return null;
  }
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
  // v1.1.16 — URL이면 실제로 열리는지 확인해 "무신호" 이유를 바로 보여 준다.
  if (p.kind === 'url' && looksDirectStream(p.url)) {
    await probeSourceMessage(p.url, msg(), `CH${ch} 적용됨`);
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
  // v1.1.16 — 그대로 재생하는 스트림 주소면 실제로 열리는지 바로 확인해 이유를 보여 준다.
  if (j.ok !== false && looksDirectStream(v)) {
    await probeSourceMessage(v, $('#in-url-msg'), 'CH' + (ch === 'all' ? '1~8' : ch));
  }
}

/* ---------------- 파일 찾기 · 일괄 넣기 (v1.1.0) --------------
   [파일 찾기]는 조정실 PC의 OS 파일 선택 창을 서버에 띄우게 한다(/api/system/pick-file).
   고른 경로는 채널의 ‘미적용’ 칸에만 넣고, 실제 반영은 [적용] 또는 [선택 채널에 일괄 적용]에서
   한다 — 찾기만으로 감시 소스가 바뀌지 않게 유지한다. */

function showPickMsg(text, ok) {
  const m = $('#in-pick-msg');
  if (!m) return;
  m.className = 'msg' + (ok ? ' ok' : ' err');
  m.textContent = text || '';
}

async function pickFileDialog(opt) {
  const o = opt || {};
  try {
    const r = await fetch('/api/system/pick-file', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ multiple: o.multiple !== false, title: o.title || '',
        kinds: o.kinds || ['video'] }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) return { ok: false, canceled: false, paths: [],
      error: j.detail || ('파일 선택 창을 열지 못했습니다 (HTTP ' + r.status + ')') };
    return j;
  } catch (e) {
    return { ok: false, canceled: false, paths: [], error: '요청 실패 — 서버 연결을 확인하세요' };
  }
}

function baseName(p) { return String(p || '').split(/[\\/]/).pop(); }

async function pickForChannel(ch) {
  const msg = $('#in-msg-' + ch);
  if (msg) { msg.className = 'msg'; msg.textContent = '파일 선택 창을 여는 중…'; }
  const res = await pickFileDialog({ multiple: false, title: `CH${ch}에 넣을 영상 파일` });
  if (!res.ok) {
    if (msg) {
      msg.className = 'msg' + (res.canceled ? '' : ' err');
      msg.textContent = res.canceled ? '' : (res.error || '파일을 고르지 못했습니다');
    }
    return;
  }
  S.pending[ch] = Object.assign(pendingOf(ch), { kind: 'file', path: res.path });
  renderInputPanel();
  const m2 = $('#in-msg-' + ch);
  if (m2) {
    m2.className = 'msg ok';
    m2.textContent = `파일: ${baseName(res.path)} — [적용]을 누르세요`;
    if (res.warning) { m2.className = 'msg err'; m2.textContent = res.warning; }
  }
}

async function bulkPickFiles() {
  showPickMsg('파일 선택 창을 여는 중…', true);
  const res = await pickFileDialog({ multiple: true, title: '여러 채널에 넣을 영상 파일 선택' });
  if (!res.ok) {
    showPickMsg(res.canceled ? '' : (res.error || '파일을 고르지 못했습니다'), false);
    return;
  }
  S.pick.paths = res.paths || [];
  if (S.pick.paths.length > 1) S.pick.mode = 'map';
  if (!S.pick.channels.length) {
    const chs = (S.data?.channels || []).map(c => c.ch);
    S.pick.channels = S.pick.paths.length > 1 ? chs.slice(0, S.pick.paths.length) : chs;
  }
  renderInputPanel();
  showPickMsg(`파일 ${res.count || S.pick.paths.length}개 선택됨`
    + (res.method ? ` (${res.method})` : '') + ' — 넣을 채널을 고르고 [선택 채널에 일괄 적용]', true);
  // macOS는 확장자 필터 없이 창을 열어 주므로(v1.1.1) 고른 파일이 영상이 아닐 수 있다.
  if (res.warning) showPickMsg(res.warning, false);
}

async function bulkApplyFiles() {
  const chs = (S.pick.channels || []).slice().sort((a, b) => a - b);
  if (!S.pick.paths.length) { showPickMsg('먼저 [파일 찾기(여러 개)]로 파일을 고르세요.', false); return; }
  if (!chs.length) { showPickMsg('파일을 넣을 채널을 먼저 고르세요(전체 선택 또는 CH1~).', false); return; }
  const mode = S.pick.mode === 'same' ? 'same' : 'map';
  if (mode === 'map' && S.pick.paths.length < chs.length) {
    showPickMsg(`파일 ${S.pick.paths.length}개로는 채널 ${chs.length}개를 채울 수 없습니다 — 파일을 더 고르거나 [동일 소스]를 쓰세요.`, false);
    return;
  }
  showPickMsg('일괄 적용 중…', true);
  try {
    const r = await fetch('/api/input/bulk-file', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ channels: chs, paths: S.pick.paths, mode }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { showPickMsg(j.detail || '일괄 적용 실패', false); return; }
    const map = (j.mapping || []).map(m => `CH${m.ch}=${baseName(m.path)}`).slice(0, 8).join(', ');
    const s = j.summary || {};
    const errs = (j.errors || []).slice(0, 2).map(e =>
      typeof e === 'string' ? e : `CH${e.ch}: ${e.error}`).join(' / ');
    const text = `성공 ${s.ok || 0}건${s.fail ? ` · 실패 ${s.fail}건` : ''}`
      + (map ? ` — ${map}` : '') + (errs ? ` (${errs})` : '');
    await refreshState();
    showPickMsg(text, j.ok);
  } catch (e) {
    showPickMsg('요청 실패 — 서버 연결을 확인하세요', false);
  }
}

/* ---------------- 모달: 클립 재생 / 채널 확대 + 실시간 오디오 ----------------
   확대 모달의 영상은 기존 /ws/video 흐름을 그대로 받아 canvas에 그린다(연결 추가 없음).
   소리는 /ws/audio/{ch}로 48kHz·16bit·스테레오 PCM을 받아 AudioBuffer로 이어 붙인다. */
const Z = {
  ch: null, on: false, ws: null, ctx: null, gain: null,
  next: 0, rate: 48000, vol: 0.8, bytes: 0, seq: 0, dataTimer: 0, err: '',
  h5: false,          // v1.1.17 — 소리를 <video>에서 바로 듣고 있는가
};

function addCanvas(ch, cv) {
  const list = canvases[ch] = canvases[ch] || [];
  if (cv && !list.includes(cv)) list.push(cv);
  if (typeof dgWatchCanvas === 'function') dgWatchCanvas(cv);
}
function removeCanvas(ch, cv) {
  const list = canvases[ch];
  if (!list) return;
  const i = list.indexOf(cv);
  if (i >= 0) list.splice(i, 1);
  if (typeof dgVisObserver !== 'undefined' && dgVisObserver) {
    try { dgVisObserver.unobserve(cv); } catch (e) { }
  }
  if (typeof dgVisMap !== 'undefined') dgVisMap.delete(cv);
}
function setAudioState(text, cls) {
  const el = $('#audio-state');
  if (!el || el.textContent === text && !cls) return;
  el.textContent = text;
  el.className = 'audio-state' + (cls ? ' ' + cls : '');
}
function audioChannel() {
  return (S.data?.channels || []).find(c => c.ch === Z.ch) || null;
}
function audioUI() {
  const b = $('#audio-toggle');
  if (!b) return;
  const ch = audioChannel();
  b.textContent = Z.on ? '소리 끄기' : '소리 켜기';
  b.classList.toggle('on', Z.on);
  b.setAttribute('aria-pressed', Z.on ? 'true' : 'false');
  // 켜진 상태에서는 소리가 없어도 끌 수 있게 버튼을 살려 둔다.
  // v1.1.17 — <video>로 직접 재생하는 채널은 서버 상태와 무관하게 소리를 켤 수 있다.
  const hvReady = !!(Z.ch && typeof HV !== 'undefined' && HV.plan[Z.ch]
    && HV.plan[Z.ch].mode === 'video');
  b.disabled = !Z.ch || (!Z.on && !!ch && !ch.audio_available && !hvReady);
}
function syncAudioVolume(fromInput) {
  const input = $('#audio-vol'), label = $('#audio-vol-tx');
  let percent = Math.round((Number.isFinite(Z.vol) ? Z.vol : 0.8) * 100);
  if (fromInput && input) percent = Number(input.value);
  else if (!fromInput) {
    try {
      const saved = localStorage.getItem('sdi.vol');
      if (saved != null && saved !== '') percent = Number(saved);
      else if (input) percent = Number(input.value);
    } catch (e) { if (input) percent = Number(input.value); }
  }
  if (!Number.isFinite(percent)) percent = 80;
  percent = Math.max(0, Math.min(100, Math.round(percent)));
  Z.vol = percent / 100;
  if (input) input.value = String(percent);
  if (label) label.textContent = percent + '%';
  if (Z.gain && Z.gain.gain) {
    try {
      if (Z.ctx && typeof Z.gain.gain.setTargetAtTime === 'function') {
        Z.gain.gain.setTargetAtTime(Z.vol, Z.ctx.currentTime, 0.02);
      } else Z.gain.gain.value = Z.vol;
    } catch (e) { try { Z.gain.gain.value = Z.vol; } catch (_) { } }
  }
  // v1.1.17 — <video>로 듣는 중이면 그 요소의 볼륨을 바로 바꾼다.
  const hv = (typeof zoomVideo === 'function') ? zoomVideo() : null;
  if (hv) { try { hv.volume = Z.vol; } catch (e) { } }
  if (fromInput) {
    try { localStorage.setItem('sdi.vol', String(percent)); } catch (e) { }
  }
  return percent;
}
function toggleAudio() {
  if (Z.on) audioStop(false);
  else void audioStart();
}
function audioFail(message, seq) {
  if (seq != null && seq !== Z.seq) return;
  audioStop(true);
  Z.err = message;
  setAudioState(message, 'err');
  audioUI();
}
async function audioStart() {
  if (!Z.ch) return;
  // v1.1.17 — 확대 화면이 <video>로 직접 재생 중이면 그 요소의 음소거만 풀어 준다.
  //   같은 스트림에서 나온 소리라 **립싱크가 정확히 맞고**, PCM 변환도 필요 없다.
  if (typeof startVideoAudio === 'function' && startVideoAudio()) return;
  const ch = audioChannel();
  if (ch && !ch.audio_available) {
    audioFail('이 채널은 소리가 없습니다');
    return;
  }
  audioStop(true);
  Z.err = '';
  const seq = ++Z.seq;
  const AC = window.AudioContext || window.webkitAudioContext;
  if (!AC) { audioFail('이 브라우저는 소리 재생을 지원하지 않습니다', seq); return; }
  let ctx;
  try {
    try { ctx = new AC({ sampleRate: 48000 }); } catch (e) { ctx = new AC(); }
  } catch (e) {
    audioFail('소리 재생을 시작하지 못했습니다 — [소리 켜기]를 다시 눌러 보세요', seq);
    return;
  }
  Z.ctx = ctx;
  // 자동재생 정책: 사용자가 버튼을 누른 이 순간에 resume을 걸어야 소리가 난다.
  // resume이 멈춰 있어도 화면이 먹통처럼 보이지 않게 짧게만 기다린다.
  try {
    const resumed = ctx.resume ? ctx.resume() : null;
    if (resumed && typeof resumed.then === 'function') {
      await Promise.race([
        resumed,
        new Promise(resolve => setTimeout(resolve, 1500)),
      ]);
    }
  } catch (e) { /* 아래 state 검사에서 실패로 표시한다 */ }
  if (seq !== Z.seq || Z.ctx !== ctx) return;   // 기다리는 동안 껐거나 채널이 바뀜
  if (ctx.state !== 'running') {
    audioFail('브라우저가 소리 재생을 막았습니다 — [소리 켜기]를 다시 눌러 보세요', seq);
    return;
  }
  try {
    Z.rate = ctx.sampleRate || 48000;
    Z.gain = ctx.createGain();
    Z.gain.gain.value = Z.vol;
    Z.gain.connect(ctx.destination);
  } catch (e) {
    audioFail('소리 재생을 시작하지 못했습니다 — [소리 켜기]를 다시 눌러 보세요', seq);
    return;
  }
  Z.next = 0; Z.bytes = 0; Z.on = true;
  audioUI();
  setAudioState('연결 중…');
  const proto = location.protocol === 'https:' ? 'wss' : 'ws';
  let ws;
  try {
    ws = new WebSocket(`${proto}://${location.host}/ws/audio/${Z.ch}`);
  } catch (e) {
    audioFail('소리 연결을 만들지 못했습니다 — 다시 켜 보세요', seq);
    return;
  }
  ws.binaryType = 'arraybuffer';
  Z.ws = ws;
  clearTimeout(Z.dataTimer);
  Z.dataTimer = setTimeout(() => {
    if (seq === Z.seq && Z.on && !Z.bytes) {
      audioFail('소리 데이터가 오지 않습니다 — 채널 소리를 확인하고 다시 켜 보세요', seq);
    }
  }, 3000);
  ws.onmessage = ev => {
    if (seq !== Z.seq || Z.ws !== ws) return;
    if (typeof ev.data === 'string') {
      try {
        const j = JSON.parse(ev.data);
        if (j.type === 'error') {
          audioFail(j.message || '이 채널의 소리를 받을 수 없습니다', seq);
        } else if (j.type === 'info') {
          if (j.available === false) audioFail('이 채널은 소리가 없습니다', seq);
          else if (!Z.bytes) setAudioState('소리 기다리는 중…');
        }
      } catch (e) { }
      return;
    }
    playPCM(ev.data, seq);
  };
  ws.onopen = () => {
    if (seq === Z.seq && Z.ws === ws && Z.on && !Z.bytes) setAudioState('소리 기다리는 중…');
  };
  ws.onclose = () => {
    if (seq === Z.seq && Z.ws === ws && Z.on) {
      audioFail('오디오 연결이 끊겼습니다 — 다시 켜 보세요', seq);
    }
  };
  ws.onerror = () => {
    if (seq === Z.seq && Z.ws === ws && Z.on) {
      audioFail('오디오 연결에 실패했습니다 — 다시 켜 보세요', seq);
    }
  };
  window.__sdiAudioState = () => ({ ch: Z.ch, on: Z.on, bytes: Z.bytes, rate: Z.rate,
                                    ctx: Z.ctx ? Z.ctx.state : '' });
}
function startVideoAudio() {
  const v = (typeof zoomVideo === 'function') ? zoomVideo() : null;
  const info = (typeof HV !== 'undefined' && Z.ch) ? HV.plan[Z.ch] : null;
  if (!v || !info || info.mode !== 'video') return false;
  audioStop(true);
  try {
    v.muted = false;
    v.volume = Math.max(0, Math.min(1, Z.vol));
  } catch (e) { return false; }
  Z.on = true;
  Z.h5 = true;
  Z.seq += 1;
  const p = v.play();
  if (p && typeof p.catch === 'function') p.catch(() => { });
  audioUI();
  setAudioState('재생 중 · 영상 소리(립싱크 일치)');
  return true;
}
function audioStop(silent) {
  Z.seq += 1;                    // 진행 중인 audioStart가 뒤늦게 다시 켜지 못하게
  clearTimeout(Z.dataTimer); Z.dataTimer = 0;
  if (Z.ws) {
    const ws = Z.ws; Z.ws = null;
    try { ws.onclose = null; ws.onerror = null; ws.onmessage = null; ws.close(); } catch (e) { }
  }
  if (Z.ctx) { const ctx = Z.ctx; Z.ctx = null; try { ctx.close(); } catch (e) { } }
  Z.gain = null; Z.next = 0; Z.on = false;
  if (Z.h5) {
    Z.h5 = false;
    const v = $('#zoom-video');
    if (v) { try { v.muted = true; } catch (e) { } }
  }
  if (!silent) Z.err = '';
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
function playPCM(buf, seq) {
  if (seq != null && seq !== Z.seq) return;
  if (!Z.ctx || Z.ctx.state !== 'running' || !Z.gain || !buf) return;
  const byteLength = Number(buf.byteLength) || 0;
  const usable = byteLength - (byteLength % 4);   // 16bit 스테레오 한 프레임=4바이트
  if (usable <= 0) return;
  const view = usable === byteLength ? buf : buf.slice(0, usable);
  const i16 = new Int16Array(view);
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
  const firstData = !Z.bytes;
  Z.bytes += usable;
  if (firstData) { clearTimeout(Z.dataTimer); Z.dataTimer = 0; }
  setAudioState(`재생 중 · ${Math.round(Z.rate / 100) / 10}kHz`);
}

function openClip(rawInc) {
  const inc = incidentView(rawInc);
  safeRun('메뉴 닫기', () => closeDrawer());
  safeRun('확대 화면 소리 끄기', () => audioStop(true));
  safeRun('확대 화면 영상 정리', () => { if (typeof stopZoomVideo === 'function') stopZoomVideo(); });
  if (Z.ch) safeRun('확대 화면 정리', () => removeCanvas(Z.ch, $('#zoom-canvas')));
  Z.ch = null;
  const m = setHidden('#modal', false);
  if (!m) return;
  setHidden('#zoom-stage', true);
  setText('#modal-title', `${inc.badge} ${inc.title} — ${inc.label} ${inc.duration_sec}초`);
  const v = $('#modal-video'), img = $('#modal-img');
  if (img) img.hidden = true;
  if (v) v.hidden = true;
  if (inc.media.clip && v) {
    v.hidden = false;
    v.src = inc.media.clip;
    const played = v.play();
    if (played && typeof played.catch === 'function') played.catch(() => { });
  } else if (inc.media.snapshot && img) {
    img.hidden = false;
    img.src = inc.media.snapshot;
  }
  const meta = $('#modal-meta');
  if (meta) {
    meta.innerHTML =
      `시각 ${escapeAttr(inc.started_at.replace('T', ' ') || '시각 정보 없음')} · ${escapeAttr(inc.grade_text)}<br>
     판정: <b>${escapeAttr(inc.verdict.cause)}</b> / ${escapeAttr(inc.verdict.note)}<br>
     상·하류: ${escapeAttr(inc.verdict.chain)}<br>1차 조치: ${escapeAttr(inc.verdict.action)}<br>
     ${inc.media.graph ? `<a style="color:#7ec9f0" href="${escapeAttr(inc.media.graph)}" target="_blank" rel="noopener">라우드니스 그래프 열기</a>` : ''}`;
  }
}
function openLive(chNo) {
  const ch = (S.data?.channels || []).find(c => c.ch === chNo);
  if (!ch) return;
  safeRun('메뉴 닫기', () => closeDrawer());
  if (Z.ch && Z.ch !== chNo) {
    safeRun('이전 확대 화면 정리', () => removeCanvas(Z.ch, $('#zoom-canvas')));
  }
  Z.ch = chNo;
  Z.err = '';
  safeRun('확대 화면 소리 끄기', () => audioStop(true));
  setHidden('#modal', false);
  setHidden('#zoom-stage', false);
  const v = $('#modal-video');
  if (v) { v.hidden = true; try { v.pause(); } catch (e) { } v.removeAttribute('src'); }
  const img = $('#modal-img');
  if (img) { img.hidden = true; img.removeAttribute('src'); }
  addCanvas(chNo, $('#zoom-canvas'));
  // v1.1.17 — 로컬 파일·HLS면 확대 화면도 <video>로 직접 재생(소리까지 여기서)
  if (typeof startZoomVideo === 'function') void startZoomVideo(chNo);
  audioUI();
  safeRun('확대 화면 표시', renderZoom);
  setAudioState(ch.audio_available ? '소리 꺼짐 — [소리 켜기]' : '이 채널은 소리가 없습니다');
}
function closeModal() {
  // 화면부터 먼저 숨긴다. 소리·캔버스 정리가 실패해도 닫힌 화면이 남지 않게 한다.
  const chNo = Z.ch;
  Z.ch = null;
  Z.err = '';
  setHidden('#modal', true);
  setHidden('#zoom-stage', true);
  safeRun('확대 화면 소리 끄기', () => audioStop(true));
  safeRun('확대 화면 영상 정리', () => { if (typeof stopZoomVideo === 'function') stopZoomVideo(); });
  if (chNo) safeRun('확대 화면 정리', () => removeCanvas(chNo, $('#zoom-canvas')));
  const v = $('#modal-video');
  if (v) { try { v.pause(); } catch (e) { } v.removeAttribute('src'); }
  const img = $('#modal-img');
  if (img) img.removeAttribute('src');
  audioUI();
}
/* ---------------- 보조 소스(CH9~) 추가·삭제 ---------------- */
function syncAddSourceKind() {
  const kindEl = $('#as-kind');
  if (!kindEl) return;
  const isFile = kindEl.value === 'file';
  const btn = $('#as-pick'), hint = $('#as-pick-hint'), input = $('#as-path');
  if (btn) btn.hidden = !isFile;
  if (hint) hint.hidden = !isFile;
  if (input) {
    input.placeholder = isFile
      ? '예: D:\\SDI_samples\\ch1.mp4 · /Users/me/video/ch1.mp4'
      : 'https://www.youtube.com/watch?v=… · rtmp://… · https://…/live.m3u8';
  }
}

async function pickAddSourceFile() {
  const msg = $('#as-msg');
  if (msg) { msg.className = 'msg'; msg.textContent = '파일 선택 창을 여는 중…'; }
  const res = await pickFileDialog({ multiple: false, title: '보조 소스로 붙일 영상 파일' });
  if (!res.ok) {
    if (msg) {
      msg.className = 'msg' + (res.canceled ? '' : ' err');
      msg.textContent = res.canceled ? '' : (res.error || '파일을 고르지 못했습니다');
    }
    return;
  }
  const input = $('#as-path');
  if (input) input.value = res.path;
  if (msg) { msg.className = 'msg ok'; msg.textContent = `${baseName(res.path)} — [추가]를 누르세요`; }
}

function openAddSource() {
  closeDrawer();
  $('#addsrc').hidden = false;
  $('#as-msg').className = 'msg';
  $('#as-msg').textContent = '';
  syncAddSourceKind();
  // v1.1.17 — 저장 주소 목록을 먼저 보여 준다(탭 한 번으로 주소가 들어간다)
  safeRun('저장 주소 목록', () => { void renderPresetChips(); });
  setTimeout(() => { try { $('#as-title').focus(); } catch (e) { } }, 30);
}
function closeAddSource() { setHidden('#addsrc', true); }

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
    // v1.1.16 — 스트림 주소면 실제로 열리는지 확인해 이유를 보여 준다(맥 https 무신호 대응).
    if (kind === 'url' && looksDirectStream(path)) {
      await probeSourceMessage(path, msg, `${j.channel?.badge || 'CH'} 추가됨`);
      setTimeout(closeAddSource, 1600);
      return;
    }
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

/* ---------------- 텔레그램 창 (v1.1.0) --------------
   왼쪽: 이 앱이 실제로 보낸 알람 기록(/api/telegram/history 의 sent)
   오른쪽: 봇이 받은 최근 메시지(getUpdates) — 텔레그램 앱을 열지 않고도 오갔는지 본다. */
const TGW = { timer: 0, busy: false };

const escapeHtml = s => String(s == null ? '' : s)
  .replace(/&/g, '&amp;').replace(/</g, '&lt;').replace(/>/g, '&gt;');

async function discoverTelegram() {
  const m = $('#tg-disc-msg');
  const token = ($('#tg-token')?.value || '').trim();
  if (!token) { m.className = 'msg err'; m.textContent = 'Bot Token을 붙여넣으세요'; return; }
  m.className = 'msg'; m.textContent = '토큰을 확인하고 대화방을 찾는 중…';
  try {
    const r = await fetch('/api/telegram/discover', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ token }),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) { m.className = 'msg err'; m.textContent = j.detail || '연결하지 못했습니다'; return; }
    if (j.ok) {
      const text = j.message || '연결했습니다.';
      await loadSettings();
      renderSettings();
      fetchState();
      const m2 = $('#tg-disc-msg');
      if (m2) { m2.className = 'msg ok'; m2.textContent = text; }
      const c = $('#tg-chat');
      if (c && j.chat) c.value = j.chat.chat_id;
      return;
    }
    m.className = 'msg err';
    if (j.link) {
      m.innerHTML = escapeHtml(j.message || j.error || '봇 방에 메시지를 보낸 뒤 다시 눌러 주세요')
        + ` <a href="${escapeAttr(j.link)}" target="_blank" rel="noopener" style="color:#7ec9f0">`
        + escapeHtml((j.bot && j.bot.username) || j.link) + ' 열기</a>';
    } else {
      m.textContent = j.error || j.message || '토큰을 확인하지 못했습니다';
    }
  } catch (e) {
    m.className = 'msg err';
    m.textContent = '요청 실패 — 서버 연결을 확인하세요';
  }
}

function stopTgTimer() {
  if (TGW.timer) clearInterval(TGW.timer);
  TGW.timer = 0;
}

async function openTelegram() {
  closeDrawer(true);
  $('#tgwin').hidden = false;
  $('#scrim').hidden = false;
  const m = $('#tgwin-msg');
  m.className = 'msg'; m.textContent = '';
  await refreshTelegramWindow();
  stopTgTimer();
  TGW.timer = setInterval(() => { if (!document.hidden) refreshTelegramWindow(); }, 7000);
}

function closeTelegram() {
  setHidden('#tgwin', true);
  if (!S.drawer) setHidden('#scrim', true);
  stopTgTimer();
}

function renderTgBot(j) {
  const bot = j.bot || {};
  const dot = $('#tgb-dot');
  const text = $('#tgwin-bot-text');
  const link = $('#tgwin-bot-link');
  const ok = !!(bot.username && j.configured);
  dot.className = 'tgb-dot' + (ok ? ' ok' : (j.mode === 'mock' ? ' mock' : ''));
  if (bot.username) {
    text.textContent = `내 봇 @${bot.username}`
      + (bot.name && bot.name !== bot.username ? ` (${bot.name})` : '')
      + (j.configured ? ` · 대화방 ${j.settings?.chat_id || ''}` : ' · 대화방 미연결')
      + ` · ${j.mode === 'live' ? '실제 발송 중' : j.mode === 'mock' ? '시험 모드' : '알림 꺼짐'}`;
    link.hidden = false;
    link.href = bot.link || `https://t.me/${bot.username}`;
    link.textContent = '텔레그램에서 열기';
  } else {
    text.textContent = !j.has_token
      ? 'Bot Token을 넣고 [토큰으로 자동 연결]을 하면 봇 대화가 보입니다.'
      : j.configured
        ? `봇이 연결되어 있습니다 · 대화방 ${j.settings?.chat_id || ''} · ${j.mode === 'live' ? '실제 발송 중' : '시험 모드'}`
        : '토큰은 있지만 대화방이 아직 연결되지 않았습니다 — 설정에서 [토큰으로 자동 연결]을 누르세요.';
    link.hidden = true;
  }
}

function renderTgSent(items) {
  const box = $('#tg-sent');
  const n = $('#tg-sent-n');
  if (n) n.textContent = items.length ? `${items.length}건` : '';
  if (!items.length) {
    box.innerHTML = '<div class="empty">아직 보낸 알람이 없습니다.<br>장애가 나면 이곳에 발송 기록(성공·실패·시각)이 남습니다.<br>[테스트 알람 보내기]로 한 번 보내 보세요.</div>';
    return;
  }
  box.innerHTML = items.map(it => {
    const ok = !!it.ok;
    const sub = [it.method, it.mock ? '시험(mock)' : '', it.status ? `HTTP ${it.status}` : '',
      (!ok && it.description) ? it.description : '', it.file ? it.file : '']
      .filter(Boolean).join(' · ');
    return `<div class="bub out${ok ? '' : ' fail'}">
      <div class="bub-top"><b>${escapeHtml(it.kind || '문자')} · ${ok ? '발송' : '실패'}</b>
        <span>${escapeHtml((it.at || '').slice(5))}</span></div>
      <div class="bub-tx">${escapeHtml(it.text || '(내용 없음)')}</div>
      <div class="bub-sub${ok ? '' : ' bad'}">${escapeHtml(sub)}</div>
    </div>`;
  }).join('');
}

function renderTgMessages(items, err) {
  const box = $('#tg-msgs');
  const n = $('#tg-msg-n');
  if (n) n.textContent = items.length ? `${items.length}건` : '';
  if (!items.length) {
    box.innerHTML = `<div class="empty">${escapeHtml(err || '받은 메시지가 없습니다.')}
      ${err ? '' : '봇 대화방에서 <b>/start</b> 나 아무 메시지나 보내면 여기에 나타납니다.'}</div>`;
    return;
  }
  box.innerHTML = items.map(m => `<div class="bub in">
      <div class="bub-top"><b>${escapeHtml(m.name || m.chat_id)}${m.username ? ' @' + escapeHtml(m.username) : ''}</b>
        <span>${escapeHtml((m.at || '').slice(5, 16))}</span></div>
      <div class="bub-tx">${escapeHtml(m.text || '')}</div>
    </div>`).join('');
}

async function refreshTelegramWindow() {
  const msg = $('#tgwin-msg');
  try {
    const r = await fetch('/api/telegram/history?limit=40', { cache: 'no-store' });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) {
      if (msg) { msg.className = 'msg err'; msg.textContent = j.detail || '텔레그램 기록을 볼 수 없습니다'; }
      return;
    }
    renderTgBot(j);
    renderTgSent(j.sent || []);
    renderTgMessages(j.messages || [], j.messages_error || '');
  } catch (e) {
    if (msg) { msg.className = 'msg err'; msg.textContent = '새로 고치지 못했습니다 — 서버 연결 확인'; }
  }
}

async function telegramWindowTest() {
  const msg = $('#tgwin-msg');
  msg.className = 'msg'; msg.textContent = '테스트 알람을 보내는 중…';
  try {
    const r = await fetch('/api/telegram/test', {
      method: 'POST', headers: { 'Content-Type': 'application/json' },
      body: JSON.stringify({ kind: 'text' }),
    });
    const j = await r.json().catch(() => ({}));
    const res = j.result || {};
    msg.className = 'msg' + (res.ok ? ' ok' : ' err');
    msg.textContent = res.ok
      ? `보냈습니다 (${j.mode === 'live' ? '실제 텔레그램' : '시험 모드 — 실제로 보내지 않고 기록만'})`
      : `실패: ${res.error || res.description || '토큰·Chat ID 확인'}`;
    await refreshTelegramWindow();
  } catch (e) {
    msg.className = 'msg err'; msg.textContent = '발송하지 못했습니다 — 서버 연결 확인';
  }
}

/* ---------------- 업데이트 (v1.0.4) ----------------
   서버가 GitHub 릴리즈를 조회하고(/api/update/check), 내려받기 진행률을 알려 주면
   (/api/update/status) 화면이 그대로 보여 준다. 적용은 조정실 PC(로컬)에서만 된다. */
const U = { info: null, status: null, timer: null, checking: false, statusChecking: false };

function updMsg(text, cls) {
  const el = $('#upd-state');
  if (!el) return;
  el.className = 'upd-state' + (cls ? ' ' + cls : '');
  el.textContent = text;
}

async function fetchJsonTimeout(url, options = {}, timeoutMs = 15000) {
  const ctl = typeof AbortController !== 'undefined' ? new AbortController() : null;
  const timer = ctl ? setTimeout(() => ctl.abort(), timeoutMs) : 0;
  try {
    const r = await fetch(url, {
      cache: 'no-store', ...options, ...(ctl ? { signal: ctl.signal } : {}),
    });
    const j = await r.json().catch(() => ({}));
    if (!r.ok) throw new Error(j.detail || j.error || `서버 응답 오류 (HTTP ${r.status})`);
    return j;
  } catch (e) {
    if (e && e.name === 'AbortError') {
      throw new Error(`서버 응답이 늦어 확인을 중단했습니다 (${Math.round(timeoutMs / 1000)}초 시간 초과). 잠시 뒤 다시 눌러 주세요.`);
    }
    if (e instanceof TypeError || /failed to fetch|network/i.test(String(e && e.message || e))) {
      throw new Error('서버에 연결하지 못했습니다. 프로그램이 켜져 있는지와 네트워크 연결을 확인하세요.');
    }
    throw e;
  } finally {
    if (timer) clearTimeout(timer);
  }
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
  setText('#upd-file-path', p);
  // 폴더 열기는 조정실 PC에서만 — 원격 화면은 읽기 전용(서버도 403).
  setHidden('#upd-open', !!S.readOnly);
}

async function openUpdFolder() {
  if (S.readOnly) { updMsg('폴더 열기는 조정실 PC에서만 할 수 있습니다.', 'err'); return; }
  try {
    const j = await fetchJsonTimeout('/api/update/open-folder', { method: 'POST' });
    if (!j.ok) updMsg(j.error || '폴더를 열지 못했습니다.', 'err');
    else if (j.path) setText('#upd-file-path', j.path);
  } catch (e) {
    updMsg('폴더를 열지 못했습니다 — ' + (e.message || '서버 연결을 확인하세요.'), 'err');
  }
}

async function loadUpdateInfo() {
  try {
    const j = await fetchJsonTimeout('/api/update/info');
    setText('#upd-kind', updKindLabel(j.context));
    if (j.context && !j.context.supported && j.context.reason) {
      setText('#upd-sub', j.context.reason);
    }
  } catch (e) {
    // 종류 표시만 실패한 경우다. 실제 버전 확인 결과/실패 이유는 checkUpdate가 보여 준다.
    setText('#upd-kind', '설치 종류 확인 실패');
  }
}

function openUpdate() {
  safeRun('메뉴 닫기', () => closeDrawer());
  const box = setHidden('#upd', false);
  if (!box) return;
  setText('#upd-cur', 'v' + (S.data?.version || ''));
  setHidden('#upd-notes', true);
  setText('#upd-notes', '');
  setHidden('#upd-bar', true);
  setHidden('#upd-apply', true);
  setHidden('#upd-download', true);
  setDisabled('#upd-apply', false);
  setDisabled('#upd-download', false);
  showUpdFile('', false);
  setHidden('#upd-ro', !S.readOnly);
  // 서버 응답을 기다리기 전에 먼저 반응을 보여 준다. 정보/상태 조회가 늦어도
  // 버전 확인은 바로 시작하고, 실패하면 이유를 이 창에 남긴다.
  updMsg('최신 버전을 확인하는 중…');
  void loadUpdateInfo();
  void refreshUpdateStatus();
  if (U.status && ['downloading', 'ready', 'applying'].includes(U.status.state)) {
    renderUpdateStatus(U.status);
  } else {
    void checkUpdate();
  }
}

function closeUpdate() {
  setHidden('#upd', true);
  stopUpdPoll();
}

async function checkUpdate() {
  // 이미 확인 중이어도 눌렀다는 반응은 바로 보여 준다.
  updMsg('최신 버전을 확인하는 중…');
  if (U.checking) {
    updMsg('이미 최신 버전을 확인하는 중입니다. 잠시만 기다려 주세요.');
    return;
  }
  if (U.status && ['downloading', 'ready', 'applying'].includes(U.status.state)) {
    renderUpdateStatus(U.status);
    return;
  }
  U.checking = true;
  // 버튼을 비활성화하면 창을 열자마자 자동 확인이 도는 동안 눌러도 무반응처럼 보인다.
  // 클릭은 받아서 '확인 중'이라고 답하고, 글자로 진행 상태를 보여 준다.
  setDisabled('#upd-check', false);
  setText('#upd-check', '확인 중…');
  const checkBtn = $('#upd-check');
  if (checkBtn) checkBtn.setAttribute('aria-busy', 'true');
  try {
    // 서버의 GitHub 조회 제한은 8초, 화면은 10초에서 반드시 결과를 보여 준다.
    const j = await fetchJsonTimeout('/api/update/check', {}, 10000);
    U.info = j;
    if (U.status && ['downloading', 'ready', 'applying'].includes(U.status.state)) {
      renderUpdateStatus(U.status);
    } else {
      renderUpdateInfo(j);
    }
  } catch (e) {
    updMsg('확인하지 못했습니다 — ' + (e.message || '서버 연결을 확인하세요.'), 'err');
  } finally {
    U.checking = false;
    setDisabled('#upd-check', false);
    setText('#upd-check', '업데이트 확인');
    const checkBtn = $('#upd-check');
    if (checkBtn) checkBtn.setAttribute('aria-busy', 'false');
  }
}

function renderUpdateInfo(raw) {
  const j = incidentObject(raw);
  const current = incidentText(j.current, '', 50);
  const latest = incidentText(j.latest, '', 50);
  setText('#upd-cur', current ? 'v' + current : '');
  if (!j.ok) {
    setHidden('#upd-download', true);
    updMsg('확인하지 못했습니다 — ' + incidentText(j.error, '최신 버전을 확인하지 못했습니다. 네트워크 연결을 확인한 뒤 다시 눌러 주세요.'), 'err');
    return;
  }
  setText('#upd-latest', latest ? 'v' + latest : '');
  setText('#upd-date', incidentText(j.published, '', 50).slice(0, 10));
  const release = $('#upd-release');
  const page = incidentText(j.page, '', 1000);
  if (page && release) release.href = page;
  const notes = $('#upd-notes');
  const notesText = incidentText(j.notes, '', 8000);
  if (notes) {
    notes.hidden = !notesText;
    notes.textContent = notesText;
  }
  if (j.has_update) {
    const a = incidentObject(j.asset);
    const assetName = incidentText(a.name, '', 300);
    const assetUrl = incidentText(a.url, '', 1000);
    const assetSize = Math.max(0, incidentNumber(a.size, 0));
    const size = assetSize ? ` · ${(assetSize / 1048576).toFixed(1)}MB` : '';
    const assetError = incidentText(j.error, '', 500);
    updMsg(`새 버전 v${latest} 이 있습니다.` +
      (assetName ? `\n받을 파일: ${assetName} (${j.install_kind === 'portable' ? '포터블' : (j.install_kind === 'bundle' ? 'macOS' : '설치형')}${size})` : '') +
      (!assetUrl && assetError ? `\n${assetError}` : ''), assetUrl ? 'ok' : 'err');
    setHidden('#upd-download', !assetUrl);
  } else {
    updMsg(`최신 버전입니다 (v${current}).`);
    setHidden('#upd-download', true);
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
  if (U.statusChecking) return;
  U.statusChecking = true;
  try {
    const j = await fetchJsonTimeout('/api/update/status', {}, 5000);
    U.status = incidentObject(j);
    safeRun('업데이트 상태 표시', () => renderUpdateStatus(U.status));
  } catch (e) {
    // 상태 조회 실패는 버전 확인 결과를 덮지 않는다. 다음 주기에 다시 본다.
  } finally {
    U.statusChecking = false;
  }
}

function renderUpdateStatus(raw) {
  const j = incidentObject(raw);
  const bar = $('#upd-bar'), fill = $('#upd-progress'), pct = $('#upd-pct');
  if (!Object.keys(j).length) return;
  if (j.state === 'downloading') {
    if (bar) bar.hidden = false;
    const p = Math.max(0, Math.min(100, incidentNumber(j.progress, 0)));
    if (fill) fill.style.width = p + '%';
    if (pct) pct.textContent = `${p.toFixed(0)}%` + (j.total ? ` · ${incidentText(j.received_text)} / ${incidentText(j.total_text)}` : '');
    updMsg(incidentText(j.message, '내려받는 중…'));
    setHidden('#upd-download', false);
    setDisabled('#upd-download', true);
    startUpdPoll();
  } else if (j.state === 'ready') {
    stopUpdPoll();
    if (bar) bar.hidden = false;
    if (fill) fill.style.width = '100%';
    if (pct) pct.textContent = '100% · ' + incidentText(j.verified, '확인');
    updMsg(incidentText(j.message, '내려받기 완료 — [적용하고 재시작]을 누르세요.'), 'ok');
    showUpdFile(incidentText(j.downloaded, '', 1000), true);
    setHidden('#upd-download', true);
    setDisabled('#upd-download', false);
    setHidden('#upd-apply', false);
  } else if (j.state === 'applying') {
    stopUpdPoll();
    updMsg(incidentText(j.message, '앱을 닫고 새 버전으로 다시 엽니다…'), 'ok');
    showUpdFile(incidentText(j.downloaded, '', 1000), true);
    setDisabled('#upd-apply', true);
  } else if (j.state === 'error') {
    stopUpdPoll();
    if (bar) bar.hidden = true;
    updMsg(incidentText(j.error, incidentText(j.message, '오류가 발생했습니다.')), 'err');
    // 적용이 실패해도 다시 내려받지 않고 받아 둔 파일을 찾아갈 수 있게 경로를 남긴다.
    showUpdFile(incidentText(j.downloaded, '', 1000), true);
    setDisabled('#upd-download', false);
    setHidden('#upd-download', false);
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
    S.issueMeta = j.issue_items || [];
    S.exclFields = j.exclusion_fields || [];
    S.previewProfiles = j.preview_profiles || [];
    S.display = j.display || (S.settings && S.settings.display) || null;   // v1.1.5 화면 표시
    S.layoutMeta = j.layout_templates || [];
    indexLayoutDefs(S.layoutMeta);                    // v1.1.16 — 서버가 준 15종 표로 채운다
    if (S.display && S.display.layout) S.layout = S.display.layout;   // 서버에 저장된 레이아웃이 우선
    fillLayoutSelect();                               // 상단 선택·현재 레이아웃 미니 미리보기
    applyDisplaySettings();
    S.readOnly = !j.local || new URLSearchParams(location.search).get('view') === 'remote';
    const st = j.storage || {};
    STORE.current = st.current || '';
    STORE.meta = `클립 ${st.clips_count ?? 0}개 · 남은 공간 ${st.free_text || '-'}`
      + (st.pointer ? ` · 위치 기억 파일: ${st.pointer}` : '');
    STORE.note = '경로를 바꾸면 바로 적용됩니다(다음 저장부터 새 폴더). 위치는 기억되어 다음 실행에도 유지됩니다.';
    applyRole();
  } catch (e) { }
}
/* ---------------- 화면 표시 설정 적용 (v1.1.5) ----------------
   메뉴 위치(상단/오른쪽)·알람창 위치·메뉴 접기 상태를 body 클래스로 바꾼다.
   설정은 서버 settings.json에 저장돼 다음 실행 때도 유지된다. */
function applyDisplaySettings() {
  const d = S.display || {};
  document.body.classList.toggle('menu-right', d.menu === 'right');
  document.body.classList.toggle('alarm-left', d.alarm_position === 'left');
  document.body.classList.toggle('alarm-top', d.alarm_position === 'top');
  document.body.classList.toggle('alarm-bottom', d.alarm_position === 'bottom');
  try {
    document.body.classList.toggle('menu-collapsed', localStorage.getItem('sdi.menuCollapsed') === '1');
  } catch (e) { }
}
/* 두 번째 창(계통도 전용) URL — 같은 서버·같은 채널 상태를 실시간으로 공유한다 */
function diagramWindowUrl() {
  return `${location.origin}/?view=diagram&dual=1`;
}
function openDiagramWindow() {
  window.open(diagramWindowUrl(), '_blank', 'noopener,width=1280,height=800');
}
function applyRole() {
  $('#ro-pill').hidden = !S.readOnly;
  const bs = $('#btn-settings'); if (bs) bs.hidden = S.readOnly;
  const at = $('#btn-alarm-toggle'); if (at) at.hidden = S.readOnly;
  /* [프로그램 종료]는 조정실 PC 화면에서만 — 사내망 화면은 서버를 끝낼 수 없다 */
  const quit = $('#btn-quit');
  if (quit) quit.hidden = !S.local || S.readOnly;
  const add = $('#btn-add-source');
  if (add) add.hidden = S.readOnly;
  const ed = $('#btn-edit-diagram');
  if (ed) ed.hidden = S.readOnly;
  /* 데모 신호 끊기 — 조정실 PC에서만(서버도 require_control로 막는다) */
  ['#demo-all', '#demo-restore'].forEach(sel => {
    const b = $(sel); if (b) b.hidden = S.readOnly;
  });
  const dmsg = $('#demo-msg');
  if (dmsg && S.readOnly) dmsg.textContent = '';
}

/* 프로그램 종료 — 서버·수신 스레드까지 끝낸다. 실수 방지를 위해 확인을 먼저 받는다.
   앱 창(pywebview)에서는 브라우저 confirm 창이 안 뜨고 조용히 취소될 수 있어,
   확인은 화면 안 창(#quit-confirm)으로 묻는다. 버튼 연결은 핵심 버튼 단계에서 한다. */
let quitting = false;
function quitApp() {
  const box = $('#quit-confirm');
  if (!box) { void doQuit(); return; }
  const err = $('#quit-error');
  if (err) { err.hidden = true; err.textContent = ''; }
  box.hidden = false;
  const yes = $('#quit-yes');
  if (yes) yes.focus();
}
function closeQuitConfirm() {
  if (quitting) return;
  const box = $('#quit-confirm');
  if (box) box.hidden = true;
}
async function doQuit() {
  if (quitting) return;
  quitting = true;
  const btn = $('#btn-quit');
  const yes = $('#quit-yes');
  const cancel = $('#quit-cancel');
  if (btn) { btn.disabled = true; btn.textContent = '종료 중…'; }
  if (yes) { yes.disabled = true; yes.textContent = '종료 중…'; }
  if (cancel) cancel.disabled = true;
  const ctl = typeof AbortController !== 'undefined' ? new AbortController() : null;
  const timer = ctl ? setTimeout(() => ctl.abort(), 5000) : 0;
  try {
    const r = await fetch('/api/shutdown', { method: 'POST', signal: ctl ? ctl.signal : undefined });
    const j = await r.json().catch(() => ({}));
    if (!r.ok || !j.ok) throw new Error(j.detail || ('HTTP ' + r.status));
    const box = $('#quit-confirm');
    if (box) box.hidden = true;
    const q = $('#quit-screen');
    if (q) q.hidden = false;
  } catch (err) {
    quitting = false;
    if (btn) { btn.disabled = false; btn.textContent = '프로그램 종료'; }
    if (yes) { yes.disabled = false; yes.textContent = '종료'; }
    if (cancel) cancel.disabled = false;
    const msg = err && err.name === 'AbortError'
      ? '서버가 응답하지 않습니다. 잠시 뒤 다시 눌러 주세요.'
      : (err && err.message ? err.message : String(err));
    const box = $('#quit-confirm');
    const errEl = $('#quit-error');
    if (box && errEl) {
      box.hidden = false;
      errEl.hidden = false;
      errEl.textContent = '종료하지 못했습니다: ' + msg;
    } else {
      console.error('종료 실패:', err);
    }
  } finally {
    if (timer) clearTimeout(timer);
  }
}

function clock() {
  const d = new Date(), p = n => String(n).padStart(2, '0');
  $('#clock').textContent = `${p(d.getHours())}:${p(d.getMinutes())}:${p(d.getSeconds())}`;
  $('#today').textContent = `${d.getMonth() + 1}-${p(d.getDate())} ${'일월화수목금토'[d.getDay()]}요일`;
}


/* 전체화면(v1.1.10): 멀티뷰어를 큰 화면에 띄울 때 쓴다. 다시 누르거나
   ESC를 누르면 브라우저가 원래 크기로 돌리고, 버튼 글자도 함께 맞춘다. */
function syncFullscreenButton() {
  const onNow = !!(document.fullscreenElement || document.webkitFullscreenElement);
  document.body.classList.toggle('is-fullscreen', onNow);
  if (onNow && S.drawer) closeDrawer();
  const b = $('#btn-fullscreen');
  if (!b) return;
  const root = document.documentElement;
  const supported = !!(root && (root.requestFullscreen || root.webkitRequestFullscreen) &&
    (document.exitFullscreen || document.webkitExitFullscreen));
  const on = !!(document.fullscreenElement || document.webkitFullscreenElement);
  document.body.classList.toggle('is-fullscreen', on);
  if (on && S.drawer) closeDrawer();
  b.disabled = !supported;
  b.textContent = supported ? (on ? '전체화면 끄기' : '전체화면') : '전체화면 불가';
  b.setAttribute('aria-pressed', on ? 'true' : 'false');
  b.title = supported
    ? (on ? '전체화면을 끄고 원래 크기로 돌아옵니다 — ESC도 됩니다'
          : '화면 전체로 크게 봅니다 — 다시 누르거나 ESC를 누르면 원래대로 돌아옵니다')
    : '이 창에서는 전체화면을 지원하지 않습니다';
}
async function toggleFullscreen() {
  const root = document.documentElement;
  try {
    if (document.fullscreenElement || document.webkitFullscreenElement) {
      const exit = document.exitFullscreen || document.webkitExitFullscreen;
      if (exit) await exit.call(document);
    } else {
      const request = root && (root.requestFullscreen || root.webkitRequestFullscreen);
      if (request) await request.call(root);
    }
  } catch (e) {
    console.error('전체화면 전환 실패:', e);
  } finally {
    syncFullscreenButton();
  }
}

/* 핵심 버튼은 설정·상태를 받아오기 전, 다른 시작 코드보다 먼저 연결한다.
   그래야 서버 응답이 늦거나 화면 일부가 없어도 메뉴를 닫고 업데이트를 확인할 수 있다. */
let criticalControlsBound = false;
function bindCriticalControls() {
  if (criticalControlsBound) return;
  criticalControlsBound = true;

  // 오른쪽 메뉴 모드 전용 [메뉴] — 상단 모드에서는 CSS가 숨긴다.
  // 열려 있으면 닫고, 닫혀 있으면 마지막으로 본 화면(없으면 설정)을 연다.
  safeBind('#btn-settings', () => openDrawer('settings'));
  safeBind('#btn-menu-open', () => {
    if (S.drawer) closeDrawer();
    else openDrawer(S.lastPanel || 'settings');
  });
  $$('#menubar [data-panel]').forEach(b =>
    safeBind(b, () => openDrawer(b.dataset.panel)));

  safeBind('#drawer-close', () => closeDrawer());
  safeBind('#btn-menu-off', () => closeDrawer());
  safeBind('#scrim', () => closeDrawer());
  syncMenuOffButton();

  // 바깥쪽 클릭으로 닫기 — 캡처 단계에서 잡아야 채널 카드 버튼처럼
  // stopPropagation 하는 곳을 눌러도 닫힌다. 드로어 안쪽과 여는 버튼은 제외한다.
  document.addEventListener('click', e => {
    if (!S.drawer || !e.target || typeof e.target.closest !== 'function') return;
    if (e.target.closest('#drawer')) return;
    // 확대·업데이트 등 모달 안 클릭은 모달이 맡는다. 메뉴 바깥클릭 처리가
    // 캡처 단계에서 가로채 닫기 버튼 동작과 겹치지 않게 한다.
    if (e.target.closest('#modal, #upd, #addsrc, #tgwin')) return;
    if (e.target.closest('#menubar [data-panel], #btn-menu-off, #btn-menu-open, #btn-settings')) return;
    closeDrawer();
  }, true);

  safeBind('#btn-alarm-toggle', async () => {
    const on = S.alarmOn === false;
    try {
      const r = await fetch('/api/alarm', { method: 'POST',
        headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ on }) });
      if (r.ok) { S.alarmOn = on; fetchState(); }
    } catch (e) { console.error('알람 켜기/끄기 실패:', e); }
  });
  safeBind('#btn-update', () => openUpdate());
  safeBind('#btn-quit', () => quitApp());
  safeBind('#quit-yes', () => { void doQuit(); });
  safeBind('#quit-cancel', () => closeQuitConfirm());
  safeBind('#quit-confirm', e => { if (e.target.id === 'quit-confirm') closeQuitConfirm(); });
  safeBind('#btn-fullscreen', () => { void toggleFullscreen(); });
  safeBind('#btn-quality', () => qlSet(qlSaver() ? 'full' : 'saver'));   // v1.2.0 — [고화질] ↔ [절약 모드]
  safeBind('#btn-fullscreen-exit', () => { void toggleFullscreen(); });
  safeBind(document, syncFullscreenButton, 'fullscreenchange');
  safeBind(document, syncFullscreenButton, 'webkitfullscreenchange');
  syncFullscreenButton();
  safeBind('#upd-close', () => closeUpdate());
  safeBind('#upd-check', () => { void checkUpdate(); });
  safeBind('#upd', e => { if (e.target.id === 'upd') closeUpdate(); });
  safeBind('#modal-close', () => closeModal());
  safeBind('#modal', e => { if (e.target.id === 'modal') closeModal(); });
  safeBind('#audio-toggle', () => toggleAudio());
  safeBind('#audio-vol', () => syncAudioVolume(true), 'input');
  syncAudioVolume(false);
  audioUI();

  document.addEventListener('keydown', e => {
    if (e.key !== 'Escape') return;
    const qc = $('#quit-confirm');
    if (qc && !qc.hidden) { closeQuitConfirm(); return; }
    // 전체화면에서는 ESC가 전체화면을 끄는 키다. 메뉴·모달 닫기와 겹치지 않게
    // 브라우저에 맡기고, 다음 ESC에서 창을 닫는다.
    if (document.fullscreenElement || document.webkitFullscreenElement) return;
    // 계통도 연결/선택 취소가 먼저인 상황은 기존 단축키 처리에 맡긴다.
    if (DG.editing && (DG.connect || DG.selNode || DG.selEdge >= 0)) return;
    // ESC는 맨 위 창 하나만 닫는다. 확대 화면과 메뉴가 겹쳐 있어도
    // 확대 화면부터 닫히고, 메뉴는 다음 ESC에서 닫힌다.
    const modal = $('#modal'), upd = $('#upd'), addsrc = $('#addsrc'), tgwin = $('#tgwin');
    if (modal && !modal.hidden) { safeRun('확대 화면 닫기', closeModal); return; }
    if (upd && !upd.hidden) { safeRun('업데이트 창 닫기', closeUpdate); return; }
    if (addsrc && !addsrc.hidden) { safeRun('소스 추가 창 닫기', closeAddSource); return; }
    if (tgwin && !tgwin.hidden) { safeRun('텔레그램 창 닫기', closeTelegram); return; }
    // v1.1.17 — 저장 주소 목록 창(열려 있을 때만). 상태는 PR.open으로 판단한다.
    if (typeof PR !== 'undefined' && PR.open) {
      safeRun('저장 목록 닫기', () => { if (typeof closePresetDlg === 'function') closePresetDlg(); });
      return;
    }
    safeRun('메뉴 닫기', () => closeDrawer());
  });
}

async function boot() {
  bindCriticalControls();
  safeRun('시계 표시', clock);
  setInterval(() => safeRun('시계 표시', clock), 1000);
  try {
    const l = localStorage.getItem('sdi.layout');
    if (l) S.layout = LAYOUT_ALIASES[l] || l;          // 레이아웃 선택은 이 기기에 기억(옛 이름도 받아 준다)
    else {   // 예전 격자 설정이 있으면 템플릿으로 옮긴다
      const g = localStorage.getItem('sdi.grid');
      S.layout = { '4x2': 'even-2x4', '4x4': 'even-4x4', '4x3': 'even-4x3', 'auto': 'even-2x4' }[g] || S.layout;
    }
    loadAlarmAck();
  } catch (e) { }
  await loadSettings();
  await loadDiagram();               // 저장된 배치·화살표를 먼저 받아 첫 화면부터 같은 도면
  await fetchState();
  connectState();
  qlLoad();                          // v1.2.0 — 이 기기에 기억된 화질 모드(기본 고화질)
  qlPaint();
  connectVideo();
  safeRun('GPU 표시', () => { void loadGpuPill(); });

  safeBind('#view-tabs', e => {
    const btn = e.target.closest('.tab');      // 아이콘·글자를 눌러도 전환되도록
    if (btn && btn.dataset.view) setView(btn.dataset.view);
  });
  safeBind('#btn-add-source', openAddSource);
  safeBind('#btn-telegram', openTelegram);
  safeBind('#demo-all', () => {
    if (!S.data) return;
    setDemoCut(S.data.channels.map(c => c.ch), true);
  });
  safeBind('#demo-restore', () => {
    const cuts = (S.data && S.data.demo_cuts) || [];
    setDemoCut(cuts.length ? cuts : (S.data ? S.data.channels.map(c => c.ch) : []), false);
  });
  safeBind('#tgwin-close', closeTelegram);
  safeBind('#tgwin', e => { if (e.target.id === 'tgwin') closeTelegram(); });
  safeBind('#tgwin-refresh', refreshTelegramWindow);
  safeBind('#tgwin-test', telegramWindowTest);
  safeBind('#tgwin-settings', () => { closeTelegram(); openDrawer('settings'); });
  safeBind('#as-kind', syncAddSourceKind, 'change');
  safeBind('#as-pick', pickAddSourceFile);
  safeRun('소스 추가 종류 표시', syncAddSourceKind);
  const ls = $('#layout-select');
  if (ls) safeBind(ls, () => setLayout(ls.value), 'change');
  // 로고감지 켜기/끄기 토글(상단 메뉴) — 광고 시간 오알람 방지 스위치
  const pmBtn = $('#btn-program-mode');
  if (pmBtn) safeBind(pmBtn, async () => {
    const on = !pmBtn.classList.contains('on');
    const r = await fetch('/api/logo/program', { method: 'POST',
      headers: { 'Content-Type': 'application/json' }, body: JSON.stringify({ on }) });
    if (r.ok) fetchState();
  });
  const mt = $('#menu-toggle');
  if (mt) safeBind(mt, () => {
    const collapsed = document.body.classList.toggle('menu-collapsed');
    mt.textContent = collapsed ? '☰ 메뉴 보기' : '☰ 메뉴 접기';
    try { localStorage.setItem('sdi.menuCollapsed', collapsed ? '1' : '0'); } catch (e) { }
  });
  safeBind('#btn-alarm', () => { S.alarmOpen = !S.alarmOpen; renderAlarmDock(); });
  safeBind('#alarm-close', () => { S.alarmOpen = false; renderAlarmDock(); });
  safeBind('#btn-edit-diagram', () => setDiagramEditing(!DG.editing));
  safeBind('#btn-diagram-reset', resetDiagram);
  safeBind('#dgb-link', () => dgConnect(!DG.connect));
  safeBind('#dgb-flip', flipEdge);
  safeBind('#dgb-del', deleteEdge);
  safeBind('#dgb-cancel', cancelPick);
  safeBind('#dgb-undo', undoDiagram);
  safeBind('#dgb-redo', redoDiagram);
  safeBind('#dgb-copy', copyNodeSize);
  safeBind('#dgb-paste', pasteNodeSize);
  safeBind('#dgb-autoconnect', autoConnectDiagram);
  safeBind('#dgb-template-apply', applyDiagramTemplate);
  const snap = $('#dgb-snap');
  if (snap) safeBind(snap, () => { DG.snap = snap.checked; }, 'change');
  safeRun('계통도 팔레트 연결', wirePaletteDrop);
  safeBind('#links', e => {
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
  safeBind('#addsrc-close', closeAddSource);
  safeBind('#as-cancel', closeAddSource);
  safeBind('#as-go', submitAddSource);
  safeBind('#addsrc', e => { if (e.target.id === 'addsrc') closeAddSource(); });
  // v1.1.17 — 저장 주소 목록(프리셋)
  safeBind('#as-save-preset', () => { void saveCurrentAsPreset(); });
  safeBind('#as-manage-preset', () => { void openPresetDlg(0); });
  safeBind('#preset-close', closePresetDlg);
  safeBind('#presetdlg', e => { if (e.target.id === 'presetdlg') closePresetDlg(); });
  safeBind('#preset-add-go', () => { void addPresetFromDlg(); });
  safeBind('#preset-save-edit', () => { void savePresetEdit(); });
  safeBind('#preset-cancel-edit', cancelPresetEdit);
  safeBind('#preset-reset', () => { void resetPresets(); });
  safeRun('저장 주소 목록 준비', () => { void loadPresets(); });
  safeBind('#upd-download', downloadUpdate);
  safeBind('#upd-apply', applyUpdate);
  safeBind('#upd-open', openUpdFolder);
  safeBind('#upd-copy', async () => {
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
  });
  $$('.dtab').forEach(b => safeBind(b, () => safeRun('메뉴 화면 전환', () => switchPanel(b.dataset.panel))));
  document.addEventListener('keydown', e => {
    if (e.key === 'Escape' && DG.editing && (DG.connect || DG.selNode || DG.selEdge >= 0)) {
      cancelPick(); return;
    }
    if (e.target && /^(INPUT|TEXTAREA|SELECT)$/.test(e.target.tagName)) return;
    if (DG.editing && (e.ctrlKey || e.metaKey)) {   // 계통도 편집 단축키
      const k = e.key.toLowerCase();
      if (k === 'z' && !e.shiftKey) { e.preventDefault(); undoDiagram(); return; }
      if ((k === 'z' && e.shiftKey) || k === 'y') { e.preventDefault(); redoDiagram(); return; }
      if (k === 'c') { e.preventDefault(); copyNodeSize(); return; }
      if (k === 'v') { e.preventDefault(); pasteNodeSize(); return; }
    }
    if (e.key === '1') setView('multiview');
    if (e.key === '2') setView('diagram');
  });
  window.addEventListener('resize', () => { if (DGDRAG) dgUp(); layoutNodes(); drawLinks(true); });
  // 사용자가 화면을 한 번 누르면(제스처) 자동재생이 막혔던 <video>를 다시 시작한다(v1.1.18).
  ['pointerdown', 'keydown'].forEach(ev =>
    document.addEventListener(ev, () => hvRetryFromGesture(), true));
  const qp = new URLSearchParams(location.search);
  if (qp.get('dual') === '1') document.body.classList.add('dual-diagram');   // 두 번째 창(계통도 전용)
  let saved = 'multiview';
  try { saved = localStorage.getItem('sdi.view') || 'multiview'; } catch (e) { }
  const qv = qp.get('view');
  setView(qv === 'diagram' || qv === 'multiview' ? qv : (saved === 'diagram' ? 'diagram' : 'multiview'));
}

/* DOM이 다 만들어진 뒤 시작한다. 스크립트 뒤쪽 요소(종료 확인 창 등)의
   버튼 연결이 요소가 아직 없다는 이유로 조용히 누락되지 않게 한다. */
function startBoot() {
  boot().catch(e => console.error('화면 시작 실패:', e));
}
if (document.readyState === 'loading') {
  document.addEventListener('DOMContentLoaded', startBoot, { once: true });
} else {
  startBoot();
}
