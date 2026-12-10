"""환기장치 명령 — POST /api/v1/devices/{id}/commands (CONTRACT.md 2절).

Pub/Sub 위에서 요청 · 응답을 만든다: 상관 ID(cmd_id) · 타임아웃 · 멱등성.

  1. cmd_id 를 새로 만들어 <prefix>/<room>/vent/<id>/cmd 에 QoS 1 로 {"cmd_id", "action"} 을 발행한다.
  2. 최대 ACK_WAIT_S(10초) 동안 기다린다.
       - …/ack 가 오면 → acked (기기가 rejected 라고 하면 failed)
       - ack 는 없지만 vent 측정값에 last_cmd == cmd_id 이고 state == action 이 보이면
         → ack 를 CONFIRM_GRACE_S(1.5초) 더 기다린 뒤 state_confirmed   (no-ack · slow-ack 고장 대응)
       - RETRY_EVERY_S(3초) 동안 아무 증거가 없으면 '같은 cmd_id' 로 다시 발행 (최대 3번).
         기기는 같은 cmd_id 를 중복으로 보고 상태를 다시 바꾸지 않는다 → 재전송해도 안전하다.
       - 10초가 지나도 증거가 없으면 failed
  3. {"cmd_id", "result", "state"} 로 응답한다 → 항상 15초 안.

멱등성: 같은 사용자가 같은 Idempotency-Key 로 10분 안에 다시 요청하면, 첫 요청의 응답을 그대로 돌려주고
        MQTT 명령은 다시 보내지 않는다. 첫 요청이 아직 처리 중이면 그 결과를 기다렸다가 같은 응답을 준다.
"""
import asyncio
import json
import logging
import time
import uuid
from dataclasses import dataclass

from registry import now_ms

log = logging.getLogger("campus.commands")

ACK_WAIT_S = 10.0
RETRY_EVERY_S = 3.0
MAX_SENDS = 3
CONFIRM_GRACE_S = 1.5
IDEM_TTL_S = 600
KEEP_PENDING_S = 60          # 응답한 뒤에도 잠시 남겨 두고 늦게 온 ack 를 기록한다
_MISSING = object()


class CommandError(Exception):
    def __init__(self, status: int, detail: str):
        super().__init__(detail)
        self.status, self.detail = status, detail


@dataclass
class Pending:
    cmd_id: str
    device_id: str
    action: str
    sent_at: int                       # epoch ms
    event: asyncio.Event
    ack: dict | None = None
    confirmed_state: str | None = None
    confirmed_at: float | None = None  # loop.time()
    done_at: float | None = None       # 응답을 보낸 시각 (loop.time())


