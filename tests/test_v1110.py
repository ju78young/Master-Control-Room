"""v1.1.10 — 업데이트 뒤 옛 화면 파일이 남아 버튼이 안 먹는 문제 방지.

신고: 메뉴가 안 닫히고 업데이트 확인 버튼을 눌러도 아무 동작도 하지 않는다.
원인 후보: index와 app.js/style.css에 버전 표시·캐시 방지 헤더가 없어,
업데이트 뒤에도 브라우저/pywebview가 옛 JS를 재사용하면 새 HTML과 어긋날 수 있었다.
또한 핵심 버튼 연결이 설정·상태 조회 뒤에 있어 시작이 늦거나 오류가 나면 함께 죽었다.
"""
from __future__ import annotations

import json
import re
import shutil
import subprocess
import time
import urllib.error

from fastapi.testclient import TestClient

from sdi_monitor import updater
from sdi_monitor.config import BASE_DIR, VERSION, Config
from sdi_monitor.config import STORAGE
from sdi_monitor.engine import MonitorEngine, _normalize_incident
from sdi_monitor.notifier import format_incident
from sdi_monitor.server import _NO_CACHE_HEADERS, _render_index_html, create_app

STATIC = BASE_DIR / "static"


def _js() -> str:
    return (STATIC / "app.js").read_text(encoding="utf-8")


def _html() -> str:
    return (STATIC / "index.html").read_text(encoding="utf-8")


def _function_body(js: str, name: str) -> str:
    m = re.search(
        r"(?:async\s+)?function\s+" + re.escape(name) + r"\([^)]*\)\s*\{(.*?)\n\}",
        js,
        re.S,
    )
    assert m, f"{name} 함수가 없다"
    return m.group(1)


def test_version_1110():
    assert VERSION == "1.1.18"
    assert ">v1.1.18</span>" in _html()


def test_index_assets_get_current_version_query():
    rendered = _render_index_html(
        '<link href="/static/style.css?v=1.1.8">'
        '<script src="/static/app.js"></script>'
        '<span class="ver-pill" id="app-ver">v1.1.8</span>'
    )
    assert f'/static/style.css?v={VERSION}' in rendered
    assert f'/static/app.js?v={VERSION}' in rendered
    assert "1.1.8" not in rendered
    assert f">v{VERSION}</span>" in rendered


def test_index_and_static_files_are_not_cached():
    client = TestClient(create_app(Config()))

    index = client.get("/")
    assert index.status_code == 200
    assert f"/static/style.css?v={VERSION}" in index.text
    assert f"/static/app.js?v={VERSION}" in index.text
    for name, value in _NO_CACHE_HEADERS.items():
        assert index.headers[name.lower()] == value

    for asset in ("app.js", "style.css"):
        response = client.get(f"/static/{asset}?v={VERSION}")
        assert response.status_code == 200
        assert "no-store" in response.headers["cache-control"]
        assert "no-cache" in response.headers["cache-control"]
        assert response.headers["pragma"] == "no-cache"
        assert response.headers["expires"] == "0"


def test_index_declares_no_cache_as_backup():
    html = _html()
    assert 'http-equiv="Cache-Control"' in html
    assert "no-store, no-cache" in html


def test_critical_controls_bind_before_startup_waits():
    js = _js()
    boot = _function_body(js, "boot")
    assert boot.index("bindCriticalControls();") < boot.index("await loadSettings();")
    assert boot.index("bindCriticalControls();") < boot.index("await fetchState();")

    critical = _function_body(js, "bindCriticalControls")
    for selector in (
        "#drawer-close",
        "#btn-menu-off",
        "#scrim",
        "#btn-update",
        "#btn-fullscreen",
        "#upd-close",
        "#upd-check",
        "#modal-close",
        "#modal",
        "#audio-toggle",
        "#audio-vol",
    ):
        assert f"safeBind('{selector}'" in critical
    assert "safeBind(b, () => openDrawer(b.dataset.panel))" in critical
    assert "document.addEventListener('click'" in critical
    assert "document.addEventListener('keydown'" in critical


def test_safe_bind_skips_missing_elements():
    body = _function_body(_js(), "safeBind")
    assert "if (!el" in body
    assert "return false" in body
    assert "catch (e)" in body


