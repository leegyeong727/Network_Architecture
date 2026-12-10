# 코드 설명서 — 스마트 캠퍼스 IoT 서비스

이의 제기 면담에서는 "이 구간의 포트와 인증은? 중복은 어디서 거르나? ack 가 안 오면 어떻게 되나?" 같은 질문을 받는다.
이 문서는 그 질문에 **코드 위치까지 짚어서** 답할 수 있도록 구성했다. 숫자는 모두 코드에 있는 값이다.

---

## 1. 한눈에 보기

```
[sensor-sim] 기기 13대 = MQTT 클라이언트 13개 (client_id s1529-<기기>, LWT=offline)
     │  PUBLISH  inu/s1529/<방>/<종류>/<기기>          측정값 JSON (env·co2·power·occupancy·imu QoS 0, door·vent QoS 1)
     │  PUBLISH  …/<기기>/status  online|offline       retain, QoS 1 (끊기면 브로커가 LWT 로 offline 대신 발행)
     │  PUBLISH  …/vent/<기기>/ack                      명령 결과
     ▼
[mosquitto] 1883 (내부 네트워크만) — 계정 3개(sim · bridge · grader) + ACL, 익명 거부
     │  SUBSCRIBE (계정 bridge, QoS 1): +/+/+ · +/+/+/status · +/vent/+/ack
     ▼
[app] FastAPI 프로세스 1개 (uvicorn, 0.0.0.0:8000)
   paho 스레드 ─call_soon_threadsafe─▶ asyncio.Queue ─▶ Pipeline (검증 → 중복 제거 → 저장 → 경보 → SSE)
   SQLite(WAL) /data/campus.db ← 0.1초마다 한 트랜잭션으로 쓰기
     │  HTTP 8000: REST /api/v1 (JWT Bearer) · SSE /api/v1/events?token= · 정적 화면 /
     ▼
[브라우저] 로그인 → 대시보드(fetch + EventSource). 브로커 계정 없음.

명령은 같은 길을 거꾸로: 브라우저 POST /commands → app → PUBLISH …/vent/<id>/cmd (QoS 1) → vent → …/ack + 측정값(state, last_cmd)
```

### 구간표 (설계 문서 1번에 그대로 쓸 수 있다)

| 구간 | 프로토콜 | 포트 | 상대를 찾는 이름 | 인증 | 이 구간이 고장나면 보이는 증상 |
|---|---|---|---|---|---|
| sim → 브로커 | MQTT 3.1.1 / TCP | 1883 (내부) | `mosquitto` (compose 서비스 이름, Docker DNS) | 계정 `sim` + ACL (자기 데이터 · status · ack 쓰기, cmd 읽기) | `docker compose logs sim` 에 접속 거부 · 재시작 반복. 앱에는 데이터가 끊겨 30초 뒤 stale, LWT 가 오면 offline |
| 브로커 → app (구독) | MQTT 3.1.1 / TCP | 1883 (내부) | `mosquitto` (`MQTT_HOST`) | 계정 `bridge` + ACL (데이터 · status · ack 읽기) | health 의 `"mqtt": "disconnected"`, 앱 로그 "브로커 연결 끊김", 대시보드 값이 멈추고 모든 기기가 30초 뒤 stale. ACL 거부면 앱 로그 "구독 거부", 브로커 로그 `Denied` |
| app → 브로커 (명령) | MQTT PUBLISH QoS 1 | 1883 (내부) | `mosquitto` | 계정 `bridge` + ACL (`+/vent/+/cmd` 쓰기만) | 명령 응답이 10초 뒤 `failed`, 앱 로그 "브로커에 연결돼 있지 않아 발행하지 못함" |
| 브로커 → vent (명령) · vent → 브로커 (ack) | MQTT QoS 1 | 1883 (내부) | `mosquitto` | 계정 `sim` | ack 없음 → 측정값으로 확인되면 `state_confirmed`, 아무 증거도 없으면 3초마다 같은 cmd_id 재전송 후 `failed` |
| app → DB | SQLite 파일 I/O (같은 컨테이너) | 없음 | 파일 경로 `/data/campus.db` (볼륨 `appdata`) | 없음 (컨테이너 밖에서 접근 불가) | 앱 로그 "DB 쓰기 실패", `/api/v1/stats` 의 `db_write_errors` 증가, readings 조회에서 값 누락 |
| 브라우저 → app | HTTP/1.1 (REST + SSE) | **8000 (호스트에 공개되는 유일한 포트)** | `localhost:8000` (호스트 포트 → 컨테이너 8000) | 로그인 → JWT. REST 는 `Authorization: Bearer`, SSE 는 `?token=` | 접속 불가 → `docker compose ps` 에서 app 상태 확인. 401 → 로그인 화면으로. SSE 끊김 → 상단 "재연결 중…" (3초 뒤 자동 재접속) |
| 채점기 → 브로커 | MQTT | 1883 (컨테이너 안에서 `docker compose exec`) | `127.0.0.1` (브로커 컨테이너 안) | 계정 `grader` (`<prefix>/#` 읽기 전용) | 데이터 품질 · 경보 채점 불가 (0점) |

