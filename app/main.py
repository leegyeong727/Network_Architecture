"""스마트 캠퍼스 IoT — FastAPI 앱 조립.

실행: uvicorn main:app --host 0.0.0.0 --port 8000
  (컨테이너 안에서 127.0.0.1 로 bind 하면 컨테이너 밖에서 접속할 수 없다)

한 프로세스 · 한 포트(8000)에서 모두 내보낸다 → 화면과 API 가 같은 origin 이라 CORS 설정이 필요 없다.
    /api/v1/...   REST + SSE          (api.py)
    /docs         자동 API 문서
    /             대시보드 정적 파일    (static/ — API 라우트를 먼저 등록하고 마지막에 mount)

백그라운드 작업 (이벤트 루프 안의 태스크 3개 + paho 스레드 1개)
    paho 스레드   브로커와 통신, 받은 메시지를 call_soon_threadsafe 로 큐에 넣음   (mqtt_bridge.py)
    pipeline     큐에서 하나씩 꺼내 검증 → 중복 제거 → 저장 → 경보 → SSE          (pipeline.py)
    flusher      0.1초마다 모아 둔 DB 쓰기를 한 트랜잭션으로                       (storage.py)
    watcher      1초마다 stale 판정 · 문 열림 120초 경보 · 오래된 명령 정리
"""
import asyncio
import logging
import os
import re
from contextlib import asynccontextmanager

from fastapi import FastAPI, Request
from fastapi.responses import JSONResponse
from fastapi.staticfiles import StaticFiles

import settings as settings_mod
from alerts import AlertEngine
from api import VERSION, router
from auth import AuthService
from commands import CommandService
from events import EventHub
from mqtt_bridge import MqttBridge
from pipeline import Pipeline
from registry import Registry, now_ms
from storage import Storage

logging.basicConfig(level=logging.INFO, format="%(asctime)s %(levelname)s %(name)s: %(message)s",
                    datefmt="%H:%M:%S")
log = logging.getLogger("campus")
STATIC_DIR = os.path.join(os.path.dirname(os.path.abspath(__file__)), "static")


class _RedactToken(logging.Filter):
    """접근 로그를 켜더라도 SSE 주소(?token=JWT)의 토큰이 로그에 남지 않게 가린다."""

    def filter(self, record):
        if isinstance(record.args, tuple) and len(record.args) >= 3 and isinstance(record.args[2], str):
            args = list(record.args)
            args[2] = re.sub(r"(token=)[^&\s]+", r"\1***", args[2])
            record.args = tuple(args)
        return True


logging.getLogger("uvicorn.access").addFilter(_RedactToken())


async def _flusher(storage: Storage) -> None:
    while True:
        await asyncio.sleep(0.1)
        await storage.flush()


async def _watcher(app: FastAPI) -> None:
    st, tick = app.state, 0
    while True:
        await asyncio.sleep(1.0)
        tick += 1
        try:
            now = now_ms()
            st.pipeline.sweep(now)                 # 무소식 30초(vent 90초) → stale
            st.alerts.tick(st.registry, now)       # 문 열림 120초 → door_open_long
            if tick % 30 == 0:
                st.commands.cleanup()
            if tick % 60 == 0:
                t = st.pipeline.totals
                log.info("요약: 데이터 %d · 저장 %d · 중복 %d · 거부 %d · 경보 %d · SSE %d명 · 큐 %d · MQTT %s",
                         t["data"], t["stored"], t["duplicates"], t["invalid"], st.alerts.created,
                         st.hub.clients, st.pipeline.queue.qsize(), "연결" if st.bridge.connected else "끊김")
        except Exception:
            log.exception("watcher 오류")


@asynccontextmanager
async def lifespan(app: FastAPI):
    s = settings_mod.load()
    storage = Storage(s.db_path)
    registry = Registry()
    hub = EventHub()

    def emit_alert(alert: dict) -> None:
        storage.add_alert(alert)
        hub.publish("alert", alert)

    alerts = AlertEngine(emit_alert)
    bridge = MqttBridge(s, asyncio.get_running_loop())
    commands = CommandService(s, bridge, storage, hub)
    pipeline = Pipeline(s, registry, storage, alerts, commands, hub)
    await asyncio.to_thread(pipeline.preload)

    app.state.settings, app.state.storage, app.state.registry, app.state.hub = s, storage, registry, hub
    app.state.auth, app.state.alerts, app.state.bridge = AuthService(s), alerts, bridge
    app.state.commands, app.state.pipeline = commands, pipeline

    tasks = [asyncio.create_task(pipeline.run(), name="pipeline"),
             asyncio.create_task(_flusher(storage), name="flusher"),
             asyncio.create_task(_watcher(app), name="watcher")]
    bridge.start(pipeline.submit)
    log.info("시작: 학번 %s · prefix %s · DB %s · 기기 %d대 복원", s.student_id, s.topic_prefix, s.db_path,
             len(registry.all()))
    try:
        yield
    finally:
        bridge.stop()
        for t in tasks:
            t.cancel()
        await asyncio.gather(*tasks, return_exceptions=True)
        await storage.flush()
        storage.close()
        log.info("종료")


app = FastAPI(title="스마트 캠퍼스 IoT", version=VERSION, lifespan=lifespan)
app.include_router(router, prefix="/api/v1")


@app.exception_handler(Exception)
async def _unhandled(request: Request, exc: Exception):
    # 처리하지 못한 예외도 계약대로 JSON 으로 답한다 (기본은 text/plain "Internal Server Error")
    log.exception("처리하지 못한 오류: %s %s", request.method, request.url.path)
    return JSONResponse({"detail": "서버 내부 오류"}, status_code=500)


# 정적 파일은 마지막에 mount 한다 — 먼저 mount 하면 "/" 가 /api 요청까지 가로챈다.
app.mount("/", StaticFiles(directory=STATIC_DIR, html=True), name="static")