def test_update_button_shows_progress_immediately():
    js = _js()
    opened = _function_body(js, "openUpdate")
    assert opened.index("updMsg('최신 버전을 확인하는 중…');") < opened.index(
        "void loadUpdateInfo();"
    )
    assert opened.index("updMsg('최신 버전을 확인하는 중…');") < opened.index(
        "void checkUpdate();"
    )
    assert "await loadUpdateInfo" not in opened
    assert "await refreshUpdateStatus" not in opened

    checked = _function_body(js, "checkUpdate")
    assert checked.index("updMsg('최신 버전을 확인하는 중…');") < checked.index(
        "if (U.checking) {"
    )
    assert checked.index("updMsg('최신 버전을 확인하는 중…');") < checked.index(
        "fetchJsonTimeout('/api/update/check', {}, 10000)"
    )
    assert "확인하지 못했습니다 — ' + (e.message" in checked


def test_update_fetch_has_timeout_and_http_error_reason():
    body = _function_body(_js(), "fetchJsonTimeout")
    assert "AbortController" in body
    assert "setTimeout(() => ctl.abort(), timeoutMs)" in body
    assert "서버 응답 오류 (HTTP ${r.status})" in body
    assert "서버 응답이 늦어 확인을 중단했습니다" in body


# ---------------------------------------------------------------- 이력 방어

def _broken_incidents():
    return [
        {},
        {"id": "old-1", "ch": 1},
        {"id": "old-2", "ch": "x", "started_at": None, "verdict": None, "media": None},
        {"id": "old-3", "ch": 99, "started_at": 123, "verdict": "깨짐", "media": []},
        None,
        "기록 아님",
        {"id": "ok", "ch": 1, "started_at": "2026-12-12T09:00:00", "grade": 1,
         "label": "블랙", "status": "종료", "duration_sec": 12,
         "verdict": {"cause": "송출 중단"}, "media": {"clip": "/media/clip.mp4"}},
    ]


def test_broken_history_records_get_defaults_everywhere():
    eng = MonitorEngine(Config())
    for raw in _broken_incidents():
        pub = eng.public_incident(raw)
        assert pub["badge"] and pub["title"] and pub["label"]
        assert pub["started_at"] is not None
        assert pub["status"] in ("진행", "종료")
        assert isinstance(pub["duration_sec"], (int, float))
        assert pub["verdict"]["cause"]
        assert set(pub["media"]) == {"snapshot", "clip", "graph"}
        assert format_incident(pub)

    normalized = _normalize_incident({"media": {"clip": "/media/a.mp4"}})
    assert normalized["clip"] == "a.mp4"
    assert normalized["verdict"]["cause"] == "판정 정보 없음"


def test_snapshot_caps_thousands_of_broken_history_records():
    # 오늘 날짜로 만든다 — 과거 날짜는 저장된 리포트 파일이 있으면 그걸 읽어
    # 실행 환경에 따라 결과가 달라진다(v1.1.16에서 수정).
    today = time.strftime("%Y-%m-%d")
    eng = MonitorEngine(Config())
    eng.incidents = _broken_incidents() + [
        {"id": i, "ch": 1, "started_at": f"{today}T09:00:00", "status": "종료"}
        for i in range(3000)
    ]
    snap = eng.snapshot()
    assert len(snap["incidents"]) == 30
    assert all(i["verdict"]["cause"] and "media" in i for i in snap["incidents"])
    assert len(eng.incidents_public(limit=100000)) == 100
    assert "판정 정보 없음" in eng.report_markdown(today)


def test_history_load_and_save_repair_broken_records(tmp_path):
    today = time.strftime("%Y-%m-%d")
    old_root = STORAGE.root
    STORAGE.set_root(tmp_path)
    try:
        path = STORAGE.incidents / f"{today}.json"
        path.write_text(json.dumps([
            {},
            {"id": "today", "ch": 1, "started_at": f"{today}T09:00:00", "status": "진행"},
            {"id": "other", "ch": 1, "started_at": "2000-01-01T09:00:00"},
            None,
        ]), encoding="utf-8")
        eng = MonitorEngine(Config())
        eng._load_today()  # 실제 앱에서는 start()가 부른다
        assert len(eng.incidents) == 2
        assert all(i["verdict"]["cause"] and i["status"] == "종료" for i in eng.incidents)
        eng._save_incidents()
        saved = json.loads(path.read_text(encoding="utf-8"))
        assert len(saved) == 2
        assert all(i["verdict"]["cause"] for i in saved)
    finally:
        STORAGE.set_root(old_root)