class CommandService:
    def __init__(self, settings, bridge, storage, hub):
        self._prefix = settings.topic_prefix
        self._bridge = bridge
        self._storage = storage
        self._hub = hub
        self._pending: dict[str, Pending] = {}
        self._idem: dict[tuple[str, str], dict] = {}
        self.stats = {"requests": 0, "replays": 0, "acked": 0, "state_confirmed": 0, "failed": 0,
                      "resends": 0, "late_acks": 0}

    # ── 요청 처리 ─────────────────────────────────────
    async def execute(self, dev, action: str, username: str, idem_key: str | None) -> dict:
        if not idem_key:
            return await self._run(dev, action, username, None)
        key, now = (username, idem_key), time.time()
        ent = self._idem.get(key)
        if ent is not None and now - ent["at"] <= IDEM_TTL_S:
            if ent["sig"] != (dev.device_id, action):
                raise CommandError(422, "같은 Idempotency-Key 를 다른 요청(기기 · 동작)에 다시 썼습니다")
            self.stats["replays"] += 1
            return await asyncio.shield(ent["future"])            # 같은 응답, MQTT 재발행 없음
        # 먼저 자리를 잡아 둔다 → 아래 DB 확인(await) 사이에 같은 키가 또 와도 명령이 두 번 나가지 않는다
        fut = asyncio.get_running_loop().create_future()
        self._idem[key] = {"sig": (dev.device_id, action), "future": fut, "at": now}
        try:
            row = await asyncio.to_thread(self._storage.find_command_by_key, username, idem_key,
                                          int((now - IDEM_TTL_S) * 1000))
            if row is not None:                                     # 앱 재시작 전에 처리한 같은 키
                if (row[1], row[2]) != (dev.device_id, action):
                    raise CommandError(422, "같은 Idempotency-Key 를 다른 요청(기기 · 동작)에 다시 썼습니다")
                self.stats["replays"] += 1
                resp = {"cmd_id": row[0], "result": row[3], "state": row[4]}
            else:
                resp = await self._run(dev, action, username, idem_key)
        except BaseException as e:
            self._idem.pop(key, None)
            if not fut.done():
                fut.set_exception(e)
                fut.exception()                                     # '처리 안 된 예외' 경고 방지
            raise
        fut.set_result(resp)
        return resp

    async def _run(self, dev, action: str, username: str, idem_key: str | None) -> dict:
        loop = asyncio.get_running_loop()
        self.stats["requests"] += 1
        cmd_id = f"c-{uuid.uuid4().hex[:12]}"
        topic = f"{self._prefix}/{dev.room}/vent/{dev.device_id}/cmd"
        payload = json.dumps({"cmd_id": cmd_id, "action": action}, separators=(",", ":"))
        p = Pending(cmd_id, dev.device_id, action, sent_at=now_ms(), event=asyncio.Event())
        self._pending[cmd_id] = p
        self._storage.add_command(cmd_id, dev.device_id, action, username, idem_key, p.sent_at)

        t0 = loop.time()
        deadline, next_send, sends = t0 + ACK_WAIT_S, t0, 0
        while True:
            now = loop.time()
            if p.ack is not None or now >= deadline:
                break
            if p.confirmed_at is not None and now >= p.confirmed_at + CONFIRM_GRACE_S:
                break
            if p.confirmed_at is None and sends < MAX_SENDS and now >= next_send:
                if self._bridge.publish(topic, payload, qos=1):
                    sends += 1
                    if sends > 1:
                        self.stats["resends"] += 1
                        log.info("명령 %s 재전송 %d회째 (같은 cmd_id)", cmd_id, sends)
                else:
                    log.warning("명령 %s: 브로커에 연결돼 있지 않아 발행하지 못함", cmd_id)
                next_send = now + RETRY_EVERY_S
            wake = deadline
            if p.confirmed_at is not None:
                wake = min(wake, p.confirmed_at + CONFIRM_GRACE_S)
            elif sends < MAX_SENDS:
                wake = min(wake, next_send)
            p.event.clear()
            try:
                await asyncio.wait_for(p.event.wait(), timeout=max(0.0, wake - loop.time()))
            except asyncio.TimeoutError:
                pass

        if p.ack is not None:
            result = "acked" if p.ack.get("result") == "ok" else "failed"
            state = p.ack.get("state")
        elif p.confirmed_at is not None:
            result, state = "state_confirmed", p.confirmed_state
        else:
            result = "failed"
            state = (dev.latest or {}).get("data", {}).get("state")      # 마지막으로 알려진 실제 상태
        p.done_at = loop.time()
        self.stats[result] += 1
        resp = {"cmd_id": cmd_id, "result": result, "state": state}
        self._storage.finish_command(cmd_id, max(sends, 1), result, state, now_ms())
        self._hub.publish("command", {**resp, "device_id": dev.device_id, "action": action, "by": username})
        log.info("명령 %s %s %s → %s (state=%s, 발행 %d회, %.1f초)",
                 cmd_id, dev.device_id, action, result, state, sends, p.done_at - t0)
        return resp

    # ── MQTT 쪽에서 오는 증거 (이벤트 루프 스레드) ─────────
    def on_ack(self, payload: bytes, received: int) -> None:
        try:
            ack = json.loads(payload)
            cmd_id = ack["cmd_id"]
        except (ValueError, KeyError, TypeError):
            return
        p = self._pending.get(cmd_id) if isinstance(cmd_id, str) else None
        if p is None:
            return                                   # 이 앱이 보낸 명령이 아님 (예: 시뮬레이터 제어 도구로 직접 넣은 명령)
        if p.ack is None:
            p.ack = ack
            self._storage.command_acked(cmd_id, received)
            if p.done_at is not None:
                self.stats["late_acks"] += 1
                log.info("명령 %s 의 ack 가 응답 뒤에 늦게 도착 (기록만 남김)", cmd_id)
            p.event.set()

    def on_vent_data(self, device_id: str, data: dict, received: int) -> None:
        """vent 측정값의 last_cmd · state 로 '명령이 실제로 적용됐는지' 확인한다 (ack 가 없을 때의 근거)."""
        for p in self._pending.values():
            if p.device_id != device_id or p.done_at is not None or p.confirmed_at is not None:
                continue
            last = data.get("last_cmd", _MISSING)
            applied = last == p.cmd_id or (last is _MISSING and received > p.sent_at)
            if applied and data.get("state") == p.action:
                p.confirmed_state = data["state"]
                p.confirmed_at = asyncio.get_running_loop().time()
                p.event.set()

    def cleanup(self) -> None:
        loop_now = asyncio.get_running_loop().time()
        for cmd_id in [c for c, p in self._pending.items()
                       if p.done_at is not None and loop_now - p.done_at > KEEP_PENDING_S]:
            del self._pending[cmd_id]
        now = time.time()
        for key in [k for k, e in self._idem.items() if now - e["at"] > IDEM_TTL_S and e["future"].done()]:
            del self._idem[key]
