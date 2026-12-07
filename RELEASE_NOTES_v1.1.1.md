# SDI Monitor v1.1.1 — FFmpeg를 앱 안에 넣고, 맥 파일 창을 고쳤습니다

두 가지를 고쳤습니다. **① FFmpeg를 앱에 함께 넣어 따로 설치하지 않아도 되게**,
**② macOS 파일 선택 창에서 영상이 회색으로 막히던 문제**입니다.

기존 v1.1.0의 감시·판정·클립·알림·파일 찾기·텔레그램·자동 업데이트 동작은 그대로입니다.

---

## 1) FFmpeg 내장 — 설치만 하면 바로 돕니다

- v1.1.0까지는 FFmpeg가 없으면 설정 → 입력의 **장치 검색**에서
  `FFmpeg를 찾지 못했습니다. 설정에서 FFmpeg 경로를 지정하거나 PATH에 추가하세요`가
  떴고, SDI 보드를 쓰려면 `brew install ffmpeg`(macOS)나 수동 설치가 필요했습니다.
- 이제 **앱 안에 FFmpeg 정적 바이너리가 함께 들어 있습니다**(`imageio-ffmpeg` 배포본,
  Windows x64·macOS Apple Silicon·Linux). `.exe`·`.dmg`를 설치하면 끝이고, brew도,
  환경변수도, PATH 설정도 필요 없습니다.
- 찾는 순서(앞이 이깁니다):

  | 순서 | 위치 | 설명 |
  |---|---|---|
  | 1 | 설정 → 입력 → **FFmpeg 경로** | 직접 지정한 경로(가장 세다) |
  | 2 | 환경변수 `SDI_MONITOR_FFMPEG` | 시험·현장용 임시 지정 |
  | 3 | 앱 폴더 `bin/ffmpeg` | 별도로 넣어 둔 바이너리(있으면) |
  | 4 | PATH의 `ffmpeg` | 사용자가 설치한 빌드 |
  | 5 | **앱에 묶인 FFmpeg** | 이번에 추가 — 없으면 여기서 찾는다 |
  | 6 | 일반 설치 경로 | `/opt/homebrew/bin`, `/usr/local/bin`, `C:\ffmpeg\bin` 등 |

- 화면 확인: `GET /api/system/ffmpeg` — 지금 쓰는 FFmpeg의 **경로·출처·버전**을 돌려줍니다.
  설치 점검(`--self-check`)에도 **`FFmpeg(영상·SDI)`** 항목이 들어가, 묶인 바이너리가
  실제로 실행되는지(`ffmpeg -version`)까지 확인합니다. 빌드 CI가 이 점검을 통과해야
  배포되므로 “묶었는데 안 도는” 파일이 나가지 않습니다.

### SDI 보드(DeckLink)는 다릅니다 — 여기만 풀 FFmpeg가 필요합니다

- `imageio-ffmpeg`의 정적 빌드에는 **`--enable-decklink`가 없습니다.** 그래서 이 FFmpeg로는
  **DeckLink SDI 보드 입력을 열 수 없습니다.**
- 대신 안내 문구를 정확히 나눴습니다. 보드가 없을 때 v1.1.0은 “FFmpeg를 찾지 못했습니다”로
  보였지만, 이제는 **`앱에 함께 들어 있는 FFmpeg(간이 빌드)에는 DeckLink 입력이 없습니다.
  로컬 파일·유튜브·RTMP 감시는 이 FFmpeg로 그대로 됩니다. SDI 보드를 감시하려면
  --enable-decklink로 빌드된 FFmpeg를 … FFmpeg 경로 칸에 지정하세요`** 로 나옵니다.
- 즉 **테스트 영상·로컬 파일·유튜브/RTMP 감시는 아무 설치 없이** 되고, **실제 SDI 보드를
  붙이는 조정실 PC에서만** DeckLink 지원 FFmpeg 경로를 한 번 지정하면 됩니다.
- 참고: 로컬 파일·URL 재생은 원래 OpenCV(`cv2.VideoCapture`)가 자체 FFmpeg로 디코딩하므로
  FFmpeg 미설치와 무관하게 동작했습니다. 이번 내장은 **SDI(DeckLink) 경로와 장치 검색**,
  그리고 ffmpeg 실행이 필요한 보조 기능을 위한 것입니다.

## 2) macOS 파일 선택 창 — 영상이 회색으로 막히던 문제

