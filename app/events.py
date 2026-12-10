"""SSE(Server-Sent Events) 허브 — 한 곳에서 만든 이벤트를 접속한 모든 브라우저에 나눠 준다.

연결(브라우저)마다 asyncio.Queue 를 하나씩 둔다. 이벤트를 넣을 때 기다리지 않는다(put_nowait):
느린 브라우저 하나 때문에 MQTT 처리 전체가 멈추면 안 되기 때문이다. 큐가 가득 찬 연결은 그 이벤트를 건너뛴다.
문자열 변환은 이벤트당 한 번만 하고 모든 연결이 같은 문자열을 공유한다.
"""
import asyncio
import json
import logging

log = logging.getLogger("campus.events")

QUEUE_MAX = 2000


def sse_format(event: str, data: dict) -> str:
    # 한 이벤트 = "event:" 줄 + "data:" 줄 + 빈 줄. 빈 줄이 없으면 브라우저가 이벤트를 끝내지 않는다.
    return f"event: {event}\ndata: {json.dumps(data, ensure_ascii=False, separators=(',', ':'))}\n\n"


class EventHub:
    def __init__(self):
        self._clients: set[asyncio.Queue] = set()
        self.dropped = 0          # 느린 연결 때문에 건너뛴 이벤트 수

    @property
    def clients(self) -> int:
        return len(self._clients)

    def subscribe(self) -> asyncio.Queue:
        q: asyncio.Queue = asyncio.Queue(maxsize=QUEUE_MAX)
        self._clients.add(q)
        return q

    def unsubscribe(self, q: asyncio.Queue) -> None:
        self._clients.discard(q)

    def publish(self, event: str, data: dict) -> None:
        if not self._clients:
            return
        chunk = sse_format(event, data)
        for q in self._clients:
            try:
                q.put_nowait(chunk)
            except asyncio.QueueFull:
                self.dropped += 1
