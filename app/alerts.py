"""경보 엔진 — CONTRACT.md 5절. 구간(episode) 하나에 경보 하나.

조건(메시지 하나 기준)
    overheat       env        temperature ≥ 30.0
    co2_high       co2        co2 ≥ 2500
    overload       power      power ≥ 600
    over_capacity  occupancy  count > capacity
    fall           imu        샘플 중 하나라도 √(ax²+ay²+az²) ≥ 2.5
    door_open_long door       open 이 된 뒤 closed 없이 120초 경과 (그 시점이 구간 시작)

구간: 조건을 만족하는 메시지가 오면 시작, 만족하지 않는 메시지가 오면 끝.
      끝난 뒤 60초 안에 다시 만족하면 같은 구간으로 이어 본다 → 새 경보를 내지 않는다.
시각: 앱(서버)이 메시지를 받은 시각. 검증을 통과하고 중복이 아닌 메시지만 여기로 온다.
'조건을 만족할 때마다 경보'를 내면 중복 경보가 되고, '한 번 내면 끝'이면 다음 구간을 놓친다.
"""
import logging
import math
import uuid
from dataclasses import dataclass

log = logging.getLogger("campus.alerts")

MERGE_GAP_MS = 60_000
DOOR_OPEN_LONG_MS = 120_000


def max_acc(data: dict) -> float:
    return max(math.sqrt(r[0] ** 2 + r[1] ** 2 + r[2] ** 2) for r in data["samples"])


# 기기 종류 → (경보 type, 조건, 경보 메시지)
RULES = {
    "env": ("overheat", lambda d: d["temperature"] >= 30.0,
            lambda d: f"온도 {d['temperature']}°C (기준 30°C 이상)"),
    "co2": ("co2_high", lambda d: d["co2"] >= 2500,
            lambda d: f"CO2 {d['co2']}ppm (기준 2500ppm 이상)"),
    "power": ("overload", lambda d: d["power"] >= 600,
              lambda d: f"전력 {d['power']}W (기준 600W 이상)"),
    "occupancy": ("over_capacity", lambda d: d["count"] > d["capacity"],
                  lambda d: f"재실 {d['count']}명 > 정원 {d['capacity']}명"),
    "imu": ("fall", lambda d: max_acc(d) >= 2.5,
            lambda d: f"충격 {max_acc(d):.2f}g (기준 2.5g 이상) — 낙상 의심"),
}


@dataclass
class Episode:
    alert_id: str
    active: bool               # 지금 조건을 만족하는 중인가
    ended_at: int | None       # 마지막으로 '조건 불만족' 메시지를 받은 시각 (60초 이어 보기 기준)


class AlertEngine:
    def __init__(self, emit):
        self._emit = emit                                   # emit(alert) → DB 저장 + SSE
        self._episodes: dict[tuple[str, str], Episode] = {}  # (device_id, type) → 현재 구간
        self._door: dict[str, dict] = {}                     # device_id → {"since": ms, "alerted": bool}
        self.created = 0

    def evaluate(self, dev, data: dict, now: int) -> None:
        """새 측정값 하나를 규칙에 적용한다."""
        if dev.type == "door":
            self._door_state(dev.device_id, data.get("state"), now)
            return
        rule = RULES.get(dev.type)
        if rule is None:
            return
        a_type, cond, message = rule
        try:
            hit = bool(cond(data))
        except (KeyError, TypeError, ValueError, IndexError):
            hit = False                                     # 검증을 통과했다면 오지 않는 경우 (방어용)
        key = (dev.device_id, a_type)
        ep = self._episodes.get(key)
        if hit:
            if ep is not None and ep.active:
                return                                      # 같은 구간이 계속되는 중
            if ep is not None and ep.ended_at is not None and now - ep.ended_at <= MERGE_GAP_MS:
                ep.active, ep.ended_at = True, None         # 60초 안에 재발 → 같은 구간으로 이어 본다
                return
            alert = self._new_alert(a_type, dev, started_at=now, created_at=now, message=message(data))
            self._episodes[key] = Episode(alert["alert_id"], active=True, ended_at=None)
        elif ep is not None and ep.active:
            ep.active, ep.ended_at = False, now             # 구간 끝 (60초 동안은 이어질 수 있음)

    def _door_state(self, device_id: str, state: str | None, now: int) -> None:
        if state == "open":
            self._door.setdefault(device_id, {"since": now, "alerted": False})   # 처음 열린 시각을 지킨다
        elif state == "closed":
            self._door.pop(device_id, None)

    def tick(self, registry, now: int) -> None:
        """1초마다 호출: 열린 지 120초가 지난 문에 경보 (구간 시작 = 열린 시각 + 120초)."""
        for device_id, st in self._door.items():
            if not st["alerted"] and now - st["since"] >= DOOR_OPEN_LONG_MS:
                st["alerted"] = True
                dev = registry.get(device_id)
                self._new_alert("door_open_long", dev, started_at=st["since"] + DOOR_OPEN_LONG_MS, created_at=now,
                                message=f"문이 {(now - st['since']) // 1000}초째 열려 있음 (기준 120초)")

    def door_open_since(self, device_id: str) -> int | None:
        st = self._door.get(device_id)
        return st["since"] if st else None

    def _new_alert(self, a_type: str, dev, started_at: int, created_at: int, message: str) -> dict:
        alert = {"alert_id": f"a-{uuid.uuid4().hex[:12]}", "type": a_type, "device_id": dev.device_id,
                 "room": dev.room, "started_at": started_at, "created_at": created_at, "message": message}
        self.created += 1
        log.info("경보 %s %s/%s: %s", alert["alert_id"], dev.device_id, a_type, message)
        self._emit(alert)
        return alert