def test_update_check_deadline_and_error_reasons():
    def slow_opener(req, timeout=None):
        time.sleep(0.35)
        raise AssertionError("마감 뒤에는 닿으면 안 된다")

    started = time.monotonic()
    info = updater.check(timeout=0.05, opener=slow_opener)
    assert time.monotonic() - started < 0.3
    assert info["ok"] is False
    assert info["error_kind"] == "timeout"
    assert "시간 초과" in info["error"]

    def http_opener(req, timeout=None):
        raise urllib.error.HTTPError(req.full_url, 403, "rate limit", {}, None)

    info = updater.check(timeout=1, opener=http_opener)
    assert info["ok"] is False and info["error_kind"] == "rate_limit"
    assert "403" in info["error"]

    class BadResponse:
        def __enter__(self):
            return self

        def __exit__(self, *args):
            return False

        def read(self):
            return b"[]"

    info = updater.check(timeout=1, opener=lambda req, timeout=None: BadResponse())
    assert info["ok"] is False and info["error_kind"] == "response"


def test_long_drawer_header_fixed_and_body_scrolls():
    css = (STATIC / "style.css").read_text(encoding="utf-8")
    assert ".drawer-head{flex:0 0 auto;position:relative;z-index:2" in css
    assert "flex:1 1 auto;min-height:0;overflow-y:auto;overflow-x:hidden" in css
    assert "overscroll-behavior:contain" in css
    assert "height:min(75vh,calc(100dvh - 102px))" in css
    assert "transform:translateY(calc(-100% - 24px))" in css
    assert "body.menu-right .drawer{" in css and "height:auto;max-height:none" in css
    assert 'id="btn-fullscreen"' in _html()
    notes = (BASE_DIR / "RELEASE_NOTES_v1.1.10.md").read_text(encoding="utf-8")
    assert "이력 메뉴를 열면 화면이 멈추던 문제를 고쳤습니다" in notes
    assert "전체화면" in notes and "소리 켜기" in notes


