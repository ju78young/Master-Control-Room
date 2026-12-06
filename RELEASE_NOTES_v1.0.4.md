# SDI 주조정실 출력 감시 v1.0.4

화면 위쪽에 **현재 버전 표시**와 **[업데이트 확인]** 버튼을 넣고, GitHub 릴리즈에서 새 버전을
찾아 **앱 안에서 내려받아 설치·재실행**까지 하게 했습니다. macOS에서는 받은 앱의 격리 속성
(`xattr`)을 지우고 ad-hoc 서명(`codesign`)을 다시 하므로, 처음 한 번만 터미널로 풀어 두면
이후 업데이트는 터미널 없이 됩니다. 감시·판정·알림·입력 등 기존 동작은 바뀌지 않았습니다.

## 1. 인앱 자동 업데이트 (Windows·macOS)

- 헤더 오른쪽에 **`v1.0.4`** 표시와 **[업데이트 확인]** 버튼. 창을 열면 지금 버전·설치 형태
  (윈도우 설치형 / 포터블 / macOS 앱 / 소스 실행)를 보여 줍니다.
- **확인**: `ju78young/Master-Control-Room`의 최신 릴리즈를 조회해 현재 버전과 비교합니다.
  새 버전이 있으면 릴리즈 노트와 받을 파일 이름·크기를, 없으면 “최신 버전입니다”를 표시합니다.
- **내려받기**: `.part` 파일로 받고 진행률(%)·받은 용량을 보여 줍니다. 끝나면 **SHA-256**을
  대조합니다(GitHub 자산 해시 → 릴리즈의 `SHA256SUMS-*.txt` → 둘 다 없으면 크기만 확인).
  해시가 다르면 받은 파일을 지우고 중단합니다.
- **적용하고 재시작**: 앱이 **완전히 끝난 뒤에** 도는 백그라운드 스크립트가 설치·교체하고
  새 버전을 다시 엽니다(자기 자신을 덮어쓰는 자폭 방지).

### Windows

- 설치형: `SDI_Monitor-Setup-v*.exe`를 `/VERYSILENT /SUPPRESSMSGBOXES /NORESTART
  /CLOSEAPPLICATIONS /RESTARTAPPLICATIONS`로 설치합니다. UAC 창이 뜨면 **예**를 눌러 주세요.
- 포터블: `SDI_Monitor-v*-windows-portable.zip`을 임시 폴더에 풀어 설치 폴더에 덮어씁니다.
  설정·클립이 든 `SDI_Monitor_Data`는 **건드리지 않습니다**(`robocopy /XD`).
- 설치 스크립트는 PowerShell로 만들고 앱과 분리된 프로세스로 띄웁니다. 진행 로그는
  `%USERPROFILE%\SDI_Monitor_Data\update.log`.

### macOS (Apple Silicon)

- `SDI_Monitor-v*-macos-arm64.dmg`를 받아 `hdiutil attach -nobrowse -readonly`로 붙이고,
  `ditto`로 `SDI Monitor.app`을 교체합니다. 교체 전에 백업을 만들어 실패하면 **되돌립니다**.
- 교체 뒤 `xattr -cr "<앱>"` → `codesign --force --deep --sign - "<앱>"` → `codesign --verify` →
  `hdiutil detach` → `open` 순서로 마무리합니다. `/Applications`에 쓸 권한이 없으면
  `~/Applications`로 설치하고 로그에 남깁니다.
- 로그: `~/SDI_Monitor_Data/update.log`.

## 2. 맥 첫 실행 안내 (문서·화면·릴리즈)

- **README**: “맥에서 처음 열 때 — 손상되었기 때문에 열 수 없습니다” 절에
  ①`.dmg` → 응용 프로그램으로 복사 ②터미널에서
  `xattr -cr "/Applications/SDI Monitor.app" && codesign --force --deep --sign - "/Applications/SDI Monitor.app"`
  ③이후에는 앱의 [업데이트 확인]으로 터미널 없이 — 를 적었습니다.
- **앱 안 업데이트 창**: 같은 안내를 접이식으로 넣고 **명령 복사** 버튼을 붙였습니다.
- 릴리즈 본문에도 같은 안내를 넣었습니다.

## 3. API

| 경로 | 하는 일 |
|---|---|
| `GET /api/update/check` | 최신 릴리즈 조회 — `has_update`, `latest`, `notes`, `asset` |
| `GET /api/update/status` | 진행률·상태(`downloading`/`ready`/`applying`/`error`)·확인 결과 |
| `GET /api/update/info` | 현재 버전·설치 형태(자동 적용 가능 여부) |
| `POST /api/update/download` | 내려받기 시작(백그라운드) |
| `POST /api/update/apply` | 설치 스크립트 실행 · 앱 재시작(`?dry=1`은 실행 없이 스크립트 경로만) |

- 내려받기·적용은 **조정실 PC(로컬 화면)** 에서만 됩니다. 원격(휴대폰·사내망) 화면은 읽기 전용
  정책을 그대로 따릅니다.
- 인터넷이 막혀 있으면 확인이 실패해도 예외 없이 사유만 표시하고 감시는 계속합니다.

## 4. 빌드·릴리즈

- GitHub Actions가 Windows `.exe`(설치형)·포터블 `.zip`과 macOS `.dmg`를 만들어 올립니다.
- 릴리즈에는 `SHA256SUMS-windows.txt`·`SHA256SUMS-macos.txt`도 함께 올렸습니다(자산의 sha256
  digest로 생성). 앱은 GitHub 자산 digest를 첫 번째, 이 파일을 두 번째 확인 수단으로 씁니다.

## 5. 시험

- `pytest`: 기존 119건 + v1.0.4 시험(`tests/test_v104.py`) 전부 통과.
- 새 시험 범위: 버전 비교, 플랫폼별 자산 선택(설치형/포터블/dmg), SHA256SUMS 파싱,
  해시·크기 불일치 거부, 내려받기 진행률, Windows·macOS 설치 스크립트 생성(경로 따옴표 포함),
  API 응답, 화면 요소(버전·업데이트 버튼·안내 문구).
- 화면은 실제 Chromium으로 서버에 접속해 헤더 버튼·업데이트 창·맥 안내·새 버전 표시를 확인하고
  스크린샷을 남겼습니다.

## 6. 아직 검증하지 않은 것 (미검증)

- **실제 Windows PC에서의 설치·재실행**, UAC 승인 흐름.
- **실제 macOS에서의 dmg 교체·재서명·재실행**(이 작업 환경은 Linux라 스크립트를 실제로 돌리지
  못했고, 생성 내용과 분기만 시험했습니다).
- 인터넷이 실제로 막힌 사내망에서의 확인 실패 표시.
- 100MB급 릴리즈 자산의 실제 다운로드 시간·진행률(소용량 파일로만 시험).