---

## 2. 파일별 설명

| 파일 | 하는 일 | 꼭 설명할 수 있어야 하는 것 |
|---|---|---|
| `compose.yaml` | 서비스 3개, 내부 네트워크 `internal`, 볼륨 `appdata` | 호스트 포트는 app 의 `8000:8000` 하나. 비밀값은 `${VAR:-기본값}` (`.env` 없이 뜸). `JWT_SECRET` 만 기본값 없음 |
| `mosquitto/mosquitto.conf` | 리스너 1883, `allow_anonymous false`, passwd · acl 파일, `persistence false`, 로그 | 줄 끝 주석 금지. `log_type debug` 는 `Denied PUBLISH` 를 보이게 하려는 것 |
| `mosquitto/acl` | 계정별 토픽 권한 | bridge 는 키트 예시(`#` 읽기)보다 좁힘: 데이터 · status · ack 읽기 + cmd 쓰기만 |
| `mosquitto/entrypoint.sh` | 컨테이너 시작 때 환경 변수로 passwd 생성, ACL 을 0600 으로 복사 | 계정 파일을 저장소에 두지 않는 이유 (해시라도 올리지 않음 + clone 만으로 떠야 함) |
| `app/Dockerfile` | python:3.12-slim, 의존성 버전 고정, root 가 아닌 사용자(uid 10001), `uvicorn --host 0.0.0.0 --port 8000` | 127.0.0.1 로 bind 하면 컨테이너 밖에서 못 붙는 이유. `--timeout-graceful-shutdown 3`: SSE 가 열려 있으면 종료 신호를 받고도 끝나지 않아 docker 가 10초 뒤 강제 종료한다 |
| `app/main.py` | 앱 조립: lifespan 에서 객체 생성 · 태스크 3개 시작 · MQTT 시작, 라우터 등록, 정적 파일 mount | 정적 파일을 **마지막에** mount 하는 이유 (먼저 하면 `/` 가 `/api` 를 가로챔). 처리 못한 예외도 JSON 500 |
| `app/settings.py` | 환경 변수 → 설정 | `TOPIC_PREFIX` 두 칸 검사, `JWT_SECRET` 비면 `secrets.token_urlsafe(48)` |
| `app/mqtt_bridge.py` | paho 클라이언트 1개 | `on_connect` 안에서 구독(재접속 대비), `call_soon_threadsafe`(스레드 경계), SUBACK 결과 확인, 끊겼을 때 명령을 쌓아 두지 않음 |
| `app/pipeline.py` | 메시지 처리 순서 | 토픽 해석 → `last_seen` → 검증 → 중복 → 저장 → 경보 → vent 확인 → SSE. 한 태스크가 순서대로 처리해 잠금이 필요 없음 |
| `app/validation.py` | 계약 4절 입력 검증 | 범위표, bool 은 숫자가 아님, NaN 거부, imu 샘플 6개 · 가속도 16 · 자이로 2000 |
| `app/registry.py` | 기기 목록 · 상태 판정 | offline > stale > online 순서, stale 기준 30초(vent 90초, door 없음), 재접속 시각(`online_since`)도 기준 |
| `app/alerts.py` | 경보 구간 엔진 | 구간 시작/끝, 60초 이어 보기, door 120초 타이머(1초마다 `tick`) |
| `app/commands.py` | 환기장치 명령 | cmd_id 상관, 10초 대기, `last_cmd` 로 상태 확인, 같은 cmd_id 재전송, Idempotency-Key 10분 |
| `app/storage.py` | SQLite | WAL, 쓰기 연결 1개 + 0.1초 배치, 읽기는 스레드별 연결, `PRIMARY KEY (device_id, seq)` |
| `app/events.py` | SSE 허브 | 연결마다 큐(2,000), `put_nowait` (느린 브라우저가 전체를 막지 않음), 이벤트 형식 `event:` `data:` 빈 줄 |
| `app/auth.py` | 로그인 · JWT · 역할 | PBKDF2 해시 비교, `HTTPBearer(auto_error=False)` 로 401, `manager_only` 로 403 |
| `app/api.py` | 엔드포인트 | 커서 = 마지막 seq 를 base64 로, `limit` 1~10000(밖이면 422), SSE 생성기의 `asyncio.wait_for`(이벤트 루프를 막지 않음) · keep-alive |
| `app/static/*` | 대시보드 | 같은 origin 이라 CORS 없음, `textContent` 만 사용(XSS 방지), 0.25초마다 바뀐 부분만 그림, 버튼마다 새 Idempotency-Key |

