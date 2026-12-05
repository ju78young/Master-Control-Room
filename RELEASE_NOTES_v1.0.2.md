# SDI 주조정실 출력 감시 v1.0.2

계통도 화면을 **도면처럼** 다시 그리고, 상단 보기를 큰 세그먼트 토글로 바꿨습니다.
채널 소스에 **유튜브·스트림 URL**을 바로 넣을 수 있게 했고, 이제 GitHub Actions가
Windows 설치형 `.exe`와 macOS `.dmg`를 자동으로 빌드해 이 릴리즈에 올립니다.

## 1. 계통도(입출력 도면) 화면

- 카드 사이에 **화살표 전용 홈**을 두어, 화살표가 카드에 묻히지 않고 도면처럼 보입니다.
  - MAIN 경로: `CH1 → CH2 → CH4 → CH6 → CH8`
  - 예비/SUB 경로: `CH2 ↘ CH3 → CH5 → CH7 → CH8`
- 화살표를 **굵고 밝은 SVG** 로: 정상 MAIN은 밝은 녹색, 예비·SUB은 청록,
  주의는 노랑, 장애 구간은 **굵은 빨간색 + 발광**. 신호 방향을 보여 주는 흐름 점선이 흐릅니다.
- `MAIN`·`예비`·`SUB` **분기 라벨**을 화살표 위에 선명하게 표시하고, 좌하단에
  `정상 흐름 / 주의 / 장애 구간` **범례**를 붙였습니다.
- 위(MAIN)·아래(예비·SUB) 계통 띠를 옅게 깔아 두 경로를 한눈에 구분합니다.
- 채널 카드는 내용 높이에 맞춰 줄이고 영상 미리보기를 작게 넣어, 화살표와 상태가
  먼저 보이도록 했습니다. (휴대폰은 2열 카드 목록으로 바뀝니다.)

## 2. 보기 선택 (2×4 멀티뷰어 ↔ 입출력 계통도)

- 상단 가운데의 **큰 세그먼트 토글**로 언제든 바꿉니다. 아이콘 + 두 줄 설명
  (`2×4 멀티뷰어 / 8채널 실시간 영상`, `입출력 계통도 / 화살표 신호 흐름`).
- **단축키 1·2** 로도 전환됩니다.
- 고른 보기는 기기의 `localStorage`에 저장되어 **새로고침해도 그대로** 유지됩니다
  (다른 PC·휴대폰 화면은 바뀌지 않습니다). 상단 제목도 보기에 맞춰 바뀝니다.

## 3. 채널 소스 — 파일·유튜브·스트림 URL

설정 → 입력의 **소스 불러오기** 한 칸에서:

| 입력 | 처리 |
|---|---|
| `D:\영상\ch1.mp4` | 로컬 파일 |
| `https://…/live/index.m3u8` | HLS 그대로 |
| `rtsp://…`, `rtmp://…`, `udp://…`, `srt://…` | 스트림 그대로 |
| `https://www.youtube.com/watch?v=…` | yt-dlp로 실제 스트림 주소를 뽑아 연결 |

- 채널을 골라 하나씩, 또는 **8채널 모두**를 골라 한 번에 넣을 수 있습니다.
- 8채널 일괄은 같은 주소를 한 번만 해석해 모두에 적용합니다(요청 안에서 캐시).
- 유튜브에서 뽑은 주소는 몇 시간 뒤 만료됩니다. 원래 주소는 `channels.json`의 `origin`에
  남으므로, 그때 **불러오기**를 한 번 더 누르면 됩니다.
- `yt-dlp>=2024.1`을 requirements에 추가해 설치형·`.app` 번들에도 함께 들어갑니다.

## 4. 배포 — `.exe` · `.dmg` 자동 빌드

- `.github/workflows/release.yml`: `v*` 태그 푸시(또는 수동 실행) → Windows·macOS에서
  `pytest` 통과 확인 → 빌드 → 릴리즈 자산 업로드.
- **Windows**: PyInstaller onedir `dist/SDI_Monitor/` → Inno Setup
  `SDI_Monitor-Setup-v1.0.2.exe` + 포터블 `SDI_Monitor-v1.0.2-windows-portable.zip`
- **macOS(Apple Silicon)**: PyInstaller `SDI Monitor.app`(Info.plist, ad-hoc 서명) →
  `hdiutil` → `SDI_Monitor-v1.0.2-macos-arm64.dmg`
- 설치 위치가 읽기 전용(Program Files, `/Applications`)이어도 동작하도록 데이터 폴더를
  실행 파일 옆 → 사용자 홈(`SDI_Monitor_Data`) 순으로 잡습니다.
- 실행 파일에 `--self-check`(자원·라이브러리·데이터 폴더 점검)와 `--version`을 추가했고,
  빌드 후 CI가 실제로 `--self-check`를 돌려 "파일만 나오고 실행은 안 되는" 경우를 막습니다.

## 5. 기타

- 채널별 입력 모드를 바꿔도 `origin`(원래 URL)이 지워지지 않습니다.
- 시험 90건(소스 해석·묶음 경로·설치 점검 시험 17건 추가).
- 화면 그림 `docs/pc_diagram.png`, `docs/pc_multiview.png`, `docs/mobile.png` 갱신.

---

## 설치

| OS | 파일 |
|---|---|
| Windows 10/11 64bit | `SDI_Monitor-Setup-v1.0.2.exe` |
| Windows (설치 없이) | `SDI_Monitor-v1.0.2-windows-portable.zip` |
| macOS 11+ (Apple Silicon) | `SDI_Monitor-v1.0.2-macos-arm64.dmg` |

- macOS는 서명·공증이 없어 처음 열 때 **우클릭 → 열기**로 허용해야 합니다.
- 설정·클립·이력: `%USERPROFILE%\SDI_Monitor_Data` (포터블은 실행 파일 옆), macOS `~/SDI_Monitor_Data`
