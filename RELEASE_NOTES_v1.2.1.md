# SDI Monitor v1.2.1 — Tailscale 외부 접속 QR 자동 표시

다른 지역·집에서 볼 때 쓰는 **외부 접속 주소**를 설정 화면에 자동으로 띄웁니다.
임시 터널 주소는 껐다 켤 때마다 바뀌고 가끔 끊기지만, **Tailscale**은 한 번 로그인해
두면 **고정 주소(`http://100.x.x.x:8080`)가 바뀌지 않고**, PC를 재부팅해도 알아서 다시
붙으며, **내 계정에 등록된 기기만** 들어올 수 있습니다.

## 이번 판에서 바꾼 것

### 설정 화면에 Tailscale 전용 QR 자동 표시

- 이 PC에서 **Tailscale이 켜져 있으면**, 설정 화면 QR 영역(사내망 QR 옆)에
  **Tailscale 고정 주소 QR**이 자동으로 함께 뜹니다.
- **꺼져 있으면** QR 대신 **"Tailscale 꺼짐"** 안내만 보입니다 — 이 PC에서 Tailscale을
  켜면 전용 QR이 자동으로 뜬다고 알려 줍니다.
- 감지 방법: `tailscale ip -4` 명령을 먼저 보고, 명령이 없으면 인터페이스 주소에서
  Tailscale 대역(**100.64.0.0/10**)을 찾습니다. **Windows·macOS 모두** 동작합니다.
- 기존 **사내망 접속 QR**과 **텔레그램 봇 QR**, 회사 VPN 안내는 그대로입니다.

### 쓰는 법

1. 감시 PC와 폰에 **Tailscale**을 설치하고 **같은 계정**으로 로그인합니다.
2. 설정 화면의 **외부 접속(Tailscale) QR**을 폰으로 찍으면 어디서든 모니터링 화면이 열립니다.
3. 회선이 좁으면 상단 **[절약 모드]**를 함께 쓰세요(채널당 1초 2장, 8채널 4~5Mbps).

## 설치·업데이트

- **v1.0.9 이후 판은 [업데이트 확인]으로 자동 업데이트**됩니다(v1.2.0 → v1.2.1 포함).
  화면 오른쪽 위 **[업데이트 확인]**을 누르면 내려받아 설치까지 자동으로 합니다.
- **macOS 첫 실행**은 서명이 없어 아래 한 줄이 필요합니다.

  ```
  xattr -cr "/Applications/SDI Monitor.app" && codesign --force --deep --sign - "/Applications/SDI Monitor.app"
  ```

- 업데이트가 실패하면 `SDI_Monitor_Data/update.log`를 확인하세요.

## 시험

- `pytest` 전체 통과 — 신규 시험(`tests/test_v121.py`):
  - Tailscale 주소 대역(100.64.0.0/10) 판별, CLI 우선·인터페이스 폴백·꺼짐(None), 10초 캐시
  - `/api/qr`의 tailscale 정보(켜짐/꺼짐), `/api/tailscale/qr` PNG·꺼짐 404
  - 설정 화면 Tailscale QR 칸·"Tailscale 꺼짐" 안내, 기존 QR 유지
- 실제 서버 + Chromium 화면 시험 — Tailscale 켜짐/꺼짐 두 상태의 QR 표시와
  인접 버튼(주소 저장·운영 버튼) 클릭 확인.
