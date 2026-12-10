# 스마트 캠퍼스 IoT 서비스

네트워크구조및설계 기말 프로젝트 · 학번 **202302922** · MQTT 토픽 prefix **`inu/s1529`**

센서 시뮬레이터(sensor-sim v1.3)의 데이터를 MQTT 로 받아 **검증 · 중복 제거 · 저장**하고, **기기 상태(online/stale/offline)** 와
**경보(구간당 1건)** 를 판정해 **REST · SSE · 웹 대시보드**로 보여 주며, **환기장치(vent)** 에 명령을 보내는 서비스다.
`docker compose up` 한 번으로 기기 → 브로커 → 백엔드 → DB → 웹이 모두 뜬다. 호스트에 여는 포트는 **8000 하나**다.

```
 sensor-sim (13대) ──MQTT 1883 · 계정 sim──▶ mosquitto ◀──MQTT 1883 · 계정 bridge── app (FastAPI + uvicorn)
   기기마다 client_id · LWT        계정 + ACL, 익명 거부          구독 · 검증 · 저장 · 경보 · 명령 발행
                                       ▲                              │ SQLite(WAL) → 볼륨 appdata:/data
                        채점기(계정 grader, 읽기 전용)                    │ HTTP :8000 (REST /api/v1 · SSE · 화면)
                                                                      ▼
                                                            브라우저 대시보드 (브로커 계정 없음)
```

| 서비스 | 하는 일 | 포트 · 주소 | 인증 |
|---|---|---|---|
| `mosquitto` | MQTT 브로커 (eclipse-mosquitto:2) | 1883 — **내부 네트워크만** (호스트 공개 안 함) | 계정 + ACL, 익명 금지 |
| `sim` | 기기 13대(센서 11 + 환기장치 2) 시뮬레이터 (코드 수정 없음) | → `mosquitto:1883` | 계정 `sim` |
| `app` | FastAPI: MQTT 브리지 · REST · SSE · 경보 · 명령 · 화면 | **8000 → 호스트 8000** | 로그인 JWT (viewer / manager) |
| (DB) | SQLite 파일 `/data/campus.db` — 앱 컨테이너 안의 임베디드 DB | 포트 없음 (파일 I/O) | 볼륨 `appdata` |

---

## 1. 실행 방법 (Windows · PowerShell)

필요한 것: **Docker Desktop**(WSL 2), **Git**, 자가 채점용 **Python 3.10 이상**. 메모리 8GB 이상 권장.
저장소는 `C:\dev\final` 처럼 **영문 · 공백 없는 경로**, OneDrive · Dropbox 밖에 둔다.

```powershell
git clone https://github.com/<내 계정>/<저장소>.git C:\dev\final
cd C:\dev\final
docker compose up -d --build        # 처음 한 번은 이미지 내려받기로 몇 분 걸린다
docker compose ps                   # mosquitto · sim · app 모두 running, app 만 0.0.0.0:8000->8000
```

- 대시보드: <http://localhost:8000> — `viewer / viewer-pass` (조회만) · `manager / manager-pass` (환기장치 제어)
- API 자동 문서: <http://localhost:8000/docs>
- 시뮬레이터 시작 화면(prefix · 방 · 기기 목록): `docker compose logs sim`
- 끄기: `docker compose down` (데이터 유지) · `docker compose down -v` (DB 볼륨까지 삭제)

`.env` 는 없어도 된다. `compose.yaml` 이 `${VAR:-기본값}` 으로 채점용 테스트 계정 값을 넣어 준다.
값을 바꾸려면 `Copy-Item .env.example .env` 후 `.env` 를 고친다 (`.env` 는 Git 에 올리지 않는다).
JWT 서명 키(`JWT_SECRET`)는 기본값이 없다 — 비어 있으면 앱이 시작할 때 무작위로 만든다 (앱을 재시작하면 다시 로그인).

> 포트 8000 에서 "액세스 권한" 오류가 나면 `compose.yaml` 의 `ports` 를 `"8080:8000"` 으로, `grading.json` 의 `api_port` 를 `8080` 으로 같이 바꾼다.

---

## 2. API (CONTRACT.md 그대로)

| 메서드 · 경로 | 권한 | 설명 |
|---|---|---|
| `GET /api/v1/health` | 없음 | `{"status": "ok"}` (+ MQTT 연결 상태) |
| `POST /api/v1/auth/login` | 없음 | `{"access_token", "token_type": "bearer", "role"}` · 틀리면 401 |
| `GET /api/v1/devices` | viewer · manager | 모든 기기와 `status`(online/stale/offline) · `last_seen` |
| `GET /api/v1/readings?device_id=&from=&to=&limit=&cursor=` | viewer · manager | `seq` 오름차순, `limit` 기본 1000 · 최대 10000, `next` 커서 |
| `GET /api/v1/alerts?from=&to=` | viewer · manager | 경보 목록 (`from`·`to` 는 `created_at` 기준) |
| `POST /api/v1/devices/{id}/commands` | **manager** (viewer 403) | `{"action": "on"\|"off"}`, 헤더 `Idempotency-Key` → `{"cmd_id", "result", "state"}` |
| `GET /api/v1/events?token=<JWT>` | viewer · manager | SSE: `reading` · `alert` · `status` (+ `command`) |
| `GET /api/v1/info` · `/latest` · `/stats` · `/commands` | viewer · manager | 계약 밖 추가 API (대시보드 · 진단용) |

