# 설계 문서 부록 캡처 8장 — 찍는 순서 (Windows · PowerShell)

규칙 (안내서 6절): 내 노트북에서 띄운 내 스택의 화면 **그대로**, 편집 금지. 화면 어딘가에 `inu/s1529` 나 학번이 보여야 하고,
터미널 캡처는 **실행한 명령 줄까지** 나오게 찍는다. 캡처 도구: `Win + Shift + S` (영역 캡처 → 붙여넣기).
대시보드 제목 "캠퍼스 현황" 위에 `inu/s1529 · 학번 202302922` 가 항상 보인다. 터미널은 prefix 가 출력에 나오는 명령으로 골랐다.

준비 (한 번):

```powershell
cd C:\dev\final
docker compose down -v                # 이전 데이터 정리
docker compose up -d --build
Start-Sleep 30                        # 데이터가 쌓이도록 30초 기다림
```

내 학번(202302922)에서 기기 위치: `env-01 · co2-01 · occupancy-02 · power-02 · vent-01` = **gym**,
`env-02 · co2-02 · door-01 · imu-01 · vent-02` = **r203**, `env-03 · occupancy-01 · power-01` = **r512**.
(`docker compose logs sim` 의 첫 줄들과 같은지 확인. 다르면 그 화면의 방 이름을 쓴다.)

---

### 캡처 1 — `docker compose ps`
```powershell
docker compose ps
```
보여야 할 것: 세 서비스 모두 `Up`, app 은 `(healthy)`, PORTS 에 `0.0.0.0:8000->8000/tcp` 가 **app 에만** 있음.

### 캡처 2 — 시뮬레이터 시작 화면
```powershell
docker compose logs sim | Select-Object -First 20
```
보여야 할 것: `prefix=inu/s1529`, `# rooms:` 줄(방 3개와 정원), 기기 13대의 토픽, vent 의 `cmd → … ack ←` 줄.

### 캡처 3 — 대시보드 기본 화면
브라우저로 <http://localhost:8000> → `manager` / `manager-pass` 로그인 → 1분쯤 기다린 뒤 전체 화면 캡처.
보여야 할 것: 제목 위 `inu/s1529 · 학번`, "공간" 카드의 기기 타일 값 · 그래프 · 수신 시각(초 단위로 바뀜), 오른쪽 위 초록 점 "실시간".

### 캡처 4 — 경보가 뜬 대시보드
```powershell
docker compose exec sim simctl fault co2-01 spike -d 45
```
5~10초 뒤 대시보드를 캡처한다 (터미널 창도 함께 보이면 더 좋다).
보여야 할 것: 오른쪽 "알림" 맨 위 `CO₂ 높음` 카드와 그 시각(`co2-01 · gym · co2_high`), gym 의 CO₂ 타일이 주황색, 위 요약 "최근 10분 경보 1".

### 캡처 5 — 고장에 반응한 대시보드 (stale · offline)
```powershell
docker compose exec sim simctl fault env-01 silent -d 90
docker compose exec sim simctl fault power-01 drop -d 90
```
35초 기다린 뒤 캡처한다 (위 요약 칸 + 해당 타일, 또는 아래쪽 "모든 기기" 표).
보여야 할 것: `env-01` 타일 · 표에 **stale**(주황 배지), `power-01` 에 **offline**(빨간 배지), 요약 칸 stale 1 · offline 1.
끝나면 `docker compose exec sim simctl clear`.

### 캡처 6 — 환기장치 제어 (3장을 하나로 붙여도 된다)
1. manager 로그인 상태에서 gym 의 `vent-01` 타일이 **꺼짐**(스위치 회색)인 화면 캡처 (켜져 있으면 스위치를 한 번 눌러 끈다).
2. vent-01 의 **스위치** 클릭 → 2초 뒤 캡처: vent-01 **켜짐**(스위치 초록), 오른쪽 "제어 기록"에 `vent-01 켜기 → state=on` · `acked`.
3. 오른쪽 위 [로그아웃] → `viewer` / `viewer-pass` 로그인 → 캡처: vent 타일에 스위치 대신 "보기 전용", 제어 기록 칸에
   "viewer 는 조회만 할 수 있습니다 — 제어 스위치가 없고, API 로 보내도 403 …" 문구.

### 캡처 7 — 브로커 보안 확인 (터미널 한 창에서 차례로 실행 후 캡처)
```powershell
docker compose exec mosquitto mosquitto_sub -t '#' -v
docker compose exec mosquitto mosquitto_pub -u bridge -P bridge-dev-pass -t 'inu/s1529/gym/co2/co2-01' -m x
docker compose logs mosquitto | Select-String "Denied"
docker compose exec mosquitto mosquitto_sub -u grader -P grader-pass -t 'inu/s1529/#' -C 3 -v
```
보여야 할 것: 첫 줄 `Connection Refused: not authorised.` · `Denied PUBLISH from … 'inu/s1529/gym/co2/co2-01'` · grader 로 3줄 수신.

### 캡처 8 — 공개 채점 리포트
제출 직전에 채점기를 돌린다 (약 12분, 그동안 절전 끄기). 채점기는 내 스택을 지우고 다시 띄운다.
```powershell
python <키트 경로>\grader\grade.py C:\dev\final --sim-dir <키트 경로>\sensor-sim
code grade-report\report.md          # 또는 메모장: notepad grade-report\report.md
```
보여야 할 것: report.md 위쪽 `합계 … / 70` 과 영역별 점수표 (6개 영역).

---

### 다 찍은 뒤

1. 설계 문서의 "(캡처 N 이미지)" 자리에 캡처를 붙여 넣는다.
2. 문서 2절 · 4절의 측정값(offline · stale 초, 경보 지연, 저장 건수)을 내 `report.md` 의 숫자와 맞춘다.
3. PDF 한 파일로 내보낸다. 본문 1~4절이 4쪽을 넘지 않는지 확인한다 (부록은 쪽수 제한 없음).
