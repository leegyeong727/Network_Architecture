"""설정 — 환경 변수에서 읽는다. compose.yaml 의 app.environment 와 1:1 로 대응한다.

비밀값(브로커 · 로그인 비밀번호)은 코드에 기본값을 적지 않는다. compose 가 ${VAR:-기본값} 으로 넣어 준다.
JWT 서명 키는 compose 에도 기본값이 없다 → 비어 있으면 여기서 무작위로 만든다 (재시작하면 기존 토큰은 무효).
"""
import logging
import os
import re
import secrets
from dataclasses import dataclass

log = logging.getLogger("campus.settings")


@dataclass(frozen=True)
class Settings:
    student_id: str
    topic_prefix: str            # 예: inu/s1529 — 항상 두 칸 (CONTRACT.md 0절)
    mqtt_host: str               # 컨테이너 안에서는 서비스 이름 mosquitto
    mqtt_port: int
    mqtt_user: str | None
    mqtt_pw: str | None
    jwt_secret: str
    jwt_secret_random: bool      # True 면 시작할 때 무작위로 만든 키
    token_ttl_s: int
    viewer_user: str
    viewer_pw: str | None
    manager_user: str
    manager_pw: str | None
    db_path: str


def load() -> Settings:
    env = os.environ
    prefix = env.get("TOPIC_PREFIX", "").strip().strip("/")
    if not re.fullmatch(r"[A-Za-z0-9_-]+/[A-Za-z0-9_-]+", prefix):
        raise RuntimeError(
            f"TOPIC_PREFIX={prefix!r} — 'inu/s1529' 처럼 두 칸이어야 합니다 (compose.yaml 과 mosquitto/acl 확인)")

    secret = env.get("JWT_SECRET", "")
    random_secret = not secret
    if random_secret:
        secret = secrets.token_urlsafe(48)
        log.warning("JWT_SECRET 이 비어 있어 무작위 키를 만들었습니다 (앱을 재시작하면 기존 토큰은 무효가 됩니다)")
    elif len(secret) < 32:
        log.warning("JWT_SECRET 이 32자보다 짧습니다 — 운영 환경이라면 더 긴 무작위 값을 쓰세요")

    s = Settings(
        student_id=env.get("STUDENT_ID", ""),
        topic_prefix=prefix,
        mqtt_host=env.get("MQTT_HOST", "mosquitto"),
        mqtt_port=int(env.get("MQTT_PORT", "1883")),
        mqtt_user=env.get("MQTT_USER") or None,
        mqtt_pw=env.get("MQTT_PW") or None,
        jwt_secret=secret,
        jwt_secret_random=random_secret,
        token_ttl_s=int(env.get("TOKEN_TTL_S", str(8 * 3600))),
        viewer_user=env.get("VIEWER_USER", "viewer"),
        viewer_pw=env.get("VIEWER_PW") or None,
        manager_user=env.get("MANAGER_USER", "manager"),
        manager_pw=env.get("MANAGER_PW") or None,
        db_path=env.get("DB_PATH", "/data/campus.db"),
    )
    for user, pw in ((s.viewer_user, s.viewer_pw), (s.manager_user, s.manager_pw)):
        if not pw:
            log.warning("계정 %s 의 비밀번호 환경 변수가 없어 이 계정은 로그인할 수 없습니다", user)
    return s