공통: 시각은 epoch 밀리초 · 토큰 없음/위조 401 · 권한 부족 403 · 없는 기기 404 · 형식 오류 422 · 오류 본문은 JSON.

PowerShell 로 직접 불러 보기:

```powershell
$B = "http://localhost:8000/api/v1"
$tok = (Invoke-RestMethod -Method Post "$B/auth/login" -ContentType "application/json" `
        -Body '{"username":"manager","password":"manager-pass"}').access_token
$H = @{ Authorization = "Bearer $tok" }
Invoke-RestMethod "$B/devices" -Headers $H | Format-Table
Invoke-RestMethod "$B/readings?device_id=co2-01&limit=5" -Headers $H | ConvertTo-Json -Depth 5
Invoke-RestMethod -Method Post "$B/devices/vent-01/commands" -ContentType "application/json" `
  -Headers ($H + @{ "Idempotency-Key" = "try-1" }) -Body '{"action":"on"}'
Invoke-RestMethod "$B/stats" -Headers $H | ConvertTo-Json -Depth 4      # 기기별 수신 · 저장 · 중복 · 거부 수
curl.exe -N "$B/events?token=$tok"                                       # SSE 스트림 (Ctrl+C 로 종료)
```

---

## 3. 고장을 넣어 보기 (simctl)

```powershell
docker compose exec sim simctl list                         # 기기 · 연결 · 발행 수
docker compose exec sim simctl fault co2-01 silent -d 60    # 30초 뒤 stale
docker compose exec sim simctl fault env-01 drop -d 45      # 1~2초 안에 offline, 풀리면 online
docker compose exec sim simctl fault type:env dup -d 30     # 같은 seq 두 번 → 한 번만 저장
docker compose exec sim simctl fault all malformed -d 15    # 깨진 메시지 → 저장 · 경보 · SSE 제외
docker compose exec sim simctl fault co2-01 spike -d 45     # 경보 1건 (구간당 1건)
docker compose exec sim simctl fault vent-01 no-ack -d 40   # 명령 → state_confirmed
docker compose exec sim simctl fault vent-01 slow-ack -d 40 -p 12
docker compose exec sim simctl clear                        # 모든 고장 해제
docker compose exec sim simctl stats                        # 기기별 sent → /api/v1/stats 의 stored 와 비교
```

---

## 4. 브로커 보안 확인 (설계 문서 캡처 7)

```powershell
docker compose exec mosquitto mosquitto_sub -t '#' -v
#   → Connection Refused: not authorised.   (익명 금지)
docker compose exec mosquitto mosquitto_sub -u bridge -P bridge-dev-pass -t 'inu/#' -v -C 5
#   → inu/s1529/... 메시지만 보인다
docker compose exec mosquitto mosquitto_pub -u bridge -P bridge-dev-pass -t 'inu/s1529/gym/co2/co2-01' -m x
docker compose logs mosquitto | Select-String "Denied"
#   → Denied PUBLISH from auto-…  (d0, q0, r0, m0, 'inu/s1529/gym/co2/co2-01', … (1 bytes))
#     (bridge 계정은 센서 토픽에 쓸 수 없다)
docker compose exec mosquitto mosquitto_sub -u grader -P grader-pass -t 'inu/s1529/#' -C 3 -v
#   → 3건 (채점기 계정은 읽기 가능)
```

`Denied PUBLISH` 는 mosquitto 2.0 에서 debug 단계 로그라서 `mosquitto/mosquitto.conf` 에 `log_type debug` 를 켜 두었다
(로그 양이 많으므로 compose 에서 로그 파일을 10MB × 3개로 제한). 방 이름 `gym` 은 내 학번에서의 co2-01 위치다 — `docker compose logs sim` 첫 줄들에서 확인.

---

## 5. 자가 채점

키트의 공개 채점기로 약 12분 걸린다. 채점 동안 절전 모드를 끄고, 잠자기에서 깨운 직후라면 Docker Desktop 을 재시작한 뒤 돌린다.

```powershell
python <키트 경로>\grader\grade.py . --sim-dir <키트 경로>\sensor-sim
# 결과: grade-report\report.md
```

**제출 전에 한 번은 clone 한 사본으로** 돌린다 (작업 폴더에만 있는 `.env` 에 기대고 있지 않은지 확인):

```powershell
git clone https://github.com/<내 계정>/<저장소>.git C:\dev\check
python <키트 경로>\grader\grade.py C:\dev\check --sim-dir <키트 경로>\sensor-sim
```

