# SDI 주조정실 출력 감시 (SDI Monitor)

방송 주조정실의 SDI 출력 8채널을 한 화면에서 감시하는 프로그램입니다.
캡처 카드 없이 **테스트 영상 8개**로 전체 기능을 검증·시연할 수 있고, Blackmagic
DeckLink Quad 2를 연결하면 **설정만 바꿔 실신호 감시**로 전환됩니다.

- **PC 화면**: 2×4 멀티뷰어(채널별 영상·타임코드·상태 배지·L/R 오디오 미터) + 하단 장애 판정 배너
- **계통도 화면**: SBS NET main → Master SW/EMER OUT → VANC MAIN/SUB → 라우드니스 main/SUB → MUX OUT 흐름에 상태·원인을 표시
- **모바일/사내망 웹**: 설치 없이 브라우저로 같은 화면(읽기 전용, 2열/1열 반응형)
- **자동 판정**: 블랙·프리즈·무신호(1등급), 무음·자막 정지(2등급), 클리핑·라우드니스(경고)
- **수신 감시(Watchdog)**: 프레임 미수신 1초·수신 스레드 정지 시 즉시 무신호로 표시·알림
- **상류 우선 판정**: 계통 순서(CH1→CH2→CH3→VANC→라우드니스→CH8)에서 가장 먼저 끊긴 지점을 원인으로 낸다
- **증거 자동 저장**: 장애 전 10초 ~ 후 10초 MP4 클립, 스냅샷, 라우드니스 그래프, 일일 리포트
- **텔레그램 알림**: 시각·등급, 지점·증상, 상·하류 대조, 판정, 1차 조치, 원격 주소 + 스냅샷/클립 발송
- **크로스 플랫폼**: Windows와 macOS(Apple Silicon)에서 동일하게 동작

> **v1.0.5** — ① 채널을 클릭하면 **크게 보는 확대 화면**에서 그 채널의 **실시간 소리**를
> PC 스피커로 바로 들을 수 있습니다(소리 켜기/끄기 + 볼륨). ② **계통도**를 다시 그려
> 네모칸 안에는 영상과 양옆 **세로 L/R 레벨 미터**만, 칸 위에는 채널명, 칸 아래에는
> 설명·상태를 두고, **에러는 장애일 때만 칸 중앙**에 뜨게 했습니다. ③ SDI 8채널은 그대로
> 두고 **유튜브·RTMP·RTSP·HLS·로컬 파일을 CH9~CH16 보조 소스**로 붙이고 지울 수 있습니다.
> ④ 맥 `.app`에서 **업데이트 확인이 “GitHub에 연결하지 못했습니다”**로 실패하던 SSL 인증서
> 문제를 certifi로 고쳤습니다. ⑤ 설정에 **저장 폴더(클립·스냅샷·이력) 경로 표시·변경·폴더
> 열기**를 넣었습니다. ⑥ 브라우저 탭이 아니라 **독립 앱 창**(pywebview)으로 뜨고, 창을 닫으면
> 서버·수신 스레드까지 정리해 **바로 다시 실행**됩니다. 자세한 내용은 `RELEASE_NOTES_v1.0.5.md`.

