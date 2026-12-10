# AI Coding Log

- 사용한 AI: Claude (Anthropic, claude.ai) · 2026-11-24 세션
- 사용 방법: 키트(CONTRACT.md · 안내서 · sensor-sim · 공개 채점기)를 그대로 주고 **전체 구현을 요청**했다. AI 가 만든 결과는 그대로 쓰지 않고
  키트의 공개 채점기 · `simctl` 고장 주입 · 브로커 로그 · 라이브러리 소스 · 실제 `docker compose` 기동으로 검증했고, 틀린 곳은 고쳤다.
  아래는 그 과정에서 실제로 있었던 일만 적은 것이다. 각 항목의 "작업" 은 전체 구현 중 AI 가 맡아 만든 부분이다.
- 검증 환경: Claude 작업 환경 — mosquitto 2.0.18 + 키트 sensor-sim + 키트 grade.py (공개판 1회 · 비공개 조건 2회는 네이티브 실행,
  마지막 1회는 실제 Docker 엔진에서 `docker compose up -d --build`). 그 환경은 Docker Hub 접근이 막혀 있어
  `python:3.12-slim` · `eclipse-mosquitto:2` 는 같은 구성의 로컬 대체 이미지로 시험했다.

| # | 주제 | AI 결과 | 어떻게 알았나 |
|---|---|---|---|
| 1 | 브로커 보안 로그 (Denied PUBLISH) | **틀림 → 고침** | 직접 거부 발행 후 브로커 로그 확인 |
| 2 | 공개 채점 리포트의 "코드 확인 필요" 표시 | **틀림 → 고침** | 공개 채점기 report.md 의 참고 항목 |
| 3 | 앱 재시작 직후 기기 상태 | **틀림 → 고침** | 코드 검토 후 앱 재시작 실험 |
| 4 | SSE 연결이 열려 있으면 앱이 종료되지 않음 | **틀림 → 고침** | 종료 신호 실험 |
| 5 | 대시보드 시각 표시 형식 | **틀림 → 고침** | 화면 캡처 확인 |
| 6 | ACL 파일 권한 경고 | 잠재 문제 → 고침 | 브로커 시작 로그 |
| 7 | paho-mqtt 2.x 사용법 (스레드 경계 · 재접속 · 끊긴 동안 발행) | 맞음 + 보완 2곳 | 라이브러리 소스 확인 · 브로커 재시작 실험 |
| 8 | 환기장치 명령 (ack 없음 · 늦은 ack · 멱등성) | 맞음 | simctl 고장 + 채점기 제어 항목 |
| 9 | 전체 계약 구현 | 맞음 (공개판 70/70, 비공개 조건 2회 70/70) | 공개 채점기 |
| 10 | 실제 Docker 기동 (fresh clone, .env 없음) | 맞음 | `docker compose up -d --build` + 채점기 |
| 11 | 대시보드 디자인 개편 — 모바일 화면 | **틀림 → 고침** | 헤드리스 브라우저 캡처 (390px 폭) |

---

## 1. 브로커 보안 로그 — "Denied PUBLISH" 가 안 보임  **(AI 가 틀려 고친 사례)**

- **작업**: 키트 `secure/` 설정을 바탕으로 계정 + ACL 브로커 설정 작성 (안내서 3.7 확인 표를 만족해야 함).
- **AI 결과**: 키트 `secure/mosquitto.conf` 의 로그 종류(error · warning · notice · subscribe)에 information 만 더한 설정.
- **검증**: `mosquitto_pub -u bridge -P bridge-dev-pass -t 'inu/s1529/r203/co2/co2-02' -m x` 실행 후 브로커 로그를 봤다.
  익명 거부(`not authorised`)는 맞게 나왔지만 **`Denied PUBLISH` 줄이 로그에 없었다.** 안내서 확인 표와 캡처 7번이 요구하는 결과가 안 나온 것.
- **원인**: mosquitto 2.0 은 ACL 거부를 **debug 단계** 로그로만 찍는다. AI 는 로그 단계를 확인하지 않고 키트 설정을 그대로 옮겼다.
  (MQTT 5 + QoS 1 로 발행하면 클라이언트 쪽에 `Publish 1 failed: Not authorized.` 가 보이는 것도 이때 확인했다.)
