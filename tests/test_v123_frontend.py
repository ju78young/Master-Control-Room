"""v1.2.3 시험 — 프론트엔드 수정(외부 AI 지적 6건 중 2·3·4·5번).

2) 계통도 캔버스 캐시(dgNodeCanvas/DGV.ctx): 노드 캔버스가 바뀌어도 옛 캔버스에 계속 그림
3) 적응형 분할(DGV.split): 단일 임계값 + 비스무딩 비용으로 분할/통합 진동
4) 이력 화면 서명(renderHistory): note·action·미디어 링크 등 표시 필드가 빠져 갱신 안 됨
5) 화면 밖 영상 처리: 스크롤로 화면 밖에 있는 캔버스에도 복사·디코딩
"""
from __future__ import annotations

import shutil
import subprocess
from pathlib import Path

import pytest

from sdi_monitor.config import BASE_DIR

STATIC = BASE_DIR / "static"
APP_JS_PATH = STATIC / "app.js"


_DGV_NODE_HARNESS = r'''
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const src = fs.readFileSync(process.argv[2], 'utf8').replace(/\r\n?/g, '\n');
const scenario = process.argv[3];
const start = src.indexOf('const DGV = {');
const end = src.indexOf('/* ---------------- 저장 주소 목록');
assert(start > 0 && end > start, 'DGV block not found');
const slice = src.slice(start, end);

function makeContext(opts = {}) {
  let pending = null;
  const clock = { now: 1000 };
  const sb = {
    console,
    window: { innerWidth: 1280, innerHeight: 720, devicePixelRatio: 1 },
    document: { hidden: false, documentElement: { clientWidth: 1280, clientHeight: 720 } },
    performance: { now: () => clock.now },
    requestAnimationFrame: cb => { pending = cb; return 1; },
    cancelAnimationFrame: () => { pending = null; },
    S: { view: 'diagram' },
    HV: { el: {}, on: {} },
    nodes: {},
    canvases: {},
    hvDrawing: () => !!opts.hv,
    __clock: clock,
    __pending: () => pending,
    __setPending: v => { pending = v; },
  };
  if (opts.io) {
    sb.__observers = [];
    sb.IntersectionObserver = class {
      constructor(cb) { this.cb = cb; this.targets = new Set(); sb.__observers.push(this); }
      observe(el) { this.targets.add(el); }
      unobserve(el) { this.targets.delete(el); }
      disconnect() { this.targets.clear(); }
      emit(entries) { this.cb(entries); }
    };
  }
  vm.createContext(sb);
  vm.runInContext(slice, sb);
  vm.runInContext(
    'globalThis.__DGV = DGV;' +
    'globalThis.__kick = dgVideoKick;' +
    'globalThis.__stop = dgVideoStop;' +
    'globalThis.__draw = dgVideoDraw;' +
    'globalThis.__drawFrame = drawFrame;' +
    'globalThis.__hasVisibleCanvas = (typeof hasVisibleCanvas === "undefined" ? null : hasVisibleCanvas);',
    sb
  );
  return sb;
}

function makeCanvas(sb, opts = {}) {
  const log = { draws: 0, getContexts: 0 };
  const cv = {
    clientWidth: opts.clientWidth === undefined ? 250 : opts.clientWidth,
    width: 640,
    height: 360,
    offsetParent: opts.offsetParent === undefined ? {} : opts.offsetParent,
    _log: log,
    getBoundingClientRect: () => opts.rect || { left: 0, top: 0, right: 250, bottom: 141, width: 250, height: 141 },
    getContext: () => {
      log.getContexts++;
      return {
        drawImage: () => {
          log.draws++;
          if (opts.onDraw) opts.onDraw(sb, cv);
        },
      };
    },
  };
  return cv;
}

function addChannel(sb, ch, cv) {
  sb.HV.el[ch] = { readyState: 4, paused: false, videoWidth: 640 };
  if (!sb.__cur) sb.__cur = {};
  sb.__cur[ch] = cv;
  sb.nodes[ch] = {
    querySelector: sel => (sel === 'canvas.node-canvas' ? sb.__cur[ch] : null),
  };
}

let pass = -1;
let charged = false;
function step(sb, dt) {
  const cb = sb.__pending();
  assert(cb, 'rAF callback missing');
  sb.__setPending(null);
  pass++;
  charged = false;
  sb.__clock.now += (dt === undefined ? sb.__DGV.gap : dt);
  cb(sb.__clock.now);
}

if (scenario === 'canvas-cache') {
  const sb = makeContext({ hv: true });
  const cv1 = makeCanvas(sb);
  addChannel(sb, 1, cv1);
  sb.__kick();
  step(sb);
  assert.strictEqual(cv1._log.draws, 1, 'first draw on cv1');
  const cv2 = makeCanvas(sb);
  sb.__cur[1] = cv2;                    // buildNodes가 innerHTML을 다시 써 캔버스를 갈아 끼운 상황
  step(sb);
  assert.strictEqual(cv2._log.draws, 1, 'replaced canvas cv2 must be drawn');
  assert.strictEqual(cv1._log.draws, 1, 'old detached canvas must not be drawn');
  console.log('V123_JS_OK');
} else if (scenario === 'split-oscillation') {
  const sb = makeContext({ hv: true });
  for (let ch = 1; ch <= 8; ch++) {
    const cv = makeCanvas(sb, {
      onDraw: (s) => {
        let cost = 5;
        if (pass % 7 === 0 && !charged) { cost += 12; charged = true; }
        s.__clock.now += cost;
      },
    });
    addChannel(sb, ch, cv);
  }
  sb.__kick();
  const splits = [];
  for (let i = 0; i < 140; i++) {
    step(sb);
    splits.push(sb.__DGV.split);
  }
  let changes = 0;
  for (let i = 1; i < splits.length; i++) if (splits[i] !== splits[i - 1]) changes++;
  assert(changes <= 3, '분할 진동: ' + changes + '회 ' + JSON.stringify(splits.slice(0, 60)));
  console.log('V123_JS_OK');
} else if (scenario === 'split-fair') {
  const sb = makeContext({ hv: true });
  const drawn = [];
  const cvByCh = {};
  for (let ch = 1; ch <= 8; ch++) {
    cvByCh[ch] = makeCanvas(sb, { onDraw: (s) => { s.__clock.now += 8; drawn.push(ch); } });
    addChannel(sb, ch, cvByCh[ch]);
  }
  sb.__kick();
  const perPass = [];
  for (let i = 0; i < 48; i++) {
    drawn.length = 0;
    step(sb);
    perPass.push(drawn.slice());
  }
  assert(sb.__DGV.split >= 2, '무거운데 분할하지 않음: ' + sb.__DGV.split);
  // 마지막 16바퀴에서 어느 4바퀴 창을 잡아도 8채널이 모두 그려져야 한다(공정한 라운드로빈)
  for (let i = 32; i <= 44; i++) {
    const seen = new Set();
    for (let k = 0; k < 4; k++) for (const ch of perPass[i + k]) seen.add(ch);
    assert.strictEqual(seen.size, 8, `채널 굶김 at ${i}: ${JSON.stringify([...seen])}`);
  }
  console.log('V123_JS_OK');
} else if (scenario === 'offscreen-io') {
  const sb = makeContext({ io: true, hv: true });
  const cv1 = makeCanvas(sb);
  const cv2 = makeCanvas(sb);
  addChannel(sb, 1, cv1);
  addChannel(sb, 2, cv2);
  sb.__kick();
  step(sb);                              // 관찰자 등록 기회
  assert(sb.__observers.length > 0, 'IntersectionObserver를 쓰지 않음');
  const obs = sb.__observers[sb.__observers.length - 1];
  obs.emit([{ target: cv1, isIntersecting: true }, { target: cv2, isIntersecting: false }]);
  cv1._log.draws = 0;
  cv2._log.draws = 0;
  step(sb);
  assert.strictEqual(cv1._log.draws, 1, 'visible canvas drawn');
  assert.strictEqual(cv2._log.draws, 0, 'off-screen canvas must be skipped');
  console.log('V123_JS_OK');
} else if (scenario === 'offscreen-fallback') {
  const sb = makeContext({ hv: true });
  const cv1 = makeCanvas(sb);
  const cv2 = makeCanvas(sb, { rect: { left: 0, top: 5000, right: 250, bottom: 5141, width: 250, height: 141 } });
  addChannel(sb, 1, cv1);
  addChannel(sb, 2, cv2);
  sb.__kick();
  step(sb);
  assert.strictEqual(cv1._log.draws, 1, 'visible canvas drawn');
  assert.strictEqual(cv2._log.draws, 0, 'off-screen canvas skipped (fallback rect check)');
  console.log('V123_JS_OK');
} else if (scenario === 'offscreen-drawframe') {
  const sb = makeContext();
  const cv1 = makeCanvas(sb);
  const cv2 = makeCanvas(sb, { rect: { left: 0, top: 5000, right: 250, bottom: 5141, width: 250, height: 141 } });
  sb.canvases[1] = [cv1, cv2];
  sb.__drawFrame(1, {});
  assert.strictEqual(cv1._log.draws, 1, 'visible canvas drawn');
  assert.strictEqual(cv2._log.draws, 0, 'off-screen canvas skipped in drawFrame');
  console.log('V123_JS_OK');
} else {
  throw new Error('unknown scenario ' + scenario);
}
'''


