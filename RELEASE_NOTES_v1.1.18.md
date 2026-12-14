# SDI Monitor v1.1.18 — 계통도 실시간 영상 · 지역 방송사 프리셋 · HLS 재생 실패 수정

## 이번 판의 핵심 네 가지

### 1. 계통도 화면이 사진처럼 멈추던 문제 (실시간 영상으로)

- **원인**: v1.1.17에서 브라우저 `<video>` 직접 재생을 넣으면서, `<video>`로 재생 중인
  채널은 `canvas`에 그리지 않도록 건너뛰었습니다. 그런데 **멀티뷰어 타일에는 `<video>`가
  있지만 계통도(입출력 계통도)의 노드 칸에는 `<canvas>`밖에 없습니다.** 그래서 계통도
  화면에서 영상 채널은 **직전 JPEG에서 멈춘 스틸 사진**처럼 보였습니다.
- **수정**: 계통도 보기일 때 `requestAnimationFrame`으로 **`<video>`의 프레임을 노드
  캔버스에 직접 복사**합니다(`ctx.drawImage(video, …)`). 브라우저가 이미 GPU에 올려 둔
  화면을 복사하는 것이라 **CPU 부하가 사실상 0**이고 60fps로 매끄럽게 움직입니다.
- `<video>`가 실제로 그리고 있지 않으면(멈춤·실패·MJPEG 폴백 채널) **항상 JPEG 프레임을
  그립니다** — 이제 어느 경우에도 계통도가 스틸로 굳지 않습니다.
- **듀얼 모니터 계통도 전용 창**(`?view=diagram&dual=1`)도 같은 화면 코드라 함께 고쳐졌습니다.

### 2. 유비씨(UBC) 등 HLS가 "재생 실패"로 뜨던 문제

- **원인**: 지역방송 온에어 주소는 대부분 **2단 구조**입니다.
  `index.m3u8`(마스터) → `1_2/index.m3u8?tkn=…`(화질별 하위) → `seg001.ts`(세그먼트).
  그런데 프록시가 **하위 플레이리스트까지 세그먼트용 주소(`/seg`)로** 바꿔 보냈습니다.
  hls.js는 그것을 그냥 미디어 파일로 읽어 버려 안쪽 `.ts` 주소를 풀지 못했고,
  화면에는 **"HLS 재생 실패"** 만 남았습니다.
- **수정**: 하위 플레이리스트(`.m3u8`·`.m3u`)는 **`/api/ch/{ch}/stream`** 으로, 세그먼트와
  키(`.ts`·`.m4s`·키 파일)는 **`/api/ch/{ch}/seg`** 로 나눠 보냅니다. 하위 플레이리스트는
  다시 한 번 주소가 바뀌므로 안쪽 세그먼트까지 끝까지 이어집니다.
- 시험은 **로컬 HTTP 서버로 만든 진짜 3단 HLS**(마스터 → 하위 → 세그먼트 + AES 키)로
  프록시를 끝까지 따라가며 바이트가 그대로 오는지 확인했습니다.

### 3. KBC·KNN이 "자동재생 차단"으로 검게 멈추던 문제

- **원인**: 앱 창(맥 WebKit / 윈도우 WebView2)에서 12개 채널의 `<video>.play()`를 **한꺼번에**
  부르면 미디어 파이프라인이 감당하지 못해 뒤쪽이 거절됩니다.
- **수정**:
  - `<video muted playsinline autoplay preload="auto">` — `el.muted`뿐 아니라
    **DOM 속성(`muted`·`playsinline`·`webkit-playsinline`)까지** 박아 둡니다(WebKit 필수 조건).
  - 재생 시작을 **한 채널씩 70ms 간격**으로 미룹니다(`setTimeout` 시차).
  - 그래도 막히면 **검은 화면으로 두지 않습니다** — 곧바로 `<video>`를 숨기고
    **캔버스(MJPEG)로 화면을 보여 주며**, 타일에 `MJPEG로 보는 중 — 누르면 영상 재생` 안내가 뜹니다.
  - **화면을 한 번 누르면**(사용자 제스처) 막혔던 채널들이 다시 `<video>`로 재생됩니다.
    (WebKit은 실제 클릭 뒤에는 재생을 허용합니다.)

### 4. 멀티뷰어 버벅임 — 이중 전송 제거

