# IP 입력으로 추가 채널 받기 + SDI → IP 변환 가이드 (v1.1.5)

이 프로그램은 SDI 8채널(CH1~CH8)에 더해 **IP/파일 소스 8채널(CH9~CH16)** 을
추가 채널로 받을 수 있다. 최대 16채널까지만 지원한다(24~32채널 확장은 없다).
IP 입력 채널에도 SDI 채널과 같은 10가지 장애 판정(무신호·블랙·프리즈·무음·
자막 정지·로고 없음·클리핑·음량·화면깨짐·포맷 변경)이 그대로 적용된다.

> NDI 입력은 v1.1.5에서 **빼기로 결정**했다. NDI 소스를 받아야 하면
> 아래 방법으로 NDI를 RTSP/SRT로 바꿔서 넣으면 된다.

## 1. 프로그램에서 IP 채널 추가하기

1. 웹 화면 상단 메뉴 → **[입력]** → **[+ 보조 소스 추가]**.
2. 종류에서 **URL(스트림)** 을 고르고 주소를 넣는다.
   - RTSP: `rtsp://192.168.0.10:554/live`
   - SRT: `srt://192.168.0.10:9000` (리스너/콜러는 주소에 따라)
   - HLS: `https://.../live.m3u8`
   - RTMP: `rtmp://192.168.0.10/live/stream`
   - UDP/RTP: `udp://239.0.0.1:5000`, `rtp://192.168.0.10:5004`
   - 로컬 파일도 추가 채널로 쓸 수 있다.
3. [적용]을 누르면 CH9부터 순서대로 추가된다. 채널 이름은 **[채널]** 탭에서 바꾼다.

참고: IP 스트림은 네트워크 지연·지터가 SDI보다 크다. 판정 기준(설정 →
장애 기준)은 SDI와 같은 값을 쓰되, 현장에서 오판이 나오면 기준을 조금
느슨하게 조정한다. 자세한 기준은 설정 화면의 장애 기준 표를 본다.

## 2. SDI 신호를 IP 스트림으로 바꾸는 방법

SDI 출력을 이 프로그램의 IP 입력으로 넣으려면, SDI를 먼저 RTSP/SRT로
바꿔 주는 장치가 하나 필요하다. 방법 3가지 중 현장에 맞는 것을 고른다.

### 방법 A. ffmpeg으로 DeckLink 입력을 받아 RTSP/SRT로 내보내기 (무료)

DeckLink 카드가 꽂힌 PC에서 ffmpeg만으로 변환한다. SDI 입력 1개를
RTSP 1개로 내보내는 예시다.

```bash
# DeckLink 입력 확인 (입력 장치 목록)
ffmpeg -f decklink -list_devices 1 -i dummy

# SDI 1번 입력 → RTSP (MediaMTX 등 RTSP 서버로 푸시)
ffmpeg -f decklink -i "DeckLink Quad (1)" \
  -c:v libx264 -preset veryfast -tune zerolatency -b:v 8M \
  -c:a aac -b:a 128k -f rtsp rtsp://127.0.0.1:8554/sdi1

# SDI 1번 입력 → SRT 리스너 (이 프로그램이 srt://주소:9000 으로 받는다)
ffmpeg -f decklink -i "DeckLink Quad (1)" \
  -c:v libx264 -preset veryfast -tune zerolatency -b:v 8M \
  -c:a aac -b:a 128k -f mpegts "srt://:9000?mode=listener"
```

- DeckLink 장치 이름은 `-list_devices 1` 결과와 정확히 같아야 한다.
- 여러 채널이면 ffmpeg을 채널 수만큼 띄우거나, `-map`으로 나눈다.
- **현장 확인 필요**: DeckLink 입력 장치 이름·포맷(1080i/1080p)은 현장
  카드·신호에 따라 다르다. 실기에서 확인하고 위 명령의 장치 이름을 바꾼다.

### 방법 B. MediaMTX 같은 서버를 거치는 방법 (무료, 여러 곳에 나눠주기 좋을 때)

[MediaMTX](https://github.com/bluenviron/mediamtx)를 같은 PC나 사내
서버에 띄우면, ffmpeg이 한 번 보내면 여러 화면이 받아 볼 수 있다.

```yaml
# mediamtx.yml — 경로만 추가하면 된다
paths:
  sdi1:
  sdi2:
```

```bash
# ffmpeg이 MediaMTX로 RTSP 푸시 (방법 A와 같은 명령, 주소만 서버 주소로)
ffmpeg -f decklink -i "DeckLink Quad (1)" \
  -c:v libx264 -preset veryfast -tune zerolatency -b:v 8M \
  -c:a aac -b:a 128k -f rtsp rtsp://192.168.0.5:8554/sdi1
```

이 프로그램에서는 `rtsp://192.168.0.5:8554/sdi1` 을 추가 채널로 넣는다.
MediaMTX는 RTSP·RTMP·HLS·SRT·WebRTC를 한 번에 내보낼 수 있어,
모니터링용·사내망 시청용을 따로 나눌 때 편하다.

### 방법 C. 하드웨어 인코더 (설치가 간단하고 안정적일 때)

SDI를 꽂으면 바로 RTSP/SRT/HLS로 내보내 주는 장비다. PC·ffmpeg 설정이
필요 없어 현장 설치가 가장 간단하다.

| 제품군 | 특징 | 대략적인 용도 |
|---|---|---|
| Blackmagic Web Presenter HD/4K | SDI/HDMI → USB 웹캠 + RTMP 스트림 | 1채널, 간편하게 |
| Magewell Ultra Encode / Pro Convert | SDI/HDMI → RTSP·SRT·RTMP·HLS 동시 출력 | 채널별 1대, 안정적 |
| Kiloview E1/E2/E3 | SDI/HDMI → SRT·RTSP·RTMP·NDI·HLS | SRT 위주 현장, 여러 프로토콜 |
| Magewell / Kiloview 멀티채널 | 4채널 이상 인코더 | 여러 SDI를 한 번에 IP로 |

- 인코더에서 나온 RTSP/SRT 주소를 이 프로그램의 추가 채널로 넣으면 된다.
- 가격은 모델·채널 수에 따라 크게 다르니, 구매 전에 채널 수와
  필요한 프로토콜(SRT 지원 여부)을 먼저 정한다.
- **현장 확인 필요**: 인코더 출력 지연·화질 설정은 현장에서 확인한다.

## 3. 네트워크 주의사항

- SDI→IP 변환은 사내망(LAN) 안에서만 쓰는 것을 권장한다. 인터넷으로
  내보내면 지연·끊김이 생기고 보안도 따로 챙겨야 한다.
- 1080p30 H.264 8Mbps 기준으로 채널당 약 8~10Mbps가 필요하다.
  8개 IP 채널이면 약 80Mbps — 기가비트 사내망이면 충분하다.
- SRT는 끊김·지연에 강해 사내망·원격 전송에 유리하고, RTSP는
  사내망에서 가장 간단하다. HLS는 지연이 5~10초로 커서 실시간
  감시에는 권하지 않는다.
