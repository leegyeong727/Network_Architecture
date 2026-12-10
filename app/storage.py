"""SQLite 저장소.

- 쓰기: 쓰기 전용 연결 1개. 들어온 쓰기를 모아 두었다가 0.1초마다 트랜잭션 하나로 묶어 쓴다(batch).
        → 폭주(burst) 때도 메시지마다 디스크 동기화를 하지 않는다. 쓰기는 이 연결 하나로만 하므로 잠금 충돌이 없다.
- 읽기: 스레드마다 별도 연결. WAL 모드라 읽기가 쓰기를 막지 않고, 쓰기도 읽기를 막지 않는다.
- 중복 저장 방지의 최종 방어선: readings 의 PRIMARY KEY (device_id, seq) + INSERT OR IGNORE.
SQLite 는 동기(blocking) 라이브러리이므로 이벤트 루프를 막지 않게 asyncio.to_thread 로 부른다.
"""
import asyncio
import json
import logging
import os
import sqlite3
import threading

log = logging.getLogger("campus.storage")

SCHEMA = """
CREATE TABLE IF NOT EXISTS readings (
    device_id   TEXT    NOT NULL,
    seq         INTEGER NOT NULL,
    ts          INTEGER NOT NULL,      -- 기기가 보낸 시각 (epoch ms, 어긋날 수 있음)
    received_at INTEGER NOT NULL,      -- 앱이 받은 시각 (epoch ms, 조회 · 판정 기준)
    data        TEXT    NOT NULL,      -- 시뮬레이터가 보낸 data 그대로 (JSON)
    PRIMARY KEY (device_id, seq)
);
CREATE INDEX IF NOT EXISTS readings_by_rx ON readings(device_id, received_at);

CREATE TABLE IF NOT EXISTS devices (
    device_id  TEXT PRIMARY KEY,
    type       TEXT NOT NULL,
    room       TEXT NOT NULL,
    first_seen INTEGER NOT NULL
);

CREATE TABLE IF NOT EXISTS alerts (
    alert_id   TEXT PRIMARY KEY,
    type       TEXT NOT NULL,
    device_id  TEXT NOT NULL,
    room       TEXT,
    started_at INTEGER NOT NULL,
    created_at INTEGER NOT NULL,
    message    TEXT
);
CREATE INDEX IF NOT EXISTS alerts_by_created ON alerts(created_at);

CREATE TABLE IF NOT EXISTS commands (
    cmd_id       TEXT PRIMARY KEY,
    device_id    TEXT NOT NULL,
    action       TEXT NOT NULL,
    username     TEXT,
    idem_key     TEXT,
    requested_at INTEGER NOT NULL,
    attempts     INTEGER NOT NULL DEFAULT 1,
    result       TEXT,                 -- acked | state_confirmed | failed (응답한 결과)
    state        TEXT,
    responded_at INTEGER,
    ack_at       INTEGER               -- ack 를 받은 시각 (응답 뒤에 늦게 와도 기록)
);
"""

MAX_I64 = 2 ** 63 - 1