- **원인**: `<video>`로 이미 재생 중인 채널에도 서버 `/ws/video`가 초당 15~30장의 **고용량
  JPEG를 계속 밀어 넣어** 브라우저 수신 큐가 밀렸습니다(같은 화면을 두 번 받는 셈).
- **수정**:
  - `<video>`로 보는 채널은 `/ws/video`가 **1초에 한 장만**(상태·폴백 확인용) 보냅니다.
  - 파이썬 워커도 그동안 **JPEG는 4fps, 장애 판정은 4fps까지만** 돌아 색변환·압축·분석 부하가 줄어듭니다
    (판정 프로파일은 종전과 같은 360p·5fps를 유지하고, 20초 클립도 4fps로 충분히 남습니다).
  - 재생이 시작되면 20초 하트비트를 기다리지 않고 **바로 서버에 알립니다.**

## 그 밖에

### 5. 기본 저장 목록(프리셋)을 지역 방송사로

| 태그 | 이름 | 주소 |
|---|---|---|
| TV | UBC 울산방송 | `https://stream.ubc.co.kr/hls/ubctvstream/index.m3u8` |
| TV | 대구방송 TBC | `http://tbcstream.tbc.co.kr:1935/live/tv_500.stream/playlist.m3u8` |
| TV | KNN 부산경남 | `https://vod.knn.co.kr/knntv/tv/playlist.m3u8` |
| TV | KBS 뉴스 24 | `https://www.youtube.com/watch?v=1bXy_2v4y9w` |
| TV | JCN 울산중앙방송 | `https://jcntv.co.kr/onair.html` |
| TV | KBC 광주방송 | `https://vod.ikbc.co.kr/KBCTV/tv/playlist.m3u8` |
| TV | G1 강원민방 | `https://media.g1tv.co.kr/live/_definst_/tv.stream/playlist.m3u8` |
| 라디오 | 울산MBC 표준FM | `https://5ddfd163bd00d.streamlock.net/STDFM/STDFM/playlist.m3u8` |
| 라디오 | 울산MBC FM4U | `https://5ddfd163bd00d.streamlock.net/FM4U/FM4U/playlist.m3u8` |
| 라디오 | UBC GreenFM | `http://stream.ubc.co.kr:1935/live/greenfmstream/playlist.m3u8` |
| 통합 | 웹라디오 포털 | `https://radio.bsod.kr` |

- 종전과 같이 **[✏️ 수정]으로 언제든 이름·주소를 고치고, [삭제]·[추가]할 수 있습니다**
  (고친 내용은 `settings.json`에 저장되어 앱을 껐다 켜도 그대로).
- **KBS 뉴스 24·JCN 울산중앙방송**은 방송사가 **플레이어 페이지**로만 공개하는 주소라
  앱이 영상을 직접 열지 못합니다(MJPEG 시도 후 무신호). 방송사가 공개하는 **HLS(.m3u8)
  주소를 [✏️ 수정]으로 넣으면** 바로 재생됩니다.
- **대구방송 TBC·KNN**은 방송사 사정으로 주소가 자주 바뀝니다. 열리지 않으면
  **[✏️ 수정]으로 새 주소를 넣어 주세요**(울산MBC·UBC·KBC·G1은 확인된 주소입니다).

## 설치·업데이트

- **v1.0.9 이후 판은 [업데이트 확인]으로 자동 업데이트**됩니다(v1.1.17 → v1.1.18 포함).
- **macOS 첫 실행**은 서명이 없어 아래 한 줄이 필요합니다.

  ```
  xattr -cr "/Applications/SDI Monitor.app" && codesign --force --deep --sign - "/Applications/SDI Monitor.app"
  ```

- 문의·문제: 화면 오른쪽 위 **[업데이트 확인]** → 실패하면 `SDI_Monitor_Data/update.log`를 확인하세요.

## 시험

- `pytest` 전체 통과(신규 22건 — HLS 3단 프록시·계통도 영상 코드·자동재생 시차/폴백·전송량 감축·프리셋).
- 실제 브라우저(Playwright)로 **계통도 노드 캔버스가 1초에 여러 번 갱신되는지(픽셀 변화)**,
  **프리셋 목록 노출·탭 시 주소 입력**, **자동재생 차단 시 캔버스 폴백 → 클릭 후 재생**을 확인했습니다.