- v1.1.0에서 맥 [📁 파일 찾기]를 누르면 창은 뜨는데 **영상 파일이 회색이라 고를 수 없었습니다.**
- 원인은 두 가지였습니다.
  1. **pywebview(macOS WebKit)** 쪽: `file_types`를 `영상 파일 (*.mp4;*.mov;…)` 문자열로 넘기면
     pywebview가 이를 `NSOpenPanel.setAllowedFileTypes`로 바꿔 적용하는데, 이 API는 macOS 12+
     에서 폐기되어 필터가 어긋나면 **모든 파일이 막힙니다.**
  2. **osascript 대체 경로**: `choose file of type {"mp4","mov",…}` 는 확장자가 아니라
     **UTI·4글자 형식**을 받습니다. 확장자를 넘기면 조건에 맞는 파일이 없어 창 안이 전부 회색이
     됩니다.
- 수정:
  - **macOS에서는 확장자 필터 없이** 창을 엽니다(모든 파일 선택 가능). 고른 뒤 앱이
    확장자를 확인해, 영상이 아닌 파일이면 `영상 확장자가 아닌 파일도 있습니다: … — 그래도
    그대로 넣었습니다`라고 알려 줍니다(막지 않고 알림).
  - osascript 스크립트에서 **`of type`을 제거**하고, 시작 폴더(`default location`)와
    **여러 개 선택**은 그대로 유지합니다.
  - 필터 문자열이 `video + all`로 합쳐지며 `*.mp4;…;*`가 되던 조합도 `*`로 정리했습니다.
  - 영상 확장자 목록에 `webm`·`wmv`·`flv`·`mpg`·`mpeg`·`m2ts`·`mts`·`mxf`·`3gp`를 더했습니다.
  - Windows는 `*.mp4;*.mov` 필터가 그대로 동작하므로 **기존 필터를 유지**합니다.
- 화면: 고른 파일이 영상이 아니면 [📁 파일 찾기] 아래 안내 줄에 그 사실이 표시됩니다.

---

## 설치 · 업데이트

### Windows

| 무엇 | 파일 | 방법 |
|---|---|---|
| 설치형(권장) | `SDI_Monitor-Setup-v1.1.1.exe` | 실행 → 다음 → 설치 |
| 설치 없이 | `SDI_Monitor-v1.1.1-windows-portable.zip` | 풀고 `SDI_Monitor.exe` |

### macOS 11+ (Apple Silicon) — 처음 설치할 때 한 번만 터미널 명령

1. `.dmg`(`SDI_Monitor-v1.1.1-macos-arm64.dmg`)를 열고 **`SDI Monitor`** 를
   **응용 프로그램(Applications)** 폴더로 끌어다 놓습니다.
   - `.dmg` 안에서 바로 더블클릭하면 서명이 풀리지 않아 `손상되었기 때문에 열 수 없습니다`
     가 뜹니다. **반드시 응용 프로그램 폴더로 먼저 복사**하세요.
2. 터미널을 열고 아래 **한 줄**을 붙여넣고 실행합니다(앱 이름은 실제 번들 이름
   **`SDI Monitor.app`** 입니다).

   ```bash
   xattr -cr "/Applications/SDI Monitor.app" && codesign --force --deep --sign - "/Applications/SDI Monitor.app"
   ```

   - `xattr -cr` : 내려받을 때 붙는 격리 표시를 지웁니다.
   - `codesign --force --deep --sign -` : 로컬(ad-hoc) 서명을 다시 겁니다.
   - 앱을 `응용 프로그램`이 아닌 다른 폴더에 두었다면 위 경로만 그 위치로 바꿉니다.
3. 이제 **SDI Monitor** 를 더블클릭하면 열립니다.
4. 이후 새 버전은 앱 안 **[업데이트 확인]** 으로 받습니다 — 앱이 교체 뒤 `xattr`·`codesign`을
   **자동으로** 다시 해 주므로 터미널을 다시 열 필요가 없습니다.

> 첫 실행 안내는 앱 화면과 `README.md`에도 같은 내용이 들어 있습니다.

---

## 검증

- `pytest` 전체 통과(신규 `tests/test_v111.py` 포함). Playwright 화면 시험 통과.
- `--self-check`에 **FFmpeg 항목** 추가 — 묶인 바이너리가 실제 실행되는지 확인.
- GitHub Actions `windows`·`macos`·`release` 잡 결과와 릴리즈 자산(`.exe`·`.zip`·`.dmg`)
  내려받기(HTTP 200)를 확인합니다.
- **이 환경에서 직접 확인하지 못한 것**: 실제 macOS 창에서의 클릭 동작(코드·계약 시험만),
  실제 DeckLink 보드 수신, 실제 맥 런타임에서 묶인 FFmpeg 실행(빌드 CI의 `--self-check`
  기록으로 대신 확인).
