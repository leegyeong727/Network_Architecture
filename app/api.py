"""REST · SSE 엔드포인트 — CONTRACT.md 1~2절. main.py 에서 /api/v1 아래에 붙인다.

공통 규칙: 시각은 epoch 밀리초 정수 · 토큰 없음/위조 401 · 권한 부족 403 · 없는 기기 404 · 형식 오류 422.
오류 본문은 FastAPI 기본 형식 {"detail": ...} (JSON).
"""
import asyncio
import base64
import binascii
import json

from fastapi import APIRouter, Depends, Header, HTTPException, Query, Request
from fastapi.responses import JSONResponse, StreamingResponse
from pydantic import BaseModel, Field

from alerts import DOOR_OPEN_LONG_MS, MERGE_GAP_MS
from auth import Principal, current_user, manager_only
from commands import ACK_WAIT_S, CommandError
from events import sse_format
from registry import DEFAULT_STALE_MS, STALE_MS, now_ms

VERSION = "1.0.0"
router = APIRouter()


# ── 상태 확인 (인증 없음) ─────────────────────────────
@router.get("/health")
async def health(request: Request):
    st = request.app.state
    # status 는 프로세스가 살아 있다는 뜻(liveness). 브로커 연결 상태는 진단용으로 따로 보여 준다.
    return {"status": "ok", "mqtt": "connected" if st.bridge.connected else "disconnected",
            "queue": st.pipeline.queue.qsize()}


# ── 로그인 ────────────────────────────────────────────
class LoginIn(BaseModel):
    username: str = Field(min_length=1, max_length=64)
    password: str = Field(min_length=1, max_length=256)


@router.post("/auth/login")
async def login(body: LoginIn, request: Request):
    auth = request.app.state.auth
    p = await asyncio.to_thread(auth.authenticate, body.username, body.password)   # PBKDF2 는 CPU 를 쓴다
    if p is None:
        raise HTTPException(status_code=401, detail="아이디 또는 비밀번호가 틀렸습니다")
    return {"access_token": auth.issue(p), "token_type": "bearer", "role": p.role, "expires_in": auth.ttl_s}


@router.get("/info")
async def info(request: Request, user: Principal = Depends(current_user)):
    s = request.app.state.settings
    return {"student_id": s.student_id, "topic_prefix": s.topic_prefix, "version": VERSION,
            "username": user.username, "role": user.role,
            "rules": {"stale_s": DEFAULT_STALE_MS // 1000, "vent_stale_s": STALE_MS["vent"] // 1000,
                      "door_open_long_s": DOOR_OPEN_LONG_MS // 1000, "episode_merge_s": MERGE_GAP_MS // 1000,
                      "command_ack_wait_s": ACK_WAIT_S}}


# ── 기기 ──────────────────────────────────────────────
@router.get("/devices")
async def devices(request: Request, user: Principal = Depends(current_user)):
    now = now_ms()
    return [d.to_api(now) for d in request.app.state.registry.all()]


@router.get("/latest")
async def latest(request: Request, user: Principal = Depends(current_user)):
    """대시보드 첫 화면용: 기기별 상태 + 마지막 측정값 (계약 밖의 추가 API)."""
    st, now = request.app.state, now_ms()
    out = []
    for d in st.registry.all():
        item = d.to_api(now)
        item["latest"] = d.latest
        if d.type == "door":
            item["open_since"] = st.alerts.door_open_since(d.device_id)
        out.append(item)
    return out


# ── 측정값 조회 (커서 페이지) ───────────────────────────
def _encode_cursor(seq: int) -> str:
    return base64.urlsafe_b64encode(f"v1:{seq}".encode()).decode().rstrip("=")


def _decode_cursor(cursor: str) -> int:
    try:
        raw = base64.urlsafe_b64decode(cursor + "=" * (-len(cursor) % 4)).decode()
        tag, seq = raw.split(":", 1)
        if tag != "v1":
            raise ValueError(tag)
        return int(seq)
    except (ValueError, binascii.Error, UnicodeDecodeError):
        raise HTTPException(status_code=422, detail="cursor 형식이 잘못되었습니다") from None


@router.get("/readings")
async def readings(request: Request,
                   device_id: str = Query(min_length=1, max_length=64),
                   frm: int | None = Query(None, alias="from", description="received_at 이상 (epoch ms)"),
                   to: int | None = Query(None, description="received_at 이하 (epoch ms)"),
                   limit: int = Query(1000, ge=1, le=10000),
                   cursor: str | None = Query(None, max_length=128),
                   user: Principal = Depends(current_user)):
    st = request.app.state
    if st.registry.get(device_id) is None:
        raise HTTPException(status_code=404, detail=f"없는 기기: {device_id}")
    after = _decode_cursor(cursor) if cursor else 0
    rows = await asyncio.to_thread(st.storage.readings, device_id, frm, to, after, limit)
    more = len(rows) > limit                      # limit+1 개를 읽었으면 다음 페이지가 있다
    rows = rows[:limit]
    items = [{"device_id": device_id, "seq": seq, "ts": ts, "received_at": rx, "data": json.loads(data)}
             for seq, ts, rx, data in rows]
    # 커서 = 이번 페이지의 마지막 seq. 다음 요청은 seq 가 그보다 큰 것부터 (seq 오름차순이라 빠짐 · 겹침 없음)
    return JSONResponse({"items": items, "next": _encode_cursor(rows[-1][0]) if more and rows else None})


