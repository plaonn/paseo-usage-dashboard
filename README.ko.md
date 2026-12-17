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
- **조회 실패 시 마지막 확인 값 유지**: 수집기가 풀별 마지막 익명화 스냅샷을 로컬(`~/.config/paseo-usage/last_known.json`, 권한 `600`, 해시 키, 기본 7일 보관)에 저장합니다. 토큰 만료(`expired`) 등으로 조회에 실패하면 오류 안내와 실시간 `FG/BG` 칩은 유지하면서, 일시정지된 마지막 사용량 본문·소진 예측·기존 학습 활동 오버레이를 무채색 비활성 스타일로 보여 주고 리셋이 지난 창은 경과 표시로 바꾸며 실시간 5시간 소진 흔적과 신규 구간 학습만 차단합니다.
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

헤더의 `Paseo | 활동` 전환(브라우저별로 기억)으로 기본 화면 대신 집계된 활동 화면을 볼 수 있습니다. 카드마다 해당 provider로 지금 실행 중인 로컬 Paseo **포그라운드(FG)·백그라운드(BG)** 에이전트 수(`FG f · BG b`)를, 시작된 5시간 창마다 경과 시간 비율을, 주간 막대에는 5시간 1회분의 주간 사용량 간격 눈금을 보여 줍니다.

- FG/BG 수는 로컬 데몬에 대한 읽기 전용 `paseo ls --global --background --json`과 `paseo workspace ls --background --json`으로 최대 `activitySampleSeconds`(기본 60초)마다 샘플링합니다. 상태가 `running`이고 provider가 정확히 일치하는 에이전트를 대상으로, 에이전트 자체의 `background` 또는 소속 워크스페이스의 `background`가 true이면 BG로, 둘 다 명시적으로 false이면 FG로 분류합니다(`backgroundWork`는 쓰지 않음). `FG f · BG b` 칩을 클릭·탭하면 `(모델, 추론 수준)`별로 FG/BG 수를 묶어 보여 주는 팝업이 열리며, 실행 중인 에이전트가 없거나 확인 불가일 때도 짧은 안내를 표시합니다. 분류할 수 없는 실행 에이전트가 있거나 조회가 실패하거나 한 provider에 풀이 여러 개면 추측하지 않고 "확인 불가"로 표시합니다. 샘플이 약 3분 넘게 지나면 현재 값으로 표시하지 않습니다.
- **5시간 경과 기준선**: 5시간 막대(`durationSeconds` 18000, 5시간 이내 미래의 `resetsAt`)에 경과 시간 ÷ 5시간 표식을 둡니다(예측이 아님). 재설정 시각이 없거나 이미 지났거나, provider를 사용할 수 없거나 관측이 10분을 넘기면 표시하지 않습니다(새 창을 가정하지 않음).
- **주간 눈금**: "5시간 1회분당 주간 %p" 비율을 측정했을 때만 표시하며 가정하지 않습니다(10:1 고정값 없음). 수집기는 5시간 창과 주간 창이 정확히 하나씩인 풀과, 검증된 provider+창 ID 쌍(현재 Antigravity의 `gemini-5h`/`gemini-weekly`, `3p-5h`/`3p-weekly`, 각각 독립 추적; 표시 순서는 [docs/usage-window-display.md](docs/usage-window-display.md) 기준)에 대해 (플랜, 5시간 재설정, 주간 재설정) 구간마다 첫·마지막 짝 관측만 로컬에 보관합니다. 매핑되지 않거나 알 수 없는 다중 창 형태는 억제합니다. 사용량 감소, 100% 포화, 플랜 변경, 다른 재설정 구간은 이어 붙이지 않습니다. 정수 보고값은 ±0.5%p로 보며, 유효한 단일 짝 비교라도 하한이 양수이고 구간이 일관되면 점선 눈금과 `≈` 표식의 **초기 추정(`preliminary`)**으로 표시하고, 측정된 5시간 변화가 50%p 이상이고 반올림 범위가 ±12.5% 이내에 들면 실선 **정밀(`precise`)** 눈금으로 전환합니다. 분모 0, 주간 변화 없음, 모순된 구간은 보류합니다.
- **미사용 및 이상치 처리** — 5시간 잔량이 100%라면 초기화 시각이 없어도 기존 주간 눈금을 유지하며 현재 구간은 표시하지 않습니다. 수집기는 사용량 급감으로 제외한 첫 관측값을 로컬에 저장합니다. 정상 기록만으로 눈금을 계산하기 어렵고 측정값이 서로 일치할 때만 급감 직전까지의 기록을 잠정치 계산에 사용합니다.
- **5시간 실사용 잔량** — 주간 잔량으로 현재 5시간 잔량을 모두 쓸 수 없을 때만 실사용 추정치를 표시합니다. 주간 잔량이 4%이고 5시간 1회분이 주간 10%p라면 5시간 기준 약 40%를 쓸 수 있습니다. 왼쪽의 어두운 부분은 주간 한도로 제한되는 잔량입니다. 밝은 실사용 구간은 오른쪽부터 줄어듭니다. 주간 리셋이 먼저라면 그때까지만 적용됩니다. 초기 추정의 범위는 상세에서 확인할 수 있습니다.
- **주간 1회분 표시** — 5시간 1회분을 추정할 수 있으면 밝은 채움과 실선 테두리로 표시합니다. 시작점을 확인할 수 없으면 주간 잔량 끝에 맞춰 표시하고 남은 횟수에서 차감하지 않습니다. 유효한 5시간 시계가 있을 때만 경과선을 그립니다.
- **현재 5시간 구간 흔적과 바별 상세 팝업**: 닫힌 활동 행은 깔끔하게 유지합니다(기본 라벨, 남은 %, 막대 표식, 초기 추정 시 `≈`). 행을 클릭·탭하면 해당 바에 숨겨진 정보만 짧게 표시합니다(기본 닫힘). 5시간 행은 경과 비율과 주간 한도 제한 여부(필요 시 주간 리셋 선행·초기 추정 범위 포함)를, 주간 행은 5시간 1회분 추정치와 하한–상한 범위 및 측정된 이번 5시간 사용량(눈금 보류 시 사유 1줄)을 보여 줍니다. 카드나 행에 이미 표시된 값과 정적 범례는 반복하지 않으며, 소진 시각은 주장하지 않습니다.
- 관측 기록은 `~/.config/paseo-usage/activity_samples.json`(권한 600, 불투명 키, 구간 끝점만, 풀당 최대 80개 또는 14일)에만 저장합니다. 버전 1의 15분 기록은 삭제합니다.
- 공개되는 값은 파생 값뿐입니다: `accounts[].activity = {running, runningFg, runningDetails, ruler}`(검증된 다중 쌍 풀은 `{running, runningFg, runningDetails, rulers: [...]}`, 여기서 `running`은 BG 수·`runningFg`는 FG 수·`runningDetails`는 `{kind: "fg"|"bg", count, model?, thinking?}` 집계 목록)(각 눈금은 `{status}`(다중 쌍 목록에서는 `{fiveHourId, weeklyId}` 포함) 또는 `{status: "ok", confidence: "preliminary"|"precise", fiveHourId, weeklyId, slotPct, slotLow, slotHigh, slot?: {openedPct, openedLow, openedHigh, basis}}`)와 최상위 `activity = {version: 2, sampledAt(분 단위)}`. 에이전트 이름·ID·프로젝트·워크스페이스나 원시 기록은 내보내지 않습니다. 이 필드가 없는 예전 스냅샷도 그대로 표시됩니다.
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