> **v1.0.4** — 화면 위쪽에 **버전 표시(v1.0.4)** 와 **[업데이트 확인]** 버튼을 넣었습니다.
> GitHub 릴리즈의 새 버전을 찾아 릴리즈 노트·내려받기 진행률을 보여 주고, Windows(설치형·
> 포터블)와 macOS(.app)에서 앱이 스스로 설치·교체한 뒤 다시 열립니다. 내려받은 파일은
> SHA-256(없으면 크기)으로 확인하고, macOS는 교체 뒤 `xattr -cr`·`codesign`을 자동으로 다시
> 해 격리 속성 문제를 없앱니다. 처음 설치 안내는 아래
> [맥에서 처음 열 때](#맥에서-처음-열-때--손상되었기-때문에-열-수-없습니다)에 있습니다.
> 자세한 내용은 `RELEASE_NOTES_v1.0.4.md`.

> **v1.0.3** — 입력 선택 화면을 채널별 **입력 종류 한 곳**(테스트 영상 / 로컬 파일 /
> 유튜브·스트림 URL / SDI 보드)으로 바꿨습니다. 종류에 맞는 칸만 보이고 **[적용]을 눌러야**
> 반영됩니다. SDI 보드가 감지되지 않으면 그 선택지와 **전체 SDI 보드** 버튼이 비활성됩니다.
> 소스 전환 시 영상·오디오가 함께 바뀌고, 전환 직후의 가짜 무신호가 사라졌으며, 스트림이
> 끊기면 다시 연결하고 유튜브 주소가 만료되면 저장한 원래 주소로 재해석합니다.
> 장애가 복구되어도 이력의 판정이 “이상 없음”으로 덮어써지지 않습니다.
> 자세한 내용은 `RELEASE_NOTES_v1.0.3.md`.

![멀티뷰어](docs/pc_multiview.png)

![계통도](docs/pc_diagram.png)

![채널 확대 + 실시간 오디오](docs/zoom_audio_v105.png)

채널명·배지는 설정에서 직접 수정하고, 타일을 클릭하면 **확대 화면**에서 그 채널의 소리까지
들을 수 있습니다([소리 켜기] + 볼륨). 계통도 네모칸 안에는 영상과 양옆 세로 L/R 미터가,
칸 위에는 채널명, 칸 아래에는 설명·상태가 있고, 장애일 때만 칸 중앙에 에러 배지가 뜹니다.

> 기본 채널명(CH1~CH8)은 예시입니다. 설정 → 채널에서 실제 감시 지점 이름으로 바꾸세요.

## 빠른 시작

### 설치 파일로 실행 (권장)

[Releases](https://github.com/ju78young/Master-Control-Room/releases)에서 내려받습니다.

| OS | 파일 | 실행 |
|---|---|---|
| Windows 10/11 64bit | `SDI_Monitor-Setup-v1.0.5.exe` | 설치 후 시작 메뉴·바탕화면 아이콘 |
| Windows (설치 없이) | `SDI_Monitor-v1.0.5-windows-portable.zip` | 압축 풀고 `SDI_Monitor.exe` |
| macOS 11+ (Apple Silicon) | `SDI_Monitor-v1.0.5-macos-arm64.dmg` | 열어서 `SDI Monitor.app`을 응용 프로그램으로 |

- 설치형은 프로그램 파일을 Program Files에 넣고, 설정·클립·이력은 `%USERPROFILE%\SDI_Monitor_Data`
  (포터블은 실행 파일 옆 `SDI_Monitor_Data`)에 저장합니다.
- macOS는 서명·공증이 없는 배포라 **처음 한 번은 터미널에서 격리 속성을 풀어야** 합니다.
  아래 [맥에서 처음 열 때](#맥에서-처음-열-때--손상되었기-때문에-열-수-없습니다)를 그대로 따라 하세요.
- 설치 확인: `SDI_Monitor.exe --self-check` (자원·라이브러리·데이터 폴더를 점검)

### 맥에서 처음 열 때 — “손상되었기 때문에 열 수 없습니다”

Apple 개발자 서명·공증 없이 배포하므로, 브라우저로 받은 `.dmg` 안의 앱에는 macOS가
격리 속성(quarantine)을 붙입니다. **처음 한 번만** 아래를 하면 됩니다.

1. `.dmg`를 열고 **SDI Monitor**를 **응용 프로그램(Applications)** 폴더로 끌어다 놓습니다.
2. 터미널(Spotlight → “터미널”)을 열고 아래 한 줄을 붙여넣고 Enter:

   ```bash
   xattr -cr "/Applications/SDI Monitor.app" && codesign --force --deep --sign - "/Applications/SDI Monitor.app"
   ```
3. 이후에는 **앱 안의 [업데이트 확인]** 으로 새 버전을 받으면, 앱이 교체 뒤 `xattr`·`codesign`을
   자동으로 다시 하므로 터미널을 열 필요가 없습니다.

- 앱을 `응용 프로그램` 폴더가 아닌 다른 곳에 두었다면 위 경로만 그 위치로 바꿉니다.
- 이 명령은 앱에 붙은 격리 표시를 지우고 **로컬(ad-hoc) 서명**을 다시 넣는 것입니다. 다른 파일에는
  영향을 주지 않습니다.
- 같은 안내가 앱 안 **업데이트** 창의 “맥(macOS)에서 처음 열 때”에도 접어 두었습니다(명령 복사 버튼 포함).

### 앱에서 자동 업데이트 (v1.0.4~)

화면 오른쪽 위 **v1.0.5** 표시 옆의 **[업데이트 확인]** 을 누릅니다.

![업데이트 창 — 새 버전·릴리즈 노트·내려받기](docs/update_v104.png)

| 단계 | 화면 | 실제 동작 |
|---|---|---|
| 1 | **업데이트 확인** | GitHub `ju78young/Master-Control-Room` 최신 릴리즈를 조회해 현재 버전과 비교합니다. |
| 2 | **내려받기** | OS에 맞는 파일을 임시 폴더에 받고 진행률(%)을 보여 줍니다. SHA-256(또는 크기)을 대조합니다. |
| 3 | **적용하고 재시작** | 앱이 닫힌 **뒤에** 백그라운드 스크립트가 설치·교체하고 새 버전을 다시 엽니다. |

- **Windows 설치형**: `Setup-v*.exe`를 `/VERYSILENT /CLOSEAPPLICATIONS`로 설치합니다. 화면에
  **사용자 계정 컨트롤(UAC)** 창이 뜨면 **예**를 눌러 주세요.
- **Windows 포터블**: `portable.zip`을 풀어 설치 폴더에 덮어쓰고, 설정·클립이 든
  `SDI_Monitor_Data`는 건드리지 않습니다.
- **macOS**: `.dmg`를 `hdiutil attach -nobrowse -readonly`로 붙여 `.app`을 `ditto`로 교체합니다.
  실패하면 백업으로 되돌리고, 성공하면 `xattr -cr` → `codesign --force --deep --sign -` →
  `hdiutil detach` → `open` 순서로 마무리합니다.
- 인터넷이 막힌 사내망에서는 “GitHub에 연결하지 못했습니다”라고만 표시하고 감시는 그대로 계속합니다.
  그때는 릴리즈 페이지에서 파일을 직접 받아 설치하세요.
- 소스에서 실행 중(`python -m sdi_monitor`)이면 자동 적용은 하지 않고 릴리즈 페이지만 안내합니다.
- 업데이트 로그: `runtime/update.log` (설치형·앱은 `~/SDI_Monitor_Data/update.log`).

### 소스에서 실행

#### Windows

```bat
install_win.bat        :: 최초 1회 (Python 3.10+ 필요, .venv 생성 + 패키지 설치)
start_win.bat          :: 실행 — 브라우저가 자동으로 열립니다
```

### macOS (Apple Silicon), 소스 실행

```bash
./install_mac.command   # 최초 1회
./start_mac.command     # 실행
```

터미널에서 직접 실행해도 됩니다.

```bash
python3 -m pip install -r requirements.txt
python3 -m sdi_monitor                 # 0.0.0.0:8080, 브라우저 자동 열기
python3 -m sdi_monitor --port 8090 --no-browser
```

> 처음 실행하면 `runtime/` 폴더가 만들어지고 `samples/ch1.mp4`~`ch8.mp4`가 자동으로
> CH1~CH8에 매핑됩니다. 설정 → 입력에서 다른 폴더의 영상으로 바꿀 수 있습니다.

### 입력 선택 — 채널별 입력 종류

설정 → **입력**에서 채널마다 **입력 종류**를 하나 고릅니다. 고른 종류에 맞는 칸만 보이고,
**[적용]을 눌러야 실제로 바뀝니다**(종류를 고르기만 해서는 바뀌지 않습니다).

| 입력 종류 | 보이는 칸 | 처리 |
|---|---|---|
| 테스트 영상 | (없음) | `samples/chN.mp4` 기본 샘플로 되돌림 |
| 로컬 파일 | 파일 경로 | 경로 확인 후 연결 |
| 유튜브·스트림 URL | 주소 | HLS·RTSP·RTMP·SRT는 그대로, 유튜브/페이지는 yt-dlp로 해석 |
| SDI 보드 | 보드 포트·포맷·장치 | DeckLink 포트별 장치 연결 |

- **SDI 보드가 감지되지 않으면** SDI 보드 선택지와 **전체 SDI 보드** 버튼이 비활성됩니다
  (코드는 그대로 두고 화면에서만 막습니다). 장치 목록·FFmpeg 상태는 **장치 검색**으로 확인합니다.
- 적용하면 입력 패널의 배지·소스명과 멀티뷰어가 **서버 응답과 `/api/state`를 받은 뒤 바로** 갱신됩니다.
- 맨 아래에 **전체 테스트 영상 · 전체 SDI 보드 · 선택 일괄 적용**이 있고, 결과는
  `성공 N건 · 실패 M건`으로 실제 집계해 보여 줍니다.
- 채널별 입력 상태를 **연결 중 / 수신 중 / 끊김 / 오류(사유)** 로 표시합니다(멀티뷰어 타일에도 표시).
- 스트림이 끊기면 연결을 다시 열고, 유튜브 주소가 만료되면 `origin`에 저장한 원래 주소로
  yt-dlp 재해석을 시도합니다(20초 간격).
- **보드 포트**는 기본값이 CH 번호(포트 1→CH1 … 포트 8→CH8)이고 채널별로 바꿀 수 있습니다.
  같은 포트를 두 채널에 배정하면 화면과 응답에 경고가 표시됩니다.

### 채널 소스 — 파일·유튜브·스트림 URL

설정 → 입력의 **소스 불러오기** 칸에 파일 경로 대신 주소를 넣어도 됩니다.

| 넣는 값 | 처리 |
|---|---|
| `D:\영상\ch1.mp4` | 로컬 파일(경로 확인 후 연결) |
| `https://…/live/index.m3u8` | HLS 스트림 그대로 |
| `rtsp://10.0.0.5:8554/main` | RTSP·RTMP·SRT 그대로 |
| `https://www.youtube.com/watch?v=…` | yt-dlp로 실제 스트림 주소를 뽑아 연결 |

채널을 고르지 않고 **8채널 모두**를 고르면 같은 주소가 CH1~CH8에 한 번에 들어갑니다.
유튜브에서 뽑은 주소는 몇 시간 뒤 만료되므로, 그때는 다시 **불러오기**를 누르거나
(원래 페이지 주소는 `runtime/channels.json`의 `origin`에 남습니다) 자동 재해석을 기다리면 됩니다.

## 화면

| 보기 | 설명 |
|---|---|
| 멀티뷰어 | 위 CH1~CH4, 아래 CH5~CH8. 정상=초록, 주의=황색, 장애=적색 + 1Hz 점멸 |
| 계통도 | MAIN 경로(위)와 SUB·예비 경로(아래), MUX OUT이 양쪽을 합쳐 최종 출력 |
| 640×480 | 27인치 모니터 한쪽에 작은 창으로 띄워도 스크롤 없이 8채널 + 배너 확인 |
| 모바일 | `http://<PC IP>:8080` — 세로 화면 2열, 360px 이하 1열, 원격은 읽기 전용 |

채널 타일을 클릭하면 확대(MJPEG)로 보고, 배너의 **20초 클립 재생**을 누르면 장애 구간을
바로 재생합니다. 이력 탭에서 스냅샷·라우드니스 그래프를 열 수 있습니다.

## 채널 이름·소스 바꾸기

설정 → **채널** 탭에서 8개 채널의 제목·부제를 고치면 멀티뷰어·계통도·알림·일일
리포트에 즉시 반영됩니다. 소스는 파일 경로를 직접 넣거나, 폴더를 지정해 파일 이름
순서대로 CH1~CH8에 한 번에 매핑할 수 있습니다(MP4/MOV/MKV/TS).

## 입력 모드 — 테스트 영상 ↔ DeckLink SDI

설정 → **입력** 탭에서 채널별로 **입력 종류**를 골라 **[적용]**을 누릅니다.

1. **FFmpeg 경로**를 지정하거나 비워 두면 자동 탐색합니다.
   (macOS: `brew install ffmpeg` / Windows: ffmpeg.org 빌드, `bin/ffmpeg.exe`에 두면 자동 인식)
2. **장치 검색** → `ffmpeg -sources decklink`와 `ffmpeg -f decklink -list_devices true -i dummy`
   두 출력을 모두 읽어 장치 목록을 만듭니다(`'DeckLink SDI Micro'` 따옴표 형식,
   `[decklink @ 0x..] 'DeckLink SDI Micro'` 로그 접두사 형식, `1) …` 번호 형식,
   `46:00000000:002e0a00 [DeckLink SDI (1)]` hex ID 형식을 모두 지원하며, hex ID는 이름에서 뺍니다).
3. 채널별 **입력 종류 = SDI 보드**, **보드 포트**(기본값 CH 번호), **포맷**(`1080i59.94` 등),
   **장치**를 고르고 **적용**을 누릅니다.
4. 목록에 없는 장치 이름은 **장치명 직접 입력** 칸에 그대로 적고 **적용**을 누릅니다.
5. **전체 SDI 보드**를 누르면 감지된 장치를 포트 1~8에 순서대로 배정합니다(보드 미감지 시 버튼 비활성).

DeckLink 입력에는 `-draw_bars 0`을 적용합니다(ffmpeg이 신호 없음에 컬러바를 만들지 않게 하는
설정입니다). **케이블이 빠졌을 때 실제로 무신호로 판정되는지는 실장비에서 미검증**이며 —
프레임이 계속 올 수도 있어 블랙으로 잡힐 가능성이 있습니다 — 보드 연결 후 첫 시험에서
확인해야 합니다. 무신호/감시 공백 자체의 판정(1초 이상 프레임 없음)은 파일 입력에서 검증되어 있습니다.

실제 연결 시 준비물:

- Blackmagic DeckLink Quad 2 + SDI 케이블 8가닥(75Ω BNC)
- macOS: **Blackmagic Desktop Video** 드라이버 설치(재부팅)
- `-f decklink`가 포함된 FFmpeg (일반 배포판에는 빠져 있는 경우가 있습니다.
  소스 빌드 시 `--enable-decklink`, DeckLink SDK 필요)
- 확인: `python3 -m sdi_monitor.decklink` → 장치·지원 포맷 목록 출력

전환하면 채널마다 ffmpeg 1개가 SDI를 NUT 파이프(rawvideo + PCM 48kHz)로 내보내고,
PyAV가 이를 읽어 영상·오디오를 동시에 분석합니다. 파일 모드와 분석·판정·클립·알림
코드는 완전히 동일합니다.

## 텔레그램 알림

1. 텔레그램에서 **@BotFather** → `/newbot` → Bot Token 발급
2. 봇에게 아무 메시지나 한 번 보낸 뒤, 설정 → 텔레그램의 **최근 메시지에서 조회**를 눌러 Chat ID 선택
3. 알림 등급(1등급만 / 1·2등급 / 경고까지)과 스냅샷·클립 첨부 여부 선택 → **저장**
4. **테스트 문자/사진/클립**으로 확인

장애가 확정되면 계획서 X장 양식으로 발송합니다.

```
[SDI 출력 감시] 22:14:07 · 1등급(즉시)
지점·증상: CH8 MUX OUT — 프리즈 2.4초
상·하류: 이상 CH8 / 정상 CH1~CH7
판정: MUX OUT 최종 출력·송출 입력단 / 온에어 영향 확인 필요
1차 조치: MUX 출력·인코더 입력·케이블 확인, 예비 DMUX 경로 검토
첨부: 클립 20초(mp4) · 스냅샷 · 라우드니스 그래프
원격: http://<PC IP>:8080 — 같은 배너·클립 즉시 열람
```

토큰이 없거나 `mock` 설정이면 실제 발송 대신 `runtime/logs/telegram_mock.jsonl`에
기록합니다(시연·시험용).

## 판정 규칙

| 항목 | 조건 | 등급 |
|---|---|---|
| 블랙 | 평균 휘도 ≤ 16, 3초 이상(표본 간격 보정 — 3초를 넘기지 않음) | 1등급 |
| 프리즈 | 프레임 차분 < 0.5%, 2초 이상 | 1등급 |
| 무신호 | 프레임 미수신 1초 이상 / 수신 스레드 정지(즉시) | 1등급 |
| 무음 | 오디오 ≤ -50 dBFS, 2초 이상(해제는 +6dB·0.5초 유지) | 2등급 |
| 자막 정지 | 자막·키어 영역 변화 없음, 60초 이상 | 2등급 |
| 클리핑 | 피크 ≥ -0.5 dBFS 연속 5샘플, 1분 내 3회 | 경고 |
| 라우드니스 | 목표(-24 LUFS) ±2 벗어남 10초 이상 (무음 중에는 억제) | 경고 |

등급 우선순위는 **1등급 > 2등급 > 경고**입니다. 경고(클리핑·라우드니스)는 1·2등급
판정을 덮어쓰지 않으며, 완전 무음 상태에서는 라우드니스 이탈 경고를 내지 않습니다.

판정은 **측정 + 지속시간**이 모두 만족할 때만 확정하고, 그 순간 8채널 상태를 대조해
원인 구간을 좁힙니다. 장애가 유지되는 동안 다른 채널이 추가로 죽으면 구간 판정을
다시 계산해 갱신합니다.

| 이상 채널 | 원인 구간(판정) |
|---|---|
| CH1 | SBS NET 수신 구간 (하류 전 단 동반 이상은 그 결과로 판단) |
| CH2 (CH1 정상) | Master SW(MAESTRO HD) 또는 그 출력단 |
| CH3 (CH1·CH2 정상) | EMER(예비) 계통 — 온에어 영향 없음(예비 상실) |
| CH4 (CH2 정상) | VANC MAIN 자막 인서터 — VANC SUB 대조 |
| CH5 (CH4 정상) | VANC SUB(예비) — 예비 자막 경로 상실 |
| CH6 (CH2~CH5 정상) | 라우드니스 MAIN 오디오 처리 — SUB와 레벨 대조 |
| CH7 (CH6 정상) | 라우드니스 SUB(예비) |
| CH8 (CH1~CH7 정상) | MUX OUT 최종 출력·송출 입력단 — 온에어 영향 확인 필요 |
| CH4+CH5 | VANC 공통 입력단 |
| CH6+CH7 | 라우드니스 공통 오디오 구간 |
| CH2+CH3 | 스위처 MAIN·EMER 공통 구간 |

8채널이 모두 이상이거나 스위처 아래가 모두 이상이면 VANC를 원인으로 지목하지 않고,
계통 순서에서 가장 먼저 끊긴 상류 지점(CH1 수신 또는 CH2 스위처)을 원인으로 냅니다.

임계값은 `runtime/settings.json`의 `rules`에서 바꿀 수 있습니다.

## 증거·이력

- `runtime/clips/` — 장애 전 10초 ~ 후 10초 MP4 (기본 20초, 보관 30일)
- `runtime/snapshots/` — 확정 순간 스냅샷
- `runtime/graphs/` — 라우드니스 그래프 PNG
- `runtime/incidents/YYYY-MM-DD.json` — 일일 장애 이력(자정에 날짜별로 분리 저장)
- `runtime/reports/YYYY-MM-DD.md` — 일일 리포트(화면 설정 → 오늘 일일 리포트)

웹의 `/media` 경로는 위 `clips`·`snapshots`·`graphs` 폴더만 서빙합니다.
`runtime/settings.json`(텔레그램 토큰 포함)·이력·로그는 어떤 경로로도 열리지 않습니다.

강제 장애 주입으로 생긴 장애는 알림·배너·이력·리포트에 **`[시험]`** 표시가 붙어
실장애와 구분됩니다.

## 상시 구동

### macOS (launchd)

`launchd/com.sdi.monitor.plist`의 경로를 실제 경로로 고친 뒤:

```bash
cp launchd/com.sdi.monitor.plist ~/Library/LaunchAgents/
launchctl load ~/Library/LaunchAgents/com.sdi.monitor.plist
launchctl list | grep sdi        # 상태 확인
tail -f /tmp/sdi_monitor.log     # 로그
```

로그인할 때 자동 시작되고, 프로세스가 죽으면 다시 올라옵니다.

### Windows (작업 스케줄러)

`작업 스케줄러 → 기본 작업 만들기 → 로그온할 때 → start_win.bat` 을 등록하면
조정실 PC가 켜질 때마다 자동 실행됩니다.

## 설정 파일

| 파일 | 내용 |
|---|---|
| `runtime/settings.json` | 텔레그램, 임계값, 클립 길이, 화면 보기, FFmpeg 경로 |
| `runtime/channels.json` | 채널 제목·부제, 소스 경로, 입력 모드(파일/DeckLink)·장치·포맷, 보조 소스(CH9~) |

두 파일은 실행 중에도 화면에서 수정할 수 있고, 삭제하면 기본값으로 돌아갑니다.
설치형·번들로 실행할 때는 번들 대신 사용자 폴더(`%USERPROFILE%\SDI_Monitor_Data`,
macOS `~/SDI_Monitor_Data`)를 씁니다. 경로는 실행 창에 표시되고 `SDI_MONITOR_RUNTIME`
환경변수로 바꿀 수 있고, 화면 **설정 → 저장 폴더**에서도 바꿀 수 있습니다(쓰기 확인 후
바로 적용·위치 기억, [폴더 열기] 제공).

## 배포 빌드

```bash
python3 -m PyInstaller SDI_Monitor.spec --noconfirm --clean   # dist/SDI_Monitor(.app)
```

태그(`v*`)를 푸시하면 GitHub Actions가 Windows·macOS에서 시험을 돌린 뒤
`.exe`(Inno Setup 설치형 + 포터블 ZIP)와 `.dmg`를 만들어 릴리즈에 올립니다.
`build_exe.bat`은 같은 spec을 부릅니다.

## 시험

```bash
python3 -m pytest -q                               # 단위·API·회귀 시험 (약 45초)
python3 -m pytest tests/test_engine_e2e.py -q      # 8채널 E2E: 장애→판정→클립→텔레그램 (약 25초)
python3 -m pytest tests/test_regressions.py -q     # v1.0.1 결함 재발 방지 (약 7초)
python3 -m pytest tests/test_v103.py -q            # v1.0.3 입력·파싱·이력 시험 (약 15초)
python3 -m pytest tests/test_v104.py -q            # v1.0.4 업데이트(버전·자산·해시·스크립트·API)
python3 -m pytest tests/test_v105.py -q            # v1.0.5 확대·오디오·보조 소스·SSL·저장 폴더·창 수명
python3 -m sdi_monitor --self-check                # 번들·설치 점검
```

E2E는 가짜 텔레그램 서버를 띄워 `sendMessage`/`sendVideo` 요청 본문까지 검증합니다.

## 폴더 구조

```
app_entry.py      PyInstaller 진입점(패키지 문맥 유지)
SDI_Monitor.spec  PyInstaller 빌드 정의(.exe·.app)
packaging/        Inno Setup 설치 스크립트·Windows 버전 정보
.github/workflows/release.yml   태그 푸시 → 시험 → .exe·.dmg 빌드 → 릴리즈 업로드
sdi_monitor/
  config.py       채널 정의·설정·입력 모드 저장, 실행 위치별 데이터 폴더
  sources.py      소스 해석(파일·스트림 URL·유튜브 yt-dlp)
  selfcheck.py    설치 점검(--self-check)
  analysis.py     블랙·프리즈·무음·클리핑·라우드니스 판정
  verdict.py      상·하류 대조 규칙(원인 구간·1차 조치)
  channel.py      채널 수신(파일/DeckLink)·강제 장애·분석
  audio.py        확대 화면 실시간 오디오(48kHz PCM 구독·전송)
  desktop.py      독립 앱 창(pywebview)과 종료 정리
  decklink.py     DeckLink 장치 검색·NUT 파이프 수신
  engine.py       장애 확정·증거·알림·리포트
  recorder.py     링 버퍼·클립·스냅샷·그래프
  notifier.py     텔레그램
  updater.py      인앱 업데이트(릴리즈 조회·내려받기·SHA-256·설치 스크립트)
  server.py       FastAPI·WebSocket·MJPEG
  sysenv.py       Windows/macOS 차이(FFmpeg·폰트·프로세스)
static/           PC·모바일 웹 화면
samples/          시연용 8채널 합성 영상(재생성: tools/make_samples.py, ffmpeg 필요)
tests/            pytest
```

## 참고

- 영상은 서버에서 직접 디코딩해 JPEG로 다시 보냅니다(WebSocket 1개, 채널 다중화).
  브라우저는 캔버스에 그리므로 설치·플러그인이 필요 없습니다.
- 외부 인터넷에 포트를 열지 마세요. 사내망(같은 LAN)에서만 쓰고, 원격 조작은 기본
  차단(읽기 전용)입니다. 필요하면 `runtime/settings.json`의 `web.allow_remote_control`로
  허용할 수 있습니다.
- 라우드니스는 BS.1770 K-weighting 없이 3초 평균 제곱으로 근사합니다(1kHz 기준 오차
  0.1dB 이내). 방송 기준 계측이 필요하면 별도 라우드니스 미터로 대조하세요.