---

## 6. 설계 요약 (숫자)

| 항목 | 구현 | 코드 |
|---|---|---|
| 수신 | paho 2.x 1개, `on_connect` 에서 3개 구독(QoS 1): 데이터 `+/+/+` · 상태 `+/+/+/status` · ack `+/vent/+/ack`. paho 스레드 → `call_soon_threadsafe` → asyncio 큐 → 처리 태스크 1개 | `mqtt_bridge.py`, `pipeline.py` |
| 입력 검증 | 계약 4절 범위 · 필수 필드 · 숫자 형식 · imu 샘플 · door/vent state. 실패하면 저장 · 경보 · SSE 에 쓰지 않고 이유별로 센다 | `validation.py` |
| 중복 제거 | `(device_id, seq)` — 메모리(기기별 최근 20,000개) + DB `PRIMARY KEY` + `INSERT OR IGNORE` | `pipeline.py`, `storage.py` |
| 저장 | SQLite WAL, 쓰기 연결 1개 · **0.1초마다 한 트랜잭션**으로 묶어 쓰기, 읽기는 별도 연결 | `storage.py` |
| 상태 | offline = 마지막 status 가 offline(LWT) · stale = **30초** 무소식(vent **90초**, door 없음) · 재접속(online) 시각도 기준에 포함 · 1초마다 재판정 | `registry.py` |
| 경보 | 메시지 하나 기준 조건, **구간당 1건**, 끝난 뒤 **60초** 안 재발은 같은 구간, door 는 열린 뒤 **120초** (1초마다 확인). 시각은 서버 수신 시각 | `alerts.py` |
| 명령 | QoS 1 발행 → ack 최대 **10초** 대기, ack 없이 `last_cmd`·`state` 로 확인되면 **1.5초** 더 기다린 뒤 `state_confirmed`, 증거가 없으면 **3초마다 같은 cmd_id 재전송(최대 3회)**, `Idempotency-Key` **10분** | `commands.py` |
| SSE | `?token=` 인증 · 연결마다 큐(최대 2,000) · 15초 keep-alive · `retry: 3000` · imu 는 1초에 1건 | `events.py`, `api.py` |
| 인증 | PBKDF2 해시 비교, JWT HS256 8시간, `JWT_SECRET` 비면 무작위 생성 | `auth.py` |

---

## 7. 저장소 구성

```
compose.yaml            서비스 3개 (mosquitto · sim · app), 호스트 포트는 app 8000 하나
sim.yaml                학번 202302922 · 기기 13대 (env 3 · co2 2 · occupancy 2 · door 1 · power 2 · imu 1 · vent 2)
grading.json            채점용 계정 · api_port 8000
.env.example            비밀값 변수 이름과 기본값 (.env 는 .gitignore)
mosquitto/              mosquitto.conf · acl (prefix inu/s1529, 최소 권한) · entrypoint.sh (passwd 생성)
sensor-sim/             키트 그대로 (수정 없음)
app/                    FastAPI 앱 — main.py 가 조립, 모듈별 설명은 docs/CODE_GUIDE.md
docs/CODE_GUIDE.md      코드 설명서 (구간별 동작 · 고장별 동작 · 설계 이유)
docs/CAPTURE_GUIDE.md   설계 문서 부록 캡처 8장을 찍는 순서와 명령
AI_LOG.md               AI Coding Log
```

---

## 8. 자주 막히는 곳

| 증상 | 확인할 것 |
|---|---|
| 대시보드에 값이 안 바뀜 | `docker compose logs app` 에 "브로커 접속됨 → 구독 …" 이 있는지, "구독 거부" 가 없는지. 브로커 로그의 `Denied` |
| 기기가 전부 stale 로 바뀜 | 시뮬레이터만 재시작하면 seq 가 1부터 다시 시작해 **중복으로 걸러진다** → 개발 중엔 `docker compose down -v` 후 `up -d --build` 로 함께 초기화 |
| 로그인했는데 곧 로그인 화면으로 돌아감 | 앱이 재시작되며 무작위 JWT 키가 바뀐 것 — 다시 로그인 (또는 `.env` 에 `JWT_SECRET` 지정) |
| 설정 파일을 고쳤는데 반영 안 됨 | `docker compose up -d --force-recreate mosquitto` |
| 채점이 "기동 실패" | clone 한 사본으로 `docker compose up -d --build` 가 되는지, `.gitattributes`(LF) 가 첫 커밋 전에 있었는지 |

---

## 9. GitHub 에 올리기

```powershell
cd C:\dev\final
git init -b main
git add .
git status                       # .env · grade-report 가 목록에 없어야 한다
git commit -m "스마트 캠퍼스 IoT 서비스"
git remote add origin https://github.com/<내 계정>/<저장소>.git
git push -u origin main
```

저장소가 private 이면 Settings → Collaborators 에서 교수님(h.kwangil@gmail.com)을 초대한다.
