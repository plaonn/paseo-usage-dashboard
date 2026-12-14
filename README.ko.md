<p align="left">
  <img src="server/icon.svg" alt="Paseo Usage 아이콘" width="48" height="48">
</p>

# paseo-usage-dashboard

[English](README.md)

[Paseo](https://paseo.sh)가 이미 수집한 AI 사용량 정보를 Paseo에 접속하지 않고도 모바일·웹에서 한눈에 볼 수 있는 초경량 대시보드(PWA)입니다.

<p align="center">
  <img src="docs/screenshot-ko.png" alt="Paseo 사용량 대시보드 스크린샷 (한국어)" width="420">
</p>

## 특징

- **외부 의존성 없음**: Python 3 표준 라이브러리와 정적 HTML 파일 1장으로 동작합니다.
- **익명화 기본 적용**: 이메일·계정 ID·인증 토큰은 전송하지 않고, 제공자 이름·아이콘·플랜·남은 비율·리셋 시각·상태(`tone`)·부가 항목만 표시합니다.
- **두 가지 운영 모드**:
  - **단일 PC (비분리 모드)**: 수집기가 `usage.json`을 로컬 파일로 바로 기록하고, `server.py`(읽기 전용)나 Caddy·nginx로 서빙합니다.
  - **분리 서버 (푸시 모드)**: Paseo가 도는 PC에서 상시 서버(Raspberry Pi, VPS 등)로 Bearer 토큰 인증 `POST /push`를 보냅니다.
- **OS 무관 수집기**: `paseo usage ls --json`과 Python 3가 동작하는 macOS·Linux·Windows 어디서나 실행됩니다.
- **효율적인 1분 폴링**: Paseo 내부 5분 캐시를 그대로 활용해 외부 API 부하를 늘리지 않으며, 내용이 바뀌지 않으면 전송을 생략합니다(5분 하트비트).
- **자동 언어 감지 (`ko` / `en`)**: 브라우저 로케일에 맞춰 한국어·영어를 자동으로 전환하고, 화면에서 카드 순서를 직접 바꿔 브라우저에 저장할 수 있습니다.

## 구성

```text
collector/
  collect.py              # `paseo usage ls --json` 수집·정제 후 로컬 저장 또는 HTTP POST
  config.json.example     # 원격 푸시 모드 설정 예시
server/
  server.py               # 정적 서빙 + (토큰 설정 시에만) POST /push 수신
  index.html              # 단일 파일 반응형 대시보드 (한/영 자동 전환)
  manifest.webmanifest    # PWA 매니페스트 ("홈 화면에 추가")
examples/
  launchd.plist.example          # macOS 1분 주기 예시
  systemd-collector.service      # Linux 수집기 서비스 예시
  systemd-collector.timer        # Linux 1분 타이머 예시
  systemd-server.service         # 서버 systemd 유닛 예시
  Caddyfile.example              # 자동 HTTPS 리버스 프록시 예시
```

## 빠른 시작

### 방법 A: 같은 PC에서 바로 서빙 (비분리 모드)

1. 정제된 스냅샷을 로컬 파일로 저장합니다.

   ```bash
   python3 collector/collect.py --output /var/lib/paseo-usage/usage.json
   ```

2. `PASEO_USAGE_TOKEN` 없이 `server.py`를 띄우면 읽기 전용으로 동작합니다(`POST /push` 비활성).

   ```bash
   DATA_FILE=/var/lib/paseo-usage/usage.json PORT=9475 python3 server/server.py
   ```

   또는 `index.html`, `manifest.webmanifest`, `usage.json`을 한 폴더에 두고 Caddy·nginx로 정적 서빙만 해도 됩니다.

3. `collector/collect.py`를 1분마다 실행하도록 `launchd`(macOS), `systemd` 타이머/`cron`(Linux), 작업 스케줄러(Windows)에 등록합니다.

### 방법 B: 분리 서버로 푸시 (Paseo PC → 상시 서버)

1. **서버 쪽**:
   - `server/server.py`, `server/index.html`, `server/manifest.webmanifest`를 `/opt/paseo-usage/`에 복사합니다.
   - 긴 랜덤 토큰을 만들어 `/etc/paseo-usage.env`에 `PASEO_USAGE_TOKEN=<토큰>` 형식으로 저장합니다(`chmod 600`).
   - `examples/systemd-server.service`를 설치·활성화하고(`systemctl enable --now paseo-usage`), HTTPS 리버스 프록시를 연결합니다(`examples/Caddyfile.example` 참고).

2. **Paseo가 설치된 PC 쪽**:
   - `collector/config.json.example`을 참고해 `~/.config/paseo-usage/config.json`(`chmod 600`)을 만듭니다.

     ```json
     {
       "url": "https://paseo-usage.example.com/push",
       "token": "your-long-random-secret"
     }
     ```

   - 1회 테스트 후 1분 주기 스케줄러(`examples/launchd.plist.example` 또는 `examples/systemd-collector.*`)를 등록합니다.

     ```bash
     python3 collector/collect.py
     ```

## 활동 모드

헤더의 `Paseo | 활동` 전환(브라우저별로 기억)으로 기본 화면 대신 집계된 활동 화면을 볼 수 있습니다. 카드마다 해당 provider로 지금 실행 중인 로컬 Paseo **백그라운드(BG)** 에이전트 수(`BG n개`)를, 사용량 창마다 최근 15분 동안의 %p 변화를 보여 줍니다.

- BG 수는 로컬 데몬에 대한 읽기 전용 `paseo ls --global --background --json`과 `paseo workspace ls --background --json`으로 최대 `activitySampleSeconds`(기본 60초)마다 샘플링합니다. 상태가 `running`이고 provider가 정확히 일치하며, 에이전트 자체의 `background` 또는 소속 워크스페이스의 `background`가 true인 에이전트만 셉니다. 포그라운드 에이전트는 제외합니다(`backgroundWork`는 쓰지 않음). 분류할 수 없는 실행 에이전트가 있거나 조회가 실패하거나 한 provider에 풀이 여러 개면 추측하지 않고 "확인 불가"로 표시합니다. 샘플이 약 3분 넘게 지나면 현재 값으로 표시하지 않습니다.
- 15분 변화는 수집기가 이미 읽는 사용량을 재사용합니다(추가 provider 호출이나 `--refresh` 없음). 관측 기록은 `~/.config/paseo-usage/activity_samples.json`(권한 600, 창별 최대 120개, 불투명 해시 키)에만 저장합니다. 빗금은 최신 관측 시점의 정확히 15분 전부터 쓴 양입니다. 막대에 마우스를 올리거나 키보드로 포커스하거나 탭하면 값이 보입니다. 기준 시점 양쪽의 관측 간격이 10분 이내라서 보간한 경우에만 `estimated: true`를 추가하고 ‘추정’으로 표시합니다. provider를 사용할 수 없거나 최신 관측이 10분을 넘긴 경우, 기준이 없거나 초기화·사용량 감소가 발생한 경우, 변화가 없는 경우에는 빗금을 숨깁니다.
- 공개되는 값은 파생 값뿐입니다: `accounts[].activity = {running, windows: [{id, delta15m, status, estimated?}]}`와 최상위 `activity = {version, sampledAt(분 단위), deltaMinutes}`. 에이전트 이름·ID·프로젝트·워크스페이스나 원시 기록은 내보내지 않습니다. 이 필드가 없는 예전 스냅샷도 그대로 표시됩니다.
- `config.json`에 `"activity": false`로 끌 수 있으며, 다음 수집 실행에서 활동 필드 없이 다시 게시됩니다. 켜져 있는 동안에는 분 단위 `sampledAt`이 바뀌므로 스냅샷이 약 1분마다 다시 기록됩니다(provider 추가 호출 없음).

## 환경 변수 (`server/server.py`)

| 변수 | 기본값 | 설명 |
|---|---|---|
| `HOST` | `127.0.0.1` | 바인드 주소 |
| `PORT` | `9475` | 바인드 포트 |
| `PASEO_USAGE_TOKEN` | *(미설정)* | 설정 시 `Authorization: Bearer <token>`으로 `POST /push` 활성화, 미설정 시 읽기 전용 |
| `STATE_DIRECTORY` | `/var/lib/paseo-usage` | `usage.json` 저장 디렉터리 |
| `DATA_FILE` | `$STATE_DIRECTORY/usage.json` | `usage.json` 경로 직접 지정 |

## 라이선스

MIT