- **수정**: `mosquitto/mosquitto.conf` 에 `log_type debug` 추가. 로그 양이 많아지므로(초당 수십 줄) `compose.yaml` 에서 브로커 로그를
  10MB × 3개로 제한했다.
- **확인**: 같은 발행 후 `Denied PUBLISH from … 'inu/s1529/r203/co2/co2-02' … (1 bytes)` 가 로그에 찍힌다.
  재현 방법: `log_type debug` 줄을 지우고 `docker compose up -d --force-recreate mosquitto` → 같은 명령 → `docker compose logs mosquitto | Select-String Denied` 가 비어 있다.

## 2. 공개 채점 리포트가 "평가자 확인 필요" 로 표시  **(AI 가 틀려 고친 사례)**

- **작업**: 계약대로 앱 전체 구현, 주석은 한국어로 자세히.
- **AI 결과**: 첫 공개 채점 **70.0/70**. 그런데 report.md 의 "참고" 에
  `평가자 확인 필요 — 채점·시뮬레이터 내부를 참조하는 코드: app/commands.py:165 … app/api.py:165 …` 가 나왔다.
- **원인**: 채점기는 `.py/.js/.html` 에서 `simctl`, `grader`, `GRADE_SALT` 같은 단어를 찾아 표시한다(시뮬레이터 내부 참조 감시).
  AI 가 단 **주석** 두 곳에 `simctl` 이라는 단어가 들어 있었다. 실제로 시뮬레이터를 참조하는 코드는 아니지만, 그대로 내면 평가자 수동 확인 대상이 된다.
- **수정**: 두 주석을 "시뮬레이터 제어 도구" · "시뮬레이터가 센 발행 수(sent)" 로 바꾸고, 채점 전에 같은 패턴으로 저장소를 검사하게 했다.
- **확인**: 비공개 조건 채점 2회에서 참고 항목에 표시 없음.

## 3. 앱 재시작 직후 모든 기기가 stale 로 보이는 문제  **(AI 가 틀려 고친 사례)**

- **작업**: 앱을 재시작해도 기기 목록을 DB 에서 되살리기.
- **AI 결과(첫 초안)**: 복원한 기기의 stale 기준 시각을 DB 의 `first_seen`(처음 본 시각) · 마지막 수신 시각으로 잡았다.
- **문제**: 재시작 직후에는 그 시각들이 30초보다 오래전이므로, 데이터가 다시 들어오기 전 몇 초 동안 **정상 기기 전부가 stale** 로 표시된다.
  채점의 "정상 기기를 stale 로 잘못 표시" 항목(3초 넘게 틀리면 1건)과 같은 종류의 오류다.
- **수정**: `registry.restore()` 에서 기준 시각(`first_known`)을 '복원한 지금'으로 바꿨다 → 재시작 직후 30초 동안은 데이터를 기다려 준다.
- **확인**: 시뮬레이터가 도는 중에 앱만 재시작 → 3초 뒤 `/devices` 13대 모두 online, DB 의 `(device_id, seq)` 중복 0.

## 4. SSE 연결이 열려 있으면 앱이 종료되지 않음  **(AI 가 틀려 고친 사례)**

- **AI 결과**: Dockerfile 의 실행 명령 `uvicorn main:app --host 0.0.0.0 --port 8000 --no-access-log`, 종료할 때 lifespan 에서
  MQTT 정상 종료 · 마지막 DB 쓰기를 하도록 작성.
- **검증**: 대시보드처럼 SSE(`/events`)를 하나 열어 둔 채 앱에 종료 신호(SIGTERM, `docker compose down` 이 보내는 것)를 보냈다.
  로그가 `Waiting for connections to close.` 에서 멈추고 **12초가 지나도 프로세스가 살아 있었다** (SSE 는 끝나지 않는 응답이라 uvicorn 이 계속 기다림).
  Docker 는 10초 뒤 강제 종료(SIGKILL)하므로 lifespan 종료 코드(마지막 0.1초분 DB 쓰기, MQTT DISCONNECT)가 실행되지 않는다.