class Storage:
    def __init__(self, path: str):
        self.path = path
        d = os.path.dirname(path)
        if d:
            os.makedirs(d, exist_ok=True)
        self._w = sqlite3.connect(path, check_same_thread=False, isolation_level=None)
        self._w.execute("PRAGMA journal_mode=WAL")
        self._w.execute("PRAGMA synchronous=NORMAL")
        self._w.executescript(SCHEMA)
        self._wlock = threading.Lock()
        self._pending: list[tuple[str, tuple]] = []     # 이벤트 루프 스레드에서만 건드린다
        self._local = threading.local()
        self.write_errors = 0

    # ── 쓰기 ────────────────────────────────────────────
    def enqueue(self, sql: str, params: tuple) -> None:
        self._pending.append((sql, params))

    def add_reading(self, device_id: str, seq: int, ts: int, received_at: int, data: dict) -> None:
        self.enqueue("INSERT OR IGNORE INTO readings(device_id, seq, ts, received_at, data) VALUES (?,?,?,?,?)",
                     (device_id, seq, ts, received_at, json.dumps(data, ensure_ascii=False, separators=(",", ":"))))

    def add_device(self, device_id: str, kind: str, room: str, first_seen: int) -> None:
        self.enqueue("INSERT INTO devices(device_id, type, room, first_seen) VALUES (?,?,?,?) "
                     "ON CONFLICT(device_id) DO UPDATE SET type=excluded.type, room=excluded.room",
                     (device_id, kind, room, first_seen))

    def add_alert(self, a: dict) -> None:
        self.enqueue("INSERT OR IGNORE INTO alerts(alert_id, type, device_id, room, started_at, created_at, message) "
                     "VALUES (?,?,?,?,?,?,?)",
                     (a["alert_id"], a["type"], a["device_id"], a["room"], a["started_at"], a["created_at"], a["message"]))

    def add_command(self, cmd_id, device_id, action, username, idem_key, requested_at) -> None:
        self.enqueue("INSERT INTO commands(cmd_id, device_id, action, username, idem_key, requested_at) "
                     "VALUES (?,?,?,?,?,?)", (cmd_id, device_id, action, username, idem_key, requested_at))

    def finish_command(self, cmd_id, attempts, result, state, responded_at) -> None:
        self.enqueue("UPDATE commands SET attempts=?, result=?, state=?, responded_at=? WHERE cmd_id=?",
                     (attempts, result, state, responded_at, cmd_id))

    def command_acked(self, cmd_id, ack_at) -> None:
        self.enqueue("UPDATE commands SET ack_at=? WHERE cmd_id=? AND ack_at IS NULL", (ack_at, cmd_id))

    async def flush(self) -> int:
        """모아 둔 쓰기를 트랜잭션 하나로 실행한다. 쓴 개수를 돌려준다."""
        if not self._pending:
            return 0
        batch, self._pending = self._pending, []
        try:
            await asyncio.to_thread(self._write_batch, batch)
        except sqlite3.Error:
            self.write_errors += 1
            log.exception("DB 쓰기 실패 — %d건을 잃었습니다", len(batch))
            return 0
        return len(batch)

    def _write_batch(self, batch):
        with self._wlock:
            self._w.execute("BEGIN")
            try:
                for sql, params in batch:
                    self._w.execute(sql, params)
                self._w.execute("COMMIT")
            except BaseException:
                self._w.execute("ROLLBACK")
                raise

    # ── 읽기 ────────────────────────────────────────────
    def _reader(self) -> sqlite3.Connection:
        c = getattr(self._local, "conn", None)
        if c is None:
            c = sqlite3.connect(self.path, check_same_thread=False)
            c.execute("PRAGMA query_only=1")
            self._local.conn = c
        return c

    def readings(self, device_id: str, frm: int | None, to: int | None, after_seq: int, limit: int):
        """seq 오름차순으로 limit+1 개까지 읽는다 (하나 더 읽어서 다음 페이지가 있는지 안다)."""
        rows = self._reader().execute(
            "SELECT seq, ts, received_at, data FROM readings "
            "WHERE device_id=? AND seq>? AND received_at>=? AND received_at<=? ORDER BY seq LIMIT ?",
            (device_id, after_seq, -MAX_I64 if frm is None else frm, MAX_I64 if to is None else to, limit + 1),
        ).fetchall()
        return rows

    def alerts(self, frm: int | None, to: int | None):
        return self._reader().execute(
            "SELECT alert_id, type, device_id, room, started_at, created_at, message FROM alerts "
            "WHERE created_at>=? AND created_at<=? ORDER BY created_at, alert_id",
            (-MAX_I64 if frm is None else frm, MAX_I64 if to is None else to),
        ).fetchall()

    def recent_commands(self, limit: int = 20):
        return self._reader().execute(
            "SELECT cmd_id, device_id, action, username, requested_at, attempts, result, state, responded_at, ack_at "
            "FROM commands ORDER BY requested_at DESC LIMIT ?", (limit,)).fetchall()

    def find_command_by_key(self, username: str, idem_key: str, since: int):
        return self._reader().execute(
            "SELECT cmd_id, device_id, action, result, state FROM commands "
            "WHERE username=? AND idem_key=? AND requested_at>=? AND result IS NOT NULL "
            "ORDER BY requested_at DESC LIMIT 1", (username, idem_key, since)).fetchone()

    def load_devices(self):
        """[(device_id, type, room, first_seen, last_seen)] — 재시작 때 기기 목록 복원용."""
        return self._reader().execute(
            "SELECT d.device_id, d.type, d.room, d.first_seen, "
            "(SELECT MAX(received_at) FROM readings r WHERE r.device_id = d.device_id) FROM devices d").fetchall()

    def recent_seqs(self, device_id: str, n: int):
        return [r[0] for r in self._reader().execute(
            "SELECT seq FROM readings WHERE device_id=? ORDER BY seq DESC LIMIT ?", (device_id, n))]

    def counts(self):
        return dict(self._reader().execute("SELECT device_id, COUNT(*) FROM readings GROUP BY device_id").fetchall())

    def close(self):
        with self._wlock:
            self._w.close()
