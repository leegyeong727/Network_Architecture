"""기기 목록과 상태 판정 — CONTRACT.md 3절.

    offline : 그 기기의 마지막 …/status 메시지가 offline (LWT 포함)
    stale   : online 인데 마지막 데이터 수신 후 30초 넘게 데이터 없음 (vent 90초, door 는 판정 안 함)
    online  : 그 밖

LWT 로 잡히는 장애(drop: 연결이 끊김)와 LWT 로 못 잡는 장애(silent: 연결은 살아 있는데 데이터만 멈춤)를
구분한다. silent 는 브로커가 아무것도 알려 주지 않으므로 '마지막 수신 시각'으로만 잡을 수 있다.
모든 시각은 앱(서버)이 메시지를 받은 시각이다 — 기기의 ts 는 어긋날 수 있다(skew).
"""
import time
from dataclasses import dataclass

STALE_MS = {"vent": 90_000, "door": None}     # None = stale 판정 안 함
DEFAULT_STALE_MS = 30_000


def now_ms() -> int:
    return int(time.time() * 1000)


@dataclass
class Device:
    device_id: str
    type: str
    room: str
    first_known: int                  # 앱이 이 기기를 처음 알게 된 시각
    conn: str | None = None           # 마지막 …/status 값: "online" | "offline" | None(아직 못 받음)
    online_since: int | None = None   # 실시간으로 받은 online 의 수신 시각 (재접속 시각)
    last_seen: int | None = None      # 마지막으로 데이터 토픽에서 메시지를 받은 시각
    status: str = "online"            # 마지막으로 계산해 SSE 로 알린 상태 (변화 감지용)
    latest: dict | None = None        # 마지막으로 저장한 측정값 {seq, ts, received_at, data}

    @property
    def stale_limit_ms(self) -> int | None:
        return STALE_MS.get(self.type, DEFAULT_STALE_MS)

    def compute_status(self, now: int) -> str:
        if self.conn == "offline":
            return "offline"
        limit = self.stale_limit_ms
        if limit is None:
            return "online"
        # 기준 시각 = 마지막 데이터 수신과 (재)접속 시각 중 늦은 것.
        # 끊겼다 다시 붙은 기기는 첫 데이터가 오기 전에도 online 으로 본다 (그 뒤 30초 무소식이면 stale).
        ref = max(t for t in (self.last_seen, self.online_since, self.first_known) if t is not None)
        return "stale" if now - ref > limit else "online"

    def to_api(self, now: int) -> dict:
        return {"device_id": self.device_id, "type": self.type, "room": self.room,
                "status": self.compute_status(now), "last_seen": self.last_seen}


class Registry:
    def __init__(self):
        self._devices: dict[str, Device] = {}

    def get(self, device_id: str) -> Device | None:
        return self._devices.get(device_id)

    def all(self) -> list[Device]:
        return sorted(self._devices.values(), key=lambda d: (d.room, d.type, d.device_id))

    def touch(self, device_id: str, kind: str, room: str, now: int) -> tuple[Device, bool]:
        """기기를 찾고, 없으면 새로 등록한다. (기기, 새로 등록했는지)"""
        d = self._devices.get(device_id)
        if d is not None:
            return d, False
        d = Device(device_id=device_id, type=kind, room=room, first_known=now)
        self._devices[device_id] = d
        return d, True

    def restore(self, device_id: str, kind: str, room: str, last_seen: int | None, now: int):
        """앱 재시작 때 DB 에서 기기 목록을 되살린다. 상태는 이후 받는 status · 데이터로 다시 판정한다
        (first_known=지금 → 재시작 직후 30초 동안은 데이터를 기다려 준다)."""
        if device_id not in self._devices:
            self._devices[device_id] = Device(device_id, kind, room, first_known=now, last_seen=last_seen)