- **수정**: 실행 명령에 `--timeout-graceful-shutdown 3` 추가 → 3초 기다린 뒤 남은 연결을 끊고 정리한다.
- **확인**: 같은 실험에서 종료 신호 약 3초 뒤 `종료` · `Application shutdown complete` 로그가 찍히고 프로세스가 끝났다.

## 5. 대시보드 시각이 "23시 5분 33초" 로 표시  **(AI 가 틀려 고친 사례)**

- **작업**: 경보 목록과 기기 표에 시각(HH:MM:SS) 표시 (캡처 3 · 4번에 시각이 보여야 함).
- **AI 결과**: `toLocaleTimeString('ko-KR', {hour12:false})` 사용.
- **검증**: 헤드리스 브라우저로 화면을 캡처해 보니 `23시 5분 33초`, 시계는 `2026. 11. 24. 23시 6분 4초` 로 길게 나와 표가 넘쳤다.
  브라우저 · OS 언어 설정에 따라 형식이 달라지는 점도 문제.
- **수정**: 직접 두 자리로 맞춘 `HH:MM:SS` · `YYYY-MM-DD HH:MM:SS` 형식 함수로 바꿨다. 파비콘이 없어 생기던 404 도 함께 없앴다.

## 6. ACL 파일 권한 경고

- **AI 결과**: 키트처럼 `./mosquitto/acl` 을 읽기 전용으로 마운트하고 그대로 `acl_file` 로 지정.
- **검증**: 브로커 시작 로그에 `File /mosquitto/config/acl has world readable permissions. Future versions will refuse to load this file.`
- **수정**: `entrypoint.sh` 가 시작할 때 ACL 을 `/mosquitto/data/acl` 로 복사하고 소유자 mosquitto · 권한 0600 으로 바꾼 뒤 그 파일을 쓰게 했다.
  (CRLF 로 체크아웃돼도 토픽 끝에 `\r` 이 붙지 않게 `\r` 도 뗀다.) → 경고 사라짐.

## 7. paho-mqtt 2.x — 안내서의 "AI 가 자주 틀리는 곳" 확인

- **확인한 것과 결과**
  - paho 콜백 → asyncio 큐: `loop.call_soon_threadsafe` 로 넘기는지 → 맞음 (`mqtt_bridge.py _on_message`).
  - paho 1.x 방식인지 → 2.x `CallbackAPIVersion.VERSION2` 사용, 콜백 인자도 2.x 형식 → 맞음.
  - 구독을 `on_connect` 안에서 하는지 → 맞음. **브로커를 재시작하는 실험**에서 앱이 약 1초 뒤 재접속 · 재구독하고 저장이 계속됨(84 → 176건).
- **보완한 것 (paho 2.1 소스를 직접 읽고 발견)**
  - `suppress_exceptions` 기본값이 False 라 콜백에서 예외가 나면 paho 네트워크 스레드로 다시 던져진다 → True 로 바꾸고 콜백을 try 로 감쌌다.
  - 연결이 끊긴 동안 `publish(qos=1)` 를 부르면 paho 가 메시지를 쌓아 두었다가 **재접속 후 늦게 보낸다.** 환기장치 명령이 API 가
    `failed` 라고 답한 뒤 한참 지나 적용될 수 있다 → 연결돼 있을 때만 발행하도록 했다.

## 8. 환기장치 명령 — ack 없음 · 늦은 ack · 멱등성

- **작업**: 계약의 commands API 구현 — ack 가 없거나 늦을 때, 같은 요청이 다시 올 때까지 처리.
- **AI 결과**: cmd_id 로 ack 를 기다리고(최대 10초), ack 대신 vent 측정값의 `last_cmd == cmd_id` · `state == action` 으로 확인되면
  1.5초 더 기다린 뒤 `state_confirmed`, 증거가 없으면 3초마다 같은 cmd_id 로 재전송(최대 3회), Idempotency-Key 10분 보관.