---

## 3. 측정값 하나의 여정 (co2-01 의 메시지 예)

1. 시뮬레이터가 `inu/s1529/gym/co2/co2-01` 에 `{"device_id":"co2-01","seq":128,"ts":…,"data":{"co2":812}}` 발행 (QoS 0).
2. 브로커가 ACL 확인(sim 은 `+/+/+` 쓰기 가능) → 구독자(app, 채점기)에게 전달. 앱의 구독은 QoS 1 이지만 전달 QoS 는 min(발행 0, 구독 1) = 0.
3. `MqttBridge._on_message` (paho 스레드): 받은 즉시 `received = time.time()` 을 찍고 `loop.call_soon_threadsafe(pipeline.submit, …)`.
4. `Pipeline.run` (이벤트 루프): 큐에서 꺼내 `handle` → 토픽을 `/` 로 나눠 prefix 뒤 3칸이면 데이터 → `_on_data`.
5. `registry.touch` 로 기기 찾기/등록, `dev.last_seen = received` (stale 판정용 생존 표시).
6. `parse_reading` (validation.py): JSON · 필수 필드 · 토픽과 device_id 일치 · seq 정수 ≥ 1 · ts 숫자 · data 범위. 실패하면 `Invalid(reason)` → 이유별 카운트 후 끝.
7. `seen.add(device_id, seq)` 가 False 면 중복 → 카운트 후 끝.
8. `storage.add_reading` 으로 쓰기 대기열에 넣음 → `_flusher` 가 0.1초 안에 `INSERT OR IGNORE` 로 커밋.
9. `alerts.evaluate`: co2 ≥ 2500 이면 구간 시작 → 경보 생성(`emit_alert` → DB + SSE `alert`). 이미 구간 중이면 아무것도 안 함.
10. `hub.publish("reading", …)` → 접속한 브라우저마다 큐에 넣음 → `/events` 생성기가 꺼내 보냄.
11. `update_status`: 상태가 바뀌었으면 SSE `status`.

---

## 4. 고장 모드별 동작

