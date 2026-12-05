# SDI 주조정실 출력 감시 v1.0.0

방송 주조정실의 SDI 출력 8채널을 한 화면에서 감시하고, 이상 발생 시 원인 구간을 자동으로 좁혀 알려 주는 프로그램입니다. 캡처 카드 없이 테스트 영상 8개로 전체 동작을 확인할 수 있고, Blackmagic DeckLink Quad 2를 연결하면 설정 전환만으로 실신호 감시로 넘어갑니다.

## 이번 버전의 기능

- **8채널 멀티뷰어(2×4)**: 채널별 영상·타임코드·상태 배지·L/R 오디오 미터, 정상=초록 / 주의=황색 / 장애=적색 1Hz 점멸
- **입출력 계통도 보기**: SBS NET main → Master SW(예비 EMER OUT) → VANC MAIN/SUB → 라우드니스 main/SUB → MUX OUT 흐름에 상태·원인 문구 표시
- **자동 판정**: 블랙(3초)·프리즈(2초)·무신호(1초) 1등급, 무음(2초)·자막 정지(60초) 2등급, 클리핑·라우드니스 경고
- **상·하류 대조**: 8채널 상태를 같은 시각 기준으로 비교해 "어디까지 정상, 어디부터 이상"과 1차 조치를 자동 산출
- **증거 자동 저장**: 장애 전 10초 ~ 후 10초 MP4 클립, 스냅샷, 라우드니스 그래프, 일일 리포트(30일 보관)
- **텔레그램 알림**: 시각·등급 / 지점·증상 / 상·하류 / 판정 / 1차 조치 / 원격 주소 + 스냅샷·20초 클립 발송, chat_id 자동 조회
- **원격 웹**: 사내망 휴대폰·태블릿에서 설치 없이 접속(읽기 전용, 2열/1열 반응형), 접속 QR 표시
- **640×480 컴팩트**: 27인치 모니터 한쪽에 작은 창으로 띄워도 스크롤 없이 8채널 + 판정 배너
- **입력 추상화**: 채널별 `테스트 영상 파일` ↔ `Blackmagic DeckLink SDI` 전환, 장치 검색·포맷(1080i59.94 등) 선택
- **크로스 플랫폼**: Windows(`start_win.bat`) / macOS(`start_mac.command`), launchd 상시 구동 안내

## 설치

Windows: `install_win.bat` → `start_win.bat`
macOS: `./install_mac.command` → `./start_mac.command`

Python 3.10 이상과 `requirements.txt` 패키지가 필요합니다. DeckLink 실신호를 쓰려면 Blackmagic Desktop Video와 `--enable-decklink`로 빌드된 FFmpeg가 필요합니다(README 참고).

## 시험

```bash
python3 -m pytest -q                              # 단위·API
python3 -m pytest tests/test_engine_e2e.py -q     # 8채널 E2E (장애→판정→20초 클립→텔레그램)
```

## 첨부

- `SDI_Monitor_v1.0.0_win.zip` — Windows용 포터블 패키지(소스·샘플 영상·설치/실행 배치·macOS 스크립트 포함)

## 참고

- 채널명(CH1~CH8)은 예시이며 설정 → 채널에서 자유롭게 바꿀 수 있습니다.
- 원격 화면은 기본 읽기 전용입니다. 외부 인터넷에 포트를 열지 마세요.
- 라우드니스는 3초 평균 제곱 기반 근사값입니다(1kHz 기준 오차 0.1dB 이내).