- **검증**: `simctl fault vent-01 no-ack` → 1.5초 `state_confirmed` · `slow-ack -p 12` → 1.5초 `state_confirmed`(12초 뒤 늦은 ack 는 기록만) ·
  `silent` → 같은 cmd_id 3번 발행 후 10초 `failed` · 같은 키 재요청 → 같은 cmd_id, MQTT 발행 수 그대로.
  채점기 제어 항목 10/10 (공개판 · 비공개 조건 모두).

## 9. 전체 계약 구현 — 공개 채점

- 공개판: **70.0/70** — 저장률 100% (3859/3859), 중복 0, 잘못된 값 저장 0, offline 1초 · stale 27초, 경보 9구간 9탐지 · 오경보 0 · 중복 0,
  SSE 지연 p95 0.00초, 제어 10/10, 보안 5/5.
- 비공개 조건(`--profile hidden`, 서로 다른 salt · seed 2회): 방 이름 · 정원 · 이상치 시점 · 고장 순서가 바뀌어도 70.0/70.

## 10. 실제 Docker 기동 — fresh clone, `.env` 없이

- **작업**: 앱 Dockerfile(비 root 사용자 · named volume `/data` · healthcheck)과 compose 전체.
- **검증**: 저장소를 새 폴더에 clone 해 `.env` 없이 `docker compose up -d --build` 한 번 → mosquitto · sim · app 모두 실행,
  app `(healthy)`, 호스트 공개 포트 `0.0.0.0:8000` 하나. app 은 uid 10001 로 돌며 볼륨 `/data` 에 DB 를 쓴다(소유자 app).
  컨테이너 안에서 익명 구독 `not authorised`, bridge 의 센서 토픽 발행 → 브로커 로그 `Denied PUBLISH`, grader 3건 수신.
  이어서 같은 사본으로 키트 채점기를 실제 Docker 로 돌려 **70.0/70** (저장률 100% 3862/3862, offline 1초 · stale 26초,
  경보 9구간 9탐지 · 오경보 0 · 중복 0, ack 없음 · 늦은 ack 1.6초 state_confirmed, 공개 포트 [8000]).
- **참고**: 검증 환경의 Docker Hub 접근이 막혀 `python:3.12-slim` · `eclipse-mosquitto:2` 는 같은 Python 3.12 · mosquitto 2.0.18 로
  만든 로컬 대체 이미지를 썼다. 저장소의 Dockerfile · compose 는 고치지 않았다.

## 11. 대시보드 디자인 개편 — 모바일에서 카드가 화면 밖으로  **(AI 가 틀려 고친 사례)**

- **작업**: UI 디자인 점수를 위해 대시보드를 다시 디자인 — 반투명 상단 바, 큰 제목, 둥근 카드, 기기 타일, 환기장치 스위치,
  다크 모드 자동 전환. API · SSE · 명령 처리 코드는 그대로 두고 화면(`app/static/`)만 바꿨다.
- **검증**: 헤드리스 브라우저로 데스크톱(1440px) · 다크 모드 · 모바일(390px)을 캡처했다. 데스크톱 · 다크 모드는 정상이었지만
  **모바일에서 방 카드가 오른쪽으로 화면 밖까지 넘쳤다.** 브랜드 아이콘(CSS 도형)도 호가 잘려 보였다.
- **원인**: CSS Grid 의 항목은 기본 최소 너비가 '내용 크기'(`min-width: auto`)라서, 넓은 기기 표가 열 너비를 화면보다 크게 밀어냈다.
- **수정**: 배치 항목에 `min-width: 0`, 한 열일 때 `minmax(0, 1fr)`, 타일 최소 폭을 `min(168px, 100%)` 로. 아이콘은 인라인 SVG 로 다시 그림.
  같이 고친 것: 데이터가 5분보다 짧을 때 그래프가 오른쪽에 몰리던 것 → 있는 시간만큼 폭 전체에 펼침.
- **확인**: 다시 캡처 → 모바일에서 넘침 없음, 데스크톱은 한 줄에 타일 5개, 콘솔 오류 0건.
