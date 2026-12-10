"""MQTT 브리지 — paho-mqtt 2.x 클라이언트 하나로 구독(데이터 · 상태 · ack)과 명령 발행을 한다.

스레드 구조 (자주 틀리는 곳)
  paho 는 loop_start() 로 만든 '자기 스레드'에서 콜백을 부른다. FastAPI(asyncio)는 이벤트 루프 스레드에서 돈다.
  asyncio.Queue 는 스레드 안전하지 않으므로 콜백에서 queue.put_nowait 를 직접 부르면 안 된다.
  → loop.call_soon_threadsafe(...) 로 '이벤트 루프 스레드에서 실행해 달라'고 넘긴다.

재접속 (자주 틀리는 곳)
  구독은 on_connect 안에서 한다. clean session 이라 재접속하면 브로커는 예전 구독을 기억하지 않는다.
  on_connect 밖에서 한 번만 구독하면 브로커가 재시작된 뒤 메시지가 영영 오지 않는다.
"""
import logging
import time
import uuid

import paho.mqtt.client as mqtt

log = logging.getLogger("campus.mqtt")


class MqttBridge:
    def __init__(self, settings, loop):
        self._s = settings
        self._loop = loop
        self._deliver = None
        p = settings.topic_prefix
        # 앱에 필요한 것만 구독한다 (ACL 도 이 세 가지만 읽기 허용).
        self.subscriptions = [
            (f"{p}/+/+/+", 1),            # 측정값       <prefix>/<room>/<type>/<device>
            (f"{p}/+/+/+/status", 1),     # 연결 상태    …/status (retain, LWT)
            (f"{p}/+/vent/+/ack", 1),     # 명령 결과    …/ack
        ]
        # client_id 는 기기들(s1529-env-01 …)과 겹치지 않게, 앱을 둘 띄워도 서로 밀어내지 않게 무작위 꼬리를 붙인다.
        self.client_id = f"campus-app-{uuid.uuid4().hex[:6]}"
        c = mqtt.Client(callback_api_version=mqtt.CallbackAPIVersion.VERSION2, client_id=self.client_id,
                        clean_session=True, protocol=mqtt.MQTTv311)
        if settings.mqtt_user:
            c.username_pw_set(settings.mqtt_user, settings.mqtt_pw)
        c.reconnect_delay_set(min_delay=1, max_delay=10)
        c.suppress_exceptions = True          # 콜백 예외가 paho 네트워크 스레드를 죽이지 않게
        c.on_connect = self._on_connect
        c.on_disconnect = self._on_disconnect
        c.on_subscribe = self._on_subscribe
        c.on_message = self._on_message
        self._c = c
        self.connected = False
        self.connects = 0
        self.last_error: str | None = None

    # ── 수명 ──────────────────────────────────────────
    def start(self, on_message) -> None:
        """on_message(topic, payload, received_ms, retained) 는 이벤트 루프 스레드에서 호출된다."""
        self._deliver = on_message
        # connect_async + loop_start: 브로커가 아직 안 떠 있어도 예외 없이 백그라운드에서 계속 재시도한다.
        self._c.connect_async(self._s.mqtt_host, self._s.mqtt_port, keepalive=30)
        self._c.loop_start()
        log.info("브로커 %s:%d 에 접속 시도 (client_id=%s)", self._s.mqtt_host, self._s.mqtt_port, self.client_id)

    def stop(self) -> None:
        try:
            self._c.disconnect()
        finally:
            self._c.loop_stop()

    # ── paho 콜백 (paho 스레드) ─────────────────────────
    def _on_connect(self, client, userdata, flags, reason_code, properties):
        if reason_code.is_failure:
            self.last_error = str(reason_code)
            log.error("브로커 접속 거부: %s (계정 · 비밀번호 확인)", reason_code)
            return
        self.connected = True
        self.connects += 1
        self.last_error = None
        client.subscribe(self.subscriptions)          # 접속할 때마다 다시 구독
        log.info("브로커 접속됨 → 구독 %s", ", ".join(t for t, _ in self.subscriptions))

    def _on_disconnect(self, client, userdata, flags, reason_code, properties):
        self.connected = False
        if reason_code.is_failure:
            self.last_error = str(reason_code)
            log.warning("브로커 연결 끊김 (%s) — 자동 재접속", reason_code)

    def _on_subscribe(self, client, userdata, mid, reason_code_list, properties):
        # ACL 에 막힌 구독은 오류 없이 '조용히' 실패한다 → SUBACK 의 결과 코드를 확인한다.
        for (topic, _), rc in zip(self.subscriptions, reason_code_list):
            if rc.is_failure:
                log.error("구독 거부: %s (%s) — mosquitto/acl 과 TOPIC_PREFIX 를 확인", topic, rc)

    def _on_message(self, client, userdata, msg):
        received = int(time.time() * 1000)            # 서버 수신 시각은 받는 즉시 찍는다
        try:
            self._loop.call_soon_threadsafe(self._deliver, msg.topic, msg.payload, received, bool(msg.retain))
        except RuntimeError:
            pass                                      # 종료 중 (이벤트 루프가 닫힘)

    # ── 발행 (이벤트 루프 스레드에서 호출) ──────────────
    def publish(self, topic: str, payload: str, qos: int = 1) -> bool:
        """연결돼 있을 때만 발행한다. 끊긴 동안 발행하면 paho 가 쌓아 두었다가 재접속 후에 늦게 보내는데,
        환기장치 명령이 한참 뒤에 적용되는 것은 위험하므로 보내지 않고 실패로 처리한다."""
        if not self._c.is_connected():
            return False
        info = self._c.publish(topic, payload, qos=qos)
        return info.rc == mqtt.MQTT_ERR_SUCCESS