# ── 경보 ──────────────────────────────────────────────
@router.get("/alerts")
async def alerts(request: Request,
                 frm: int | None = Query(None, alias="from", description="created_at 이상 (epoch ms)"),
                 to: int | None = Query(None, description="created_at 이하 (epoch ms)"),
                 user: Principal = Depends(current_user)):
    rows = await asyncio.to_thread(request.app.state.storage.alerts, frm, to)
    keys = ("alert_id", "type", "device_id", "room", "started_at", "created_at", "message")
    return {"items": [dict(zip(keys, r)) for r in rows]}


# ── 환기장치 명령 (manager 만) ─────────────────────────
@router.post("/devices/{device_id}/commands")
async def command(device_id: str, request: Request,
                  user: Principal = Depends(manager_only),
                  idempotency_key: str | None = Header(None, alias="Idempotency-Key")):
    st = request.app.state
    dev = st.registry.get(device_id)
    if dev is None:
        raise HTTPException(status_code=404, detail=f"없는 기기: {device_id}")
    if dev.type != "vent":
        raise HTTPException(status_code=422, detail=f"{device_id} 는 제어할 수 없는 기기입니다 (vent 만 가능)")
    try:
        body = await request.json()
    except ValueError:
        raise HTTPException(status_code=422, detail='JSON 본문 {"action": "on" | "off"} 이 필요합니다') from None
    action = body.get("action") if isinstance(body, dict) else None
    if action not in ("on", "off"):
        raise HTTPException(status_code=422, detail="action 은 on 또는 off 여야 합니다")
    if idempotency_key is not None and not (1 <= len(idempotency_key) <= 200):
        raise HTTPException(status_code=422, detail="Idempotency-Key 는 1~200자여야 합니다")
    try:
        return await st.commands.execute(dev, action, user.username, idempotency_key)
    except CommandError as e:
        raise HTTPException(status_code=e.status, detail=e.detail) from None


@router.get("/commands")
async def recent_commands(request: Request, user: Principal = Depends(current_user)):
    rows = await asyncio.to_thread(request.app.state.storage.recent_commands, 20)
    keys = ("cmd_id", "device_id", "action", "username", "requested_at", "attempts", "result", "state",
            "responded_at", "ack_at")
    return {"items": [dict(zip(keys, r)) for r in rows]}


# ── 진단 ──────────────────────────────────────────────
@router.get("/stats")
async def stats(request: Request, user: Principal = Depends(current_user)):
    """기기별 수신 · 저장 · 중복 · 거부 수. 시뮬레이터가 센 발행 수(sent)와 비교하면 손실률을 잴 수 있다."""
    st = request.app.state
    in_db = await asyncio.to_thread(st.storage.counts)
    return {"totals": dict(st.pipeline.totals),
            "devices": {did: {**s.to_dict(), "in_db": in_db.get(did, 0)}
                        for did, s in sorted(st.pipeline.stats.items())},
            "alerts_created": st.alerts.created, "commands": st.commands.stats,
            "sse": {"clients": st.hub.clients, "dropped": st.hub.dropped},
            "mqtt": {"connected": st.bridge.connected, "connects": st.bridge.connects,
                     "client_id": st.bridge.client_id, "last_error": st.bridge.last_error},
            "queue": st.pipeline.queue.qsize(), "db_write_errors": st.storage.write_errors}


# ── 실시간 스트림 (SSE) ────────────────────────────────
@router.get("/events")
async def events(request: Request, token: str | None = Query(None)):
    """SSE 는 ?token=<JWT> 로만 인증한다 — 브라우저 EventSource 는 Authorization 헤더를 붙일 수 없다."""
    st = request.app.state
    if st.auth.verify(token) is None:
        raise HTTPException(status_code=401, detail="SSE 는 ?token=<JWT> 로 인증해야 합니다",
                            headers={"WWW-Authenticate": "Bearer"})

    async def stream():
        q = st.hub.subscribe()
        try:
            yield "retry: 3000\n\n"                       # 끊기면 3초 뒤 다시 접속하라는 힌트
            now = now_ms()
            for d in st.registry.all():                   # 접속 직후 현재 상태를 한 번 보내 준다
                yield sse_format("status", {"device_id": d.device_id, "status": d.compute_status(now),
                                            "type": d.type, "room": d.room, "last_seen": d.last_seen})
            while True:
                try:
                    chunk = await asyncio.wait_for(q.get(), timeout=15.0)   # 기다리는 동안 이벤트 루프를 막지 않는다
                except asyncio.TimeoutError:
                    yield ": keep-alive\n\n"              # 주석 줄 — 연결이 살아 있는지 확인 · 중간 장비 유휴 끊김 방지
                    continue
                parts = [chunk]
                while len(parts) < 200 and not q.empty():  # 몰려온 이벤트는 한 번에 보낸다 (burst 대비)
                    parts.append(q.get_nowait())
                yield "".join(parts)
        finally:
            st.hub.unsubscribe(q)                         # 브라우저가 떠나면 큐를 치운다

    return StreamingResponse(stream(), media_type="text/event-stream",
                             headers={"Cache-Control": "no-cache", "X-Accel-Buffering": "no"})
