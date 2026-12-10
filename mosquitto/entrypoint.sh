#!/bin/sh
# 브로커가 시작될 때 계정 파일(passwd)을 환경 변수로부터 만든다.
# (키트 sensor-sim/mosquitto/secure/entrypoint.sh 를 복사해 ACL 복사 단계를 더했다)
#
# 왜 이렇게 하나:
#   - passwd 파일에는 해시가 들어가지만, 그래도 저장소에 올리지 않는 것이 원칙이다.
#   - 그런데 저장소에 없으면 clone 한 사람(평가자·동료)은 브로커를 띄울 수 없다.
#   → "저장소에는 만드는 방법만 두고, 값은 환경 변수로 주입" 이 양쪽을 동시에 만족한다.
#
# compose 에서 기본값을 주므로 .env 가 없어도 뜬다 (CONTRACT.md 0절: fresh clone 기동).
set -e
F=/mosquitto/data/passwd
: "${SIM_PW:?SIM_PW 환경 변수가 필요합니다 (compose 의 기본값 또는 .env)}"
: "${BRIDGE_PW:?BRIDGE_PW 환경 변수가 필요합니다}"
: "${GRADER_PW:?GRADER_PW 환경 변수가 필요합니다 (grading.json 의 mqtt_grader 와 같아야 함)}"
rm -f "$F"
mosquitto_passwd -c -b "$F" sim    "$SIM_PW"
mosquitto_passwd    -b "$F" bridge "$BRIDGE_PW"
mosquitto_passwd    -b "$F" grader "$GRADER_PW"
chown mosquitto:mosquitto "$F" 2>/dev/null || true
chmod 0600 "$F"
echo "passwd 생성 완료: sim, bridge, grader" >&2

# ACL: 읽기 전용으로 마운트된 파일을 브로커 전용 위치로 복사하고 권한을 좁힌다.
# CRLF 로 체크아웃된 경우에도 토픽 끝에 \r 이 붙지 않도록 \r 을 뗀다.
tr -d '\r' < /mosquitto/config/acl > /mosquitto/data/acl
chown mosquitto:mosquitto /mosquitto/data/acl 2>/dev/null || true
chmod 0600 /mosquitto/data/acl
echo "acl 준비 완료: /mosquitto/data/acl" >&2

exec mosquitto -c /mosquitto/config/mosquitto.conf