| 고장 | 일어나는 일 | 이 앱이 하는 일 (코드) | 공개 채점 결과 |
|---|---|---|---|
| `drop` | 소켓이 끊기고 브로커가 LWT `offline` 발행 (1~2초) | status 토픽 → `dev.conn="offline"` → 즉시 offline + SSE (`pipeline._on_status`) | offline 1초 |
| 복귀 | 재접속 후 `online` 발행 | `online_since` 갱신 → 데이터 전에도 online | online 0초 |
| `silent` | 연결은 살아 있고 데이터만 멈춤. LWT 없음 | 1초마다 `sweep` → 마지막 수신 후 30초 넘으면 stale (`registry.compute_status`) | stale 27초 (고장 직전 마지막 수신부터 30초) |
| `dup` | 같은 seq 두 번 | `SeenSeqs` 에서 걸러짐 + DB PK | 중복 저장 0 |
| `burst` | 10배(비공개 5~15배) 빠르게 | 큐로 받고 0.1초 배치 저장, SSE 는 연결별 큐(넘치면 건너뜀) | 저장률 100% |
| `malformed` | 잘린 JSON · data 없음 · 범위 밖 · "N/A" | `parse_reading` 이 거부, 저장 · 경보 · SSE 제외. 프로세스는 계속 | 잘못된 값 저장 0, health 100% |
| `skew` | ts 가 1시간 어긋남 | 판정은 모두 서버 수신 시각(`received`). ts 는 저장만 | — |
| `spike` | 경보 조건을 넘는 값 | 구간 시작 시 경보 1건, 같은 구간에선 다시 안 냄, 끝난 뒤 60초 안 재발도 같은 구간 | 9구간 9탐지, 오경보 · 중복 0, 지연 1~2초 |
| `no-ack` | 명령은 적용, ack 없음 | vent 측정값의 `last_cmd == cmd_id` · `state == action` → 1.5초 더 기다린 뒤 `state_confirmed` | 1.5초 state_confirmed |
| `slow-ack` | ack 가 8~13초 늦음 | 위와 같이 상태로 먼저 확인해 응답, 늦은 ack 는 DB 에 `ack_at` 으로 기록만. 재전송 없음(이미 확인됨) | 1.5초, 명령 1개, 상태 변화 1번 이하 |
| `topic-typo` | 토픽의 방 이름이 대문자 | 구독 패턴 `+` 라 그대로 받음, 방 이름은 본문의 `room` 을 씀 | — |
| `clash` | 같은 client_id 로 접속 → 서로 밀어냄 | status 가 online/offline 으로 흔들림 (앱 client_id 는 `campus-app-<무작위>` 라 기기와 겹치지 않음) | — (진단 연습용) |
| `stuck` | 같은 값 반복 | seq 는 새것이라 정상 저장 (값 고착 탐지는 계약 밖) | — |

---

## 5. 설계 선택 (고른 것 · 대안 · 버린 이유)

1. **SSE vs WebSocket** — SSE 를 골랐다. 서버 → 브라우저 한 방향이면 충분하고(명령은 REST POST), HTTP 그대로라 자동 재접속(`retry:`)이 브라우저에 내장돼 있다. WebSocket 은 양방향이 필요 없는데 연결 관리 · 재접속을 직접 짜야 한다. 대신 SSE 는 헤더를 못 붙여 `?token=` 으로 인증하므로, 토큰이 URL 에 남지 않도록 접근 로그를 끄고(redact 필터도 둠) 토큰 수명을 8시간으로 제한했다.
2. **SQLite(WAL) vs PostgreSQL** — SQLite 를 골랐다. 앱 프로세스 하나만 쓰므로 동시 쓰기 문제는 '쓰기 연결 1개 + 0.1초 배치'로 없앴고, WAL 이라 읽기와 쓰기가 서로 막지 않는다. 13대 · 초당 10~50건이면 충분하다. PostgreSQL 은 컨테이너 · 계정 · 포트(5432)가 하나 더 늘어 장애 지점이 많아지고, 여러 프로세스가 동시에 쓸 일이 없어 이점이 작다. 앱을 여러 개로 늘리거나 장기 보관이 필요해지면 바꾼다.
3. **메시지마다 저장 vs 0.1초 배치** — 배치를 골랐다. 메시지마다 커밋하면 burst 때 디스크 동기화가 몰린다. 배치 지연(≤0.1초)은 채점의 '마지막 15초' 여유보다 훨씬 작다.
4. **stale 기준 시각** — '형식이 깨진 메시지도 수신'으로 본다. stale 은 '무소식(silent)'을 잡는 규칙이고, 깨진 메시지를 보내는 기기는 살아 있다(데이터 품질 문제는 거부 카운트로 따로 본다).
5. **명령 대기 시간** — ack 최대 10초(계약의 15초 안에 여유 5초), 증거가 없을 때만 3초마다 같은 cmd_id 재전송(최대 3회), 측정값으로 확인되면 1.5초만 더 ack 를 기다린다. ack 를 끝까지(10초) 기다리는 대안은 no-ack 때 사용자가 10초를 기다려야 해서 버렸다.
6. **브로커 debug 로그** — `Denied PUBLISH` 를 보이게 하려고 켰다. 대가는 로그 양(초당 수십 줄)이라 Docker 로그를 10MB × 3개로 제한했다.

