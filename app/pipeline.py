"""수신 메시지 처리 — MQTT 스레드에서 넘어온 메시지를 이벤트 루프에서 '하나씩 차례로' 처리한다.

    paho 스레드 ──call_soon_threadsafe──▶ asyncio.Queue ──▶ Pipeline.run() (이벤트 루프 스레드, 1개)

데이터 메시지 하나가 지나가는 길:
    토픽 해석 → 기기 등록 · 생존 표시(last_seen)
    → ① 입력 검증(4절)        실패하면 저장 · 경보 · SSE 어디에도 쓰지 않고 이유별로 세기만 한다
    → ② 중복 제거 (device_id, seq)   dup 고장 · QoS 1 재전송으로 같은 메시지가 두 번 와도 한 번만
    → ③ 저장 (0.1초마다 묶어서)  → ④ 경보 판정(5절) → ⑤ vent 면 명령 확인 → ⑥ SSE "reading"
처리를 한 곳(한 태스크)에서 순서대로 하므로 기기 상태 · 경보 구간 같은 공유 상태에 잠금이 필요 없다.
"""
import asyncio
import collections
import logging

from registry import now_ms
from validation import Invalid, parse_reading

log = logging.getLogger("campus.pipeline")

SEEN_PER_DEVICE = 20_000       # 기기별로 기억하는 최근 seq 개수 (메모리 상한)
IMU_SSE_EVERY_MS = 1_000       # imu 는 초당 5건이라 SSE 로는 1초에 1건만 보낸다 (저장은 전부)


class SeenSeqs:
    """기기별로 최근 저장한 seq 를 기억한다. 최종 방어선은 DB 의 PRIMARY KEY (device_id, seq)."""

    def __init__(self, limit: int = SEEN_PER_DEVICE):
        self._sets: dict[str, set] = {}
        self._order: dict[str, collections.deque] = {}
        self._limit = limit

    def add(self, device_id: str, seq: int) -> bool:
        """처음 보는 seq 면 기록하고 True, 이미 본 seq(중복)면 False."""
        s = self._sets.setdefault(device_id, set())
        if seq in s:
            return False
        s.add(seq)
        q = self._order.setdefault(device_id, collections.deque())
        q.append(seq)
        if len(q) > self._limit:
            s.discard(q.popleft())
        return True


class DeviceStats:
    __slots__ = ("received", "stored", "duplicates", "invalid", "first_seq", "last_seq")

    def __init__(self):
        self.received = self.stored = self.duplicates = 0
        self.invalid: collections.Counter = collections.Counter()
        self.first_seq = self.last_seq = None

    def to_dict(self) -> dict:
        return {"received": self.received, "stored": self.stored, "duplicates": self.duplicates,
                "invalid": sum(self.invalid.values()), "invalid_by_reason": dict(self.invalid),
                "first_seq": self.first_seq, "last_seq": self.last_seq}