_NODE_HARNESS = r'''
const fs = require('fs');
const assert = require('assert');
// 윈도우 체크아웃(CRLF)에서도 함수 추출이 깨지지 않게 줄바꿈을 통일한다.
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
const names = [
  'safeBind','safeRun','setHidden','setDisabled','setText',
  'incidentObject','incidentText','incidentNumber','incidentView','incidentList',
  'primaryIssue','causeFor','renderZoom','syncMenuOffButton','openDrawer','closeDrawer',
  'switchPanel','historyCardHtml','renderHistory','escapeAttr',
  'addCanvas','removeCanvas','setAudioState','audioChannel','audioUI','syncAudioVolume',
  'toggleAudio','audioFail','audioStart','audioStop','resample','playPCM',
  'openLive','closeModal','updMsg','fetchJsonTimeout','closeUpdate','checkUpdate',
  'renderUpdateInfo','quitApp','closeQuitConfirm','doQuit',
  'syncFullscreenButton','toggleFullscreen','bindCriticalControls'
];
const code = names.map(extract).join('\n');

class El {
  constructor(id='') {
    this.id=id; this.hidden=false; this.disabled=false; this.textContent='';
    this.innerHTML=''; this.value='80'; this.dataset={}; this.style={};
    this.scrollTop=0; this.parent=null; this.listeners={}; this.attrs={};
    const set=new Set();
    this.classList={add:(...c)=>c.forEach(x=>set.add(x)),remove:(...c)=>c.forEach(x=>set.delete(x)),
      toggle:(c,on)=>{ if(on===undefined) on=!set.has(c); on?set.add(c):set.delete(c); return on; },
      contains:c=>set.has(c)};
    this._classes=set;
  }
  setAttribute(k,v){ this.attrs[k]=String(v); }
  getAttribute(k){ return this.attrs[k]; }
  removeAttribute(k){ delete this.attrs[k]; if(k==='src') this.src=''; }
  addEventListener(type,fn,capture){ (this.listeners[type] ||= []).push({fn,capture:!!capture}); }
  dispatch(type,event={}) {
    event.type=type; event.target=event.target||this;
    event.preventDefault=event.preventDefault||(()=>{});
    event.stopPropagation=event.stopPropagation||(()=>{});
    for (const h of [...(this.listeners[type]||[])]) h.fn(event);
    return event;
  }
  matchesOne(sel) {
    sel=sel.trim();
    if (!sel) return false;
    if (sel.startsWith('#')) return this.id===sel.slice(1).split(/[\s.:\[]/)[0];
    if (sel.startsWith('.')) return this._classes.has(sel.slice(1).split(/[\s.:\[]/)[0]);
    return false;
  }
  closest(selector) {
    let el=this;
    while (el) {
      if (selector.split(',').some(sel=>el.matchesOne(sel))) return el;
      el=el.parent;
    }
    return null;
  }
  querySelector(){ return null; }
  querySelectorAll(){ return []; }
  pause(){}
  play(){ return Promise.resolve(); }
}
const registry=new Map();
function elFor(sel) {
  if (!registry.has(sel)) {
    const el=new El(sel.startsWith('#')?sel.slice(1):'');
    if (sel.startsWith('.')) el._classes.add(sel.slice(1));
    registry.set(sel,el);
  }
  return registry.get(sel);
}
const panels=['fault','input','channels','history','rules','logo','settings'].map(p=>{
  const e=new El('panel-'+p); e._classes.add('panel'); return e;
});
const dtabs=['fault','history','settings'].map(p=>{
  const e=new El(''); e._classes.add('dtab'); e.dataset.panel=p; return e;
});
const menubarBtns=['fault','history','settings'].map(p=>{
  const e=new El(''); e.dataset.panel=p; e.parent=elFor('#menubar'); return e;
});
const documentStub=new El('document');
documentStub.body=new El('body');
documentStub.documentElement=new El('html');
documentStub.fullscreenElement=null;
documentStub.querySelector=sel=>elFor(sel);
documentStub.querySelectorAll=sel=>{
  if (sel==='.panel') return panels;
  if (sel==='.dtab') return dtabs;
  if (sel==='#menubar [data-panel]') return menubarBtns;
  return [];
};
documentStub.exitFullscreen=async()=>{ documentStub.fullscreenElement=null; };
documentStub.documentElement.requestFullscreen=async()=>{ documentStub.fullscreenElement=documentStub.documentElement; };

const storage=new Map([['sdi.vol','999']]);
const localStorageStub={getItem:k=>storage.has(k)?storage.get(k):null,setItem:(k,v)=>storage.set(k,String(v))};

class FakeGain {
  constructor(){ this.gain={value:0,setTargetAtTime:(v)=>{this.gain.value=v;}}; }
  connect(){}
}
class FakeAudioContext {
  constructor(){ this.state=FakeAudioContext.nextState||'running'; this.sampleRate=48000; this.currentTime=0; this.destination={}; FakeAudioContext.last=this; }
  async resume(){ if (FakeAudioContext.resumeTo) this.state=FakeAudioContext.resumeTo; }
  createGain(){ return new FakeGain(); }
  createBuffer(ch,len,rate){ return {duration:len/rate,copyToChannel(){}}; }
  createBufferSource(){ return {buffer:null,connect(){},start(){}}; }
  close(){ this.state='closed'; }
}
class FakeWebSocket {
  constructor(url){ this.url=url; this.binaryType=''; FakeWebSocket.last=this; }
  close(){ this.closed=true; if(this.onclose) this.onclose(); }
}
let fetchImpl=async()=>{ throw new TypeError('Failed to fetch'); };

const sandbox={
  $:(sel,r)=> (r&&r.querySelector?r.querySelector(sel):elFor(sel)),
  $$:(sel,r)=> Array.from((r&&r.querySelectorAll?r:documentStub).querySelectorAll(sel)),
  console, setTimeout, clearTimeout, requestAnimationFrame:fn=>fn(),
  document:documentStub, localStorage:localStorageStub,
  location:{protocol:'http:',host:'127.0.0.1:8080',search:'',origin:'http://127.0.0.1:8080'},
  window:{AudioContext:FakeAudioContext},
  WebSocket:FakeWebSocket,
  fetch:(...a)=>fetchImpl(...a),
  AbortController,
  S:{drawer:null,data:{channels:[{ch:1,badge:'CH1',title:'PGM',node:'N1',sub:'S1',source:'SDI',timecode:'01:00:00:00',audio_available:true,metrics:{audio:{l_db:-18,r_db:-18}},issues:[]}],incidents:[]}},
  DG:{editing:false,connect:null,selNode:0,selEdge:-1},
  canvases:{},
  PANEL_TITLES:{fault:'강제 장애',input:'입력',channels:'채널',history:'이력',rules:'장애 기준',logo:'로고',settings:'설정'},
  drawerCloseTimer:0,
  Z:{ch:null,on:false,ws:null,ctx:null,gain:null,next:0,rate:48000,vol:0.8,bytes:0,seq:0,dataTimer:0,err:''},
  U:{info:null,status:null,timer:null,checking:false,statusChecking:false},
  criticalControlsBound:false, quitting:false,
  pct:db=>Math.max(0,Math.min(100,((Number(db)+60)/60)*100)),
  renderFaultPanel(){}, renderInputPanel(){}, renderChannelPanel(){}, renderRules(){},
  renderLogoPanel(){}, renderSettings(){}, scanDecklink:async()=>{},
  openDrawerPlaceholder:null,
  openUpdate(){}, closeAddSource(){}, closeTelegram(){},
  dgMove(){}, dgUp(){}, drawLinks(){},
};
sandbox.window.__sdiAudioState=null;
const vm=require('vm');
vm.createContext(sandbox);
vm.runInContext(code, sandbox);
const $=sel=>elFor(sel);
const tick=()=>new Promise(r=>setTimeout(r,0));

(async()=>{
  // 초기 상태
  $('#drawer').hidden=true; $('#scrim').hidden=true; $('#modal').hidden=true;
  $('#upd').hidden=true; $('#addsrc').hidden=true; $('#tgwin').hidden=true;
  $('#quit-confirm').hidden=true; $('#quit-screen').hidden=true;
  $('#modal-close').parent=$('#modal');
  $('#audio-toggle').parent=$('#modal');
  $('#panel-history').parent=$('.drawer-body');
  sandbox.bindCriticalControls();
  assert.strictEqual($('#audio-vol').value,'100','saved volume clamped');
  assert.strictEqual(sandbox.Z.vol,1);

  // 깨진 기록 + 수천 건: 최근 30건만
  const broken=[{},{id:'a',ch:1},{id:'b',started_at:null,verdict:null,media:null},null,'x',
    {id:'c',started_at:123,verdict:'bad',media:[]}];
  sandbox.S.data.incidents=broken.concat(Array.from({length:3000},(_,i)=>({
    id:i,ch:1,badge:'CH1',title:'PGM',label:'블랙',grade:1,started_at:'2026-12-12T09:00:00',
    status:'종료',duration_sec:3,verdict:{cause:'원인'},media:{clip:'/media/a.mp4'}
  })));
  sandbox.openDrawer('history');
  assert.strictEqual(sandbox.S.drawer,'history');
  assert.strictEqual($('#drawer').hidden,false);
  const html=$('#panel-history').innerHTML;
  assert.strictEqual((html.match(/class="hcard"/g)||[]).length,30,'only 30 cards');
  assert(html.includes('전체 3006건 중 최근 30건'), 'total count shown: '+html.slice(0,120));
  // 스크롤 위치 유지(주기 갱신)
  $('.drawer-body').scrollTop=123;
  sandbox.renderHistory();
  assert.strictEqual($('.drawer-body').scrollTop,123,'scroll preserved');
  // 닫기 버튼
  $('#drawer-close').dispatch('click');
  assert.strictEqual(sandbox.S.drawer,null);
  await new Promise(r=>setTimeout(r,220));
  assert.strictEqual($('#drawer').hidden,true,'drawer hidden after close');

  // 패널 렌더 실패 격리: renderHistory를 던지게 바꿔도 드로어/닫기 동작
  const realRenderHistory=sandbox.renderHistory;
  sandbox.renderHistory=()=>{ throw new Error('boom'); };
  sandbox.openDrawer('history');
  assert.strictEqual(sandbox.S.drawer,'history');
  assert.strictEqual($('#drawer-title').textContent,'이력');
  $('#btn-menu-off').dispatch('click');
  assert.strictEqual(sandbox.S.drawer,null,'menu-off works despite render failure');
  sandbox.renderHistory=realRenderHistory;
  await new Promise(r=>setTimeout(r,220));

  // 확대 화면: 열기 -> 모달 안 클릭이 캡처 바깥클릭에 가로채이지 않음 -> 닫기
  sandbox.openDrawer('settings');
  assert.strictEqual(sandbox.S.drawer,'settings');
  sandbox.openLive(1);
  assert.strictEqual($('#modal').hidden,false,'modal open');
  assert.strictEqual(sandbox.S.drawer,null,'drawer closed by openLive');
  // 드로어가 열린 상태였다고 가정해도 모달 클릭은 드로어를 건드리지 않는다
  sandbox.S.drawer='settings';
  const captureHandlers=(documentStub.listeners.click||[]).filter(h=>h.capture);
  assert(captureHandlers.length>=1,'capture handler bound');
  captureHandlers.forEach(h=>h.fn({target:$('#modal-close')}));
  assert.strictEqual(sandbox.S.drawer,'settings','modal click ignored by drawer outside-click');
  sandbox.S.drawer=null;
  $('#modal-close').dispatch('click');
  assert.strictEqual($('#modal').hidden,true,'modal closed by close button');
  assert.strictEqual(sandbox.Z.ch,null);

  // 바깥쪽(배경) 클릭으로 닫기
  sandbox.openLive(1);
  $('#modal').dispatch('click',{target:$('#modal')});
  assert.strictEqual($('#modal').hidden,true,'modal closed by backdrop');

  // ESC: 모달만 먼저, 메뉴는 다음 ESC
  sandbox.openDrawer('history');
  sandbox.openLive(1); // openLive가 드로어를 닫으므로 다시 연 상태로 가정
  sandbox.S.drawer='history'; $('#drawer').hidden=false; $('#drawer').classList.add('open');
  const keyHandlers=documentStub.listeners.keydown||[];
  keyHandlers.forEach(h=>h.fn({key:'Escape',target:{tagName:'BODY'}}));
  assert.strictEqual($('#modal').hidden,true,'ESC closes modal first');
  assert.strictEqual(sandbox.S.drawer,'history','ESC leaves drawer for next press');
  keyHandlers.forEach(h=>h.fn({key:'Escape',target:{tagName:'BODY'}}));
  assert.strictEqual(sandbox.S.drawer,null,'second ESC closes drawer');
  await new Promise(r=>setTimeout(r,220));

  // 소리 켜기/끄기 + 볼륨
  sandbox.openLive(1);
  assert.strictEqual($('#audio-toggle').textContent,'소리 켜기');
  assert.strictEqual($('#audio-toggle').disabled,false);
  $('#audio-toggle').dispatch('click');
  await tick(); await tick();
  assert.strictEqual(sandbox.Z.on,true,'audio on');
  assert.strictEqual($('#audio-toggle').textContent,'소리 끄기');
  assert.strictEqual($('#audio-toggle').attrs['aria-pressed'],'true');
  const ws=FakeWebSocket.last;
  assert(ws && ws.url.endsWith('/ws/audio/1'),'audio ws url');
  ws.onmessage({data:JSON.stringify({type:'info',available:true})});
  assert($('#audio-state').textContent.includes('기다리는'),'waiting state');
  ws.onmessage({data:new ArrayBuffer(6)}); // 4의 배수가 아닌 프레임도 안전
  assert.strictEqual(sandbox.Z.bytes,4);
  assert($('#audio-state').textContent.includes('재생 중'),'playing after PCM');
  $('#audio-vol').value='25';
  $('#audio-vol').dispatch('input');
  assert.strictEqual(sandbox.Z.vol,0.25);
  assert.strictEqual(sandbox.Z.gain.gain.value,0.25,'live gain follows volume');
  assert.strictEqual($('#audio-vol-tx').textContent,'25%');
  $('#audio-toggle').dispatch('click');
  assert.strictEqual(sandbox.Z.on,false,'audio off');
  assert.strictEqual($('#audio-toggle').textContent,'소리 켜기');
  assert.strictEqual(ws.closed,true,'ws closed on off');

  // 자동재생 차단: 버튼 원위치 + 이유 표시
  FakeAudioContext.nextState='suspended'; FakeAudioContext.resumeTo=null;
  $('#audio-toggle').dispatch('click');
  await tick(); await tick();
  assert.strictEqual(sandbox.Z.on,false,'blocked audio stays off');
  assert.strictEqual($('#audio-toggle').textContent,'소리 켜기');
  assert($('#audio-state').textContent.includes('막았습니다'),'blocked reason shown');
  FakeAudioContext.nextState='running';

  // 데이터 없음: 3초 타이머를 기다리지 않고 직접 실패 경로 확인(타이머 존재 확인)
  $('#audio-toggle').dispatch('click');
  await tick(); await tick();
  assert.strictEqual(sandbox.Z.on,true);
  assert(sandbox.Z.dataTimer,'no-data timer armed');
  sandbox.audioFail('소리 데이터가 오지 않습니다 — 채널 소리를 확인하고 다시 켜 보세요', sandbox.Z.seq);
  assert.strictEqual(sandbox.Z.on,false);
  assert($('#audio-state').textContent.includes('오지 않습니다'));
  sandbox.closeModal();

  // 업데이트 확인 실패 이유
  fetchImpl=async()=>{ throw new TypeError('Failed to fetch'); };
  await sandbox.checkUpdate();
  assert($('#upd-state').textContent.includes('확인하지 못했습니다'),'update failure shown: '+$('#upd-state').textContent);
  assert($('#upd-state').textContent.includes('서버에 연결하지 못했습니다'));
  // 시간 초과
  fetchImpl=(url,opts)=>new Promise((_,rej)=>{
    opts.signal.addEventListener('abort',()=>{ const e=new Error('aborted'); e.name='AbortError'; rej(e); });
  });
  await assert.rejects(()=>sandbox.fetchJsonTimeout('/api/update/check',{},30),/늦어/);

  // 전체화면 토글 + 라벨
  assert.strictEqual($('#btn-fullscreen').textContent,'전체화면');
  $('#btn-fullscreen').dispatch('click');
  await tick(); await tick();
  assert.strictEqual($('#btn-fullscreen').textContent,'전체화면 끄기');
  assert.strictEqual($('#btn-fullscreen').attrs['aria-pressed'],'true');
  $('#btn-fullscreen').dispatch('click');
  await tick(); await tick();
  assert.strictEqual($('#btn-fullscreen').textContent,'전체화면');

  console.log('NODE_HARNESS_OK');
})().catch(e=>{ console.error(e); process.exit(1); });
'''


def test_frontend_history_modal_audio_fullscreen_update(tmp_path):
    """실제 app.js 함수들을 Node에서 실행해 이력·모달·소리·전체화면을 검증한다.

    윈도우 체크아웃에서는 app.js가 CRLF로 올 수 있어, LF 원본과 CRLF 사본
    모두에서 하네스가 통과해야 한다(v1.1.10 윈도우 빌드 실패 재발 방지).
    """
    node = shutil.which("node")
    if not node:
        import pytest
        pytest.skip("node가 없어 프론트 실행 검증을 건너뜀")
    harness = tmp_path / "harness.js"
    harness.write_text(_NODE_HARNESS, encoding="utf-8", newline="\n")
    crlf_app = tmp_path / "app-crlf.js"
    crlf_app.write_bytes(
        (STATIC / "app.js").read_bytes()
        .replace(b"\r\n", b"\n")
        .replace(b"\n", b"\r\n")
    )
    for app_js in (STATIC / "app.js", crlf_app):
        result = subprocess.run(
            [node, str(harness), str(app_js)],
            capture_output=True, text=True, timeout=30,
        )
        assert result.returncode == 0, result.stdout + result.stderr
        assert "NODE_HARNESS_OK" in result.stdout