---

## 6. 면담 예상 질문과 답

**Q. 브라우저에서 센서까지 구간마다 포트와 인증은?**
위 구간표. 호스트에 열린 포트는 8000 하나(`docker compose ps`), 1883 은 내부 네트워크에서만, 계정은 sim · bridge · grader 와 ACL.

**Q. 앱은 브로커를 어떻게 찾나? 왜 localhost 가 아닌가?**
compose 의 서비스 이름 `mosquitto` 를 Docker 내장 DNS 가 컨테이너 IP 로 바꿔 준다. 컨테이너 안에서 localhost 는 앱 컨테이너 자신이다.

**Q. 중복은 어디서 거르나?**
`pipeline.py` 의 `SeenSeqs.add` (기기별 최근 seq 20,000개) 에서 1차로, `storage.py` 의 `PRIMARY KEY (device_id, seq)` + `INSERT OR IGNORE` 에서 최종으로. 중복은 경보 · SSE 에도 다시 쓰지 않는다.

**Q. 입력 검증은 어디서? 무엇을 거르나?**
`validation.parse_reading`. JSON 아님 · 필수 필드 없음 · 토픽과 device_id 불일치 · seq/ts 형식 · 범위표 · 숫자 자리 문자열 · imu 샘플 · door/vent state. 저장 · 경보 · SSE 전에 거른다.

**Q. stale 은 어떻게 판정하나? offline 과 차이는?**
offline 은 브로커가 알려 준다(LWT 또는 정상 종료 때 offline 발행 → status 토픽). silent 는 연결이 살아 있어 브로커가 아무것도 안 보내므로, 앱이 마지막 수신 시각을 재서 30초(vent 90초) 넘으면 stale. `watcher` 가 1초마다 `sweep`.

**Q. 앱을 늦게 켜도 기기 상태를 아는 이유는?**
status 는 retain 이라 구독하는 순간 브로커가 마지막 값을 준다. 단, retain 으로 받은 online 은 '방금 접속'이 아니므로 `online_since` 를 갱신하지 않는다.

**Q. 경보가 같은 구간에서 또 나오지 않는 이유는?**
`alerts.py` 의 `(device_id, type)` 별 `Episode`. 조건 만족이 계속되면 `active` 라 무시, 불만족 메시지가 오면 `ended_at` 을 기록, 60초 안에 다시 만족하면 같은 구간으로 이어 본다.

**Q. 문 열림 120초는 메시지가 안 오는데 어떻게 아나?**
처음 open 을 받은 시각을 저장하고(`setdefault` — 반복 open 은 무시), 1초마다 `tick` 이 120초가 지났는지 본다. 구간 시작은 '열린 시각 + 120초'.

**Q. ack 가 안 오면?**
vent 는 명령을 적용하면 바로 측정값을 보내고 거기에 `last_cmd`(적용한 cmd_id)와 `state` 가 있다. 이것이 cmd_id · action 과 맞으면 '적용 확인'으로 보고 1.5초 더 ack 를 기다렸다가 `state_confirmed`. 아무 증거가 없으면 3초마다 **같은 cmd_id** 로 다시 보낸다(기기는 같은 cmd_id 를 중복으로 보고 상태를 다시 바꾸지 않음). 10초가 지나면 `failed`.