class Pipeline:
    def __init__(self, settings, registry, storage, alerts, commands, hub):
        self._prefix = settings.topic_prefix.split("/")
        self._n = len(self._prefix)
        self.registry, self.storage, self.alerts, self.commands, self.hub = registry, storage, alerts, commands, hub
        self.queue: asyncio.Queue = asyncio.Queue()
        self.seen = SeenSeqs()
        self.stats: dict[str, DeviceStats] = {}
        self.totals = collections.Counter()
        self._imu_sse_at: dict[str, int] = {}

    # ── 입구 ──────────────────────────────────────────
    def submit(self, topic: str, payload: bytes, received: int, retained: bool) -> None:
        """MqttBridge 가 call_soon_threadsafe 로 부른다 (이벤트 루프 스레드에서 실행됨)."""
        self.queue.put_nowait((topic, payload, received, retained))

    async def run(self) -> None:
        while True:
            topic, payload, received, retained = await self.queue.get()
            try:
                self.handle(topic, payload, received, retained)
            except Exception:                                  # 메시지 하나 때문에 처리 루프가 죽으면 안 된다
                self.totals["errors"] += 1
                log.exception("메시지 처리 중 오류 (topic=%s)", topic)

    def handle(self, topic: str, payload: bytes, received: int, retained: bool) -> None:
        parts = topic.split("/")
        if parts[:self._n] != self._prefix:
            return
        rest = parts[self._n:]                                 # [room, type, device_id, (꼬리)]
        if len(rest) == 3:
            self._on_data(rest[0], rest[1], rest[2], payload, received)
        elif len(rest) == 4 and rest[3] == "status":
            self._on_status(rest[0], rest[1], rest[2], payload, received, retained)
        elif len(rest) == 4 and rest[3] == "ack":
            self.totals["acks"] += 1
            self.commands.on_ack(payload, received)

    # ── 연결 상태 (…/status: online / offline, retain + LWT) ─────────
    def _on_status(self, room, kind, device_id, payload, received, retained) -> None:
        value = payload.decode("utf-8", "replace").strip().lower()
        if value not in ("online", "offline"):
            self.totals["bad_status"] += 1
            return
        self.totals["status"] += 1
        dev, new = self.registry.touch(device_id, kind, room, received)
        if new or dev.room != room:                           # status 토픽의 방 이름은 기기의 실제 토픽 그대로
            dev.room = room
            self.storage.add_device(device_id, kind, room, received)
        dev.conn = value
        # retain 으로 받은 online 은 '예전 어느 때 접속했다'는 기록일 뿐 '방금 접속했다'는 뜻이 아니다
        if value == "online" and not retained:
            dev.online_since = received
        self.update_status(dev, received)

    # ── 측정값 ────────────────────────────────────────
    def _on_data(self, topic_room, kind, device_id, payload, received) -> None:
        self.totals["data"] += 1
        dev, new = self.registry.touch(device_id, kind, topic_room, received)
        if new:
            self.storage.add_device(device_id, kind, topic_room, received)
            log.info("새 기기 %s (%s, %s)", device_id, kind, topic_room)
        # 생존 표시: 형식이 깨진 메시지라도 기기가 계속 보내고 있다는 증거다 (stale = '무소식' 판정).
        dev.last_seen = received
        st = self.stats.get(device_id) or self.stats.setdefault(device_id, DeviceStats())
        st.received += 1

        try:                                                   # ① 입력 검증
            msg = parse_reading(payload, kind, device_id)
        except Invalid as e:
            st.invalid[e.reason] += 1
            self.totals["invalid"] += 1
            self.update_status(dev, received)
            return
        seq = msg["seq"]
        if not self.seen.add(device_id, seq):                  # ② 중복 제거
            st.duplicates += 1
            self.totals["duplicates"] += 1
            self.update_status(dev, received)
            return

        room = msg.get("room")                                 # 본문의 방 이름이 정답 (topic-typo 고장 대비)
        if isinstance(room, str) and room and room != dev.room:
            dev.room = room
            self.storage.add_device(device_id, kind, room, received)
        data = msg["data"]
        st.stored += 1
        st.first_seq = seq if st.first_seq is None else min(st.first_seq, seq)
        st.last_seq = seq if st.last_seq is None else max(st.last_seq, seq)
        self.totals["stored"] += 1
        self.storage.add_reading(device_id, seq, msg["ts"], received, data)          # ③ 저장
        dev.latest = {"seq": seq, "ts": msg["ts"], "received_at": received, "data": data}
        self.alerts.evaluate(dev, data, received)                                   # ④ 경보
        if kind == "vent":
            self.commands.on_vent_data(device_id, data, received)                   # ⑤ 명령 확인
        self._sse_reading(dev, msg, received)                                       # ⑥ SSE
        self.update_status(dev, received)

    def _sse_reading(self, dev, msg, received) -> None:
        if dev.type == "imu":
            if received - self._imu_sse_at.get(dev.device_id, 0) < IMU_SSE_EVERY_MS:
                return
            self._imu_sse_at[dev.device_id] = received
        self.hub.publish("reading", {"device_id": dev.device_id, "seq": msg["seq"], "ts": msg["ts"],
                                     "data": msg["data"], "type": dev.type, "room": dev.room,
                                     "received_at": received})

    # ── 상태 변화 알림 ─────────────────────────────────
    def update_status(self, dev, now: int) -> None:
        s = dev.compute_status(now)
        if s != dev.status:
            log.info("상태 %s: %s → %s", dev.device_id, dev.status, s)
            dev.status = s
            self.hub.publish("status", {"device_id": dev.device_id, "status": s, "type": dev.type,
                                        "room": dev.room, "last_seen": dev.last_seen})

    def sweep(self, now: int) -> None:
        """1초마다: 데이터가 끊긴 기기를 stale 로 바꾸는 것은 메시지가 오지 않으므로 시간으로만 알 수 있다."""
        for dev in self.registry.all():
            self.update_status(dev, now)

    def preload(self) -> None:
        """재시작 때: DB 의 기기 목록과 최근 seq 를 메모리로 올린다 (재시작 직후의 중복 저장 방지)."""
        now = now_ms()
        for device_id, kind, room, _first, last in self.storage.load_devices():
            self.registry.restore(device_id, kind, room, last, now)
            for seq in reversed(self.storage.recent_seqs(device_id, SEEN_PER_DEVICE)):
                self.seen.add(device_id, seq)