def _run_node(harness: str, tmp_path: Path, *args: str) -> None:
    node = shutil.which("node")
    if not node:
        pytest.skip("node가 없어 프론트 실행 검증을 건너뜀")
    script = tmp_path / "harness.js"
    script.write_text(harness, encoding="utf-8", newline="\n")
    res = subprocess.run([node, str(script), str(APP_JS_PATH), *args],
                         capture_output=True, text=True, timeout=30)
    assert res.returncode == 0, res.stdout + res.stderr
    assert "V123_JS_OK" in res.stdout


def test_diagram_canvas_cache_detects_replaced_canvas(tmp_path):
    _run_node(_DGV_NODE_HARNESS, tmp_path, "canvas-cache")


def test_diagram_split_does_not_oscillate_with_jitter(tmp_path):
    _run_node(_DGV_NODE_HARNESS, tmp_path, "split-oscillation")


def test_diagram_split_round_robin_is_fair(tmp_path):
    _run_node(_DGV_NODE_HARNESS, tmp_path, "split-fair")


def test_diagram_skips_offscreen_with_intersection_observer(tmp_path):
    _run_node(_DGV_NODE_HARNESS, tmp_path, "offscreen-io")


def test_diagram_skips_offscreen_without_intersection_observer(tmp_path):
    _run_node(_DGV_NODE_HARNESS, tmp_path, "offscreen-fallback")