**Q. 같은 요청이 두 번 오면 (버튼 두 번, 네트워크 재시도)?**
`Idempotency-Key` 가 같으면 10분 동안 첫 응답을 그대로 돌려주고 MQTT 를 다시 보내지 않는다. 첫 요청이 처리 중이면 그 결과(future)를 기다렸다가 같은 응답을 준다. 대시보드는 버튼을 누를 때마다 새 키를 만들고, 처리 중엔 버튼을 잠근다.

**Q. paho 콜백에서 왜 `call_soon_threadsafe` 를 쓰나?**
paho 콜백은 paho 의 네트워크 스레드에서 돈다. asyncio 객체(Queue 등)는 이벤트 루프 스레드에서만 다뤄야 한다. `call_soon_threadsafe` 는 '이 함수를 이벤트 루프 스레드에서 실행해 달라'고 안전하게 넘긴다.

**Q. 구독을 왜 `on_connect` 안에서 하나?**
clean session 이라 재접속하면 브로커가 이전 구독을 잊는다. `on_connect` 는 재접속할 때마다 불리므로 구독이 다시 걸린다.

**Q. JWT 서명 키는 어디 있나?**
`.env` 의 `JWT_SECRET`. 저장소 · compose 에는 기본값이 없고, 비어 있으면 `settings.py` 가 시작할 때 무작위로 만든다(재시작하면 기존 토큰 무효).

**Q. SSE 는 어떻게 인증하나? 왜 헤더가 아닌가?**
`EventSource` 는 헤더를 못 붙인다. 그래서 `/events?token=<JWT>` 를 연결할 때 한 번 검사한다(틀리면 401). URL 의 토큰이 로그에 남지 않게 접근 로그를 끄고, 켜더라도 `token=***` 로 가리는 필터를 둔다.

**Q. CORS 설정은?**
필요 없다. 화면(`/`)과 API(`/api/v1`)가 같은 포트 · 같은 origin 이다. `allow_origins=["*"]` 같은 설정을 넣지 않았다.

**Q. viewer 가 환기장치를 켜면?**
`manager_only` 의존성이 403. 화면에는 viewer 일 때 버튼 자체를 만들지 않는다(화면에서 숨기는 것은 편의이고, 막는 것은 서버다).

**Q. QoS 를 어떻게 썼나?**
앱의 구독은 QoS 1, 명령 발행도 QoS 1. 전달 QoS 는 발행 쪽과의 최솟값이라 env 등은 0, door · vent · status · ack 는 1. QoS 1 은 '최소 한 번'이라 중복이 올 수 있으므로 seq · cmd_id 로 중복을 거른다.

---

## 7. 알려진 한계

- 시뮬레이터만 재시작하면 seq 가 1부터 다시 시작해 `(device_id, seq)` 중복으로 걸러진다. 계약이 `(device_id, seq)` 의 유일성을 요구하므로 개발 중엔 `docker compose down -v` 로 함께 초기화한다(채점은 매번 `down -v` 후 시작).
- 경보 구간 상태 · 문 열림 타이머 · Idempotency 대기열은 메모리에 있다. 앱이 재시작되면 진행 중이던 구간에서 경보가 한 번 더 날 수 있다(Idempotency 는 DB 의 commands 표로 10분 동안 복원).
- `JWT_SECRET` 을 비워 두면 앱 재시작마다 다시 로그인해야 한다.
- 앱 · 브로커가 재시작되는 몇 초 동안 발행된 QoS 0 메시지(env · co2 · occupancy · power · imu)는 잃는다 (clean session).
  실험: 브로커 재시작 → 앱은 약 1초 안에 재접속 · 재구독, 앱 재시작 → 기기 13대 복원 · 중복 0, 빠진 seq 는 그 몇 초분뿐.
  막으려면 앱을 고정 client_id + persistent session 으로 바꾸고 기기도 QoS 1 로 발행해야 한다(브로커는 오프라인 세션에 QoS 0 을 쌓지 않는다).
- 앱은 프로세스 하나(이벤트 루프 하나)다. 처리량을 늘리려면 브로커 shared subscription 이나 큐를 두고 여러 프로세스로 나눠야 한다.