def test_draw_frame_skips_offscreen_canvas(tmp_path):
    _run_node(_DGV_NODE_HARNESS, tmp_path, "offscreen-drawframe")


# ---------------------------------------------------------------- 4) 이력 서명 하네스
_HISTORY_NODE_HARNESS = r'''
const fs = require('fs');
const vm = require('vm');
const assert = require('assert');

const src = fs.readFileSync(process.argv[2], 'utf8').replace(/\r\n?/g, '\n');
function extract(name) {
  const re = new RegExp('(?:^|\\n)((?:async )?function ' + name + '\\()');
  const m = re.exec(src);
  assert(m, 'missing function ' + name);
  const start = m.index + (src[m.index] === '\n' ? 1 : 0);
  const end = src.indexOf('\n}\n', start);
  assert(end > start, 'unterminated ' + name);
  return src.slice(start, end + 3);
}
const names = ['incidentObject', 'incidentText', 'incidentNumber', 'incidentView',
               'incidentList', 'historyCardHtml', 'renderHistory', 'escapeAttr'];
const code = names.map(extract).join('\n');

function El(id) {
  this.id = id;
  this._html = '';
  this._sets = 0;
  this.dataset = {};
  this.scrollTop = 0;
}
Object.defineProperty(El.prototype, 'innerHTML', {
  get() { return this._html; },
  set(v) { this._html = String(v); this._sets++; },
});
El.prototype.closest = function (sel) { return sel === '.drawer-body' ? body : null; };
El.prototype.querySelectorAll = function () { return []; };

const panel = new El('panel-history');
const body = new El('drawer-body');
const sandbox = {
  console,
  $: sel => (sel === '#panel-history' ? panel : null),
  $$: () => [],
  S: { data: { incidents: [] } },
};
vm.createContext(sandbox);
vm.runInContext(code, sandbox);
vm.runInContext('globalThis.__render = renderHistory;', sandbox);

const base = {
  id: 'INC-1', ch: 1, badge: 'CH1', title: 'PGM', type: 'black', label: '블랙', grade: 1,
  started_at: '2026-12-22T10:00:00+0900', status: '진행', duration_sec: 3,
  verdict: { cause: '상류 무신호', note: '원래 메모', action: '원래 조치' },
  media: { clip: null, snapshot: null, graph: null }, test: false,
};
sandbox.S.data.incidents = [JSON.parse(JSON.stringify(base))];
vm.runInContext('__render()', sandbox);
assert(panel._sets === 1, 'initial render');
vm.runInContext('__render()', sandbox);
assert(panel._sets === 1, 'unchanged content should not rebuild');

function mutate(fn, expect) {
  fn(sandbox.S.data.incidents[0]);
  vm.runInContext('__render()', sandbox);
  assert(panel.innerHTML.includes(expect), 'change not shown: ' + expect + ' / ' + panel.innerHTML.slice(0, 300));
}
mutate(i => { i.verdict.note = '새 메모'; }, '새 메모');
mutate(i => { i.verdict.action = '새 조치'; }, '새 조치');
mutate(i => { i.media.clip = '/media/clips/INC-1.mp4'; }, 'data-clip="INC-1"');
mutate(i => { i.media.snapshot = '/media/snapshots/INC-1.jpg'; }, 'INC-1.jpg');
mutate(i => { i.media.graph = '/media/graphs/INC-1.png'; }, 'INC-1.png');
mutate(i => { i.title = '새 제목'; }, '새 제목');
mutate(i => { i.badge = 'CH9'; }, 'CH9');
mutate(i => { i.label = '프리즈'; }, '프리즈');
mutate(i => { i.grade = 2; i.grade_text = '2등급'; }, '2등급');
mutate(i => { i.started_at = '2026-12-22T11:22:33+0900'; }, '11:22:33');
mutate(i => { i.test = true; }, '[시험]');
console.log('V123_JS_OK');
'''


def test_history_signature_tracks_every_rendered_field(tmp_path):
    _run_node(_HISTORY_NODE_HARNESS, tmp_path)
