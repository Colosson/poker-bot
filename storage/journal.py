"""SQLite event log. Unacknowledged rows are the persistent outbox."""

import json
import sqlite3
from contextlib import closing
from pathlib import Path

from .events import MAX_BATCH, MAX_REQUEST_BYTES, EventConflict, compact, event_key, validate_event


class Journal:
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db, db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS events (
                    id INTEGER PRIMARY KEY,
                    session_id TEXT NOT NULL,
                    hand INTEGER NOT NULL,
                    seq INTEGER NOT NULL,
                    kind TEXT NOT NULL,
                    payload TEXT NOT NULL,
                    sent INTEGER NOT NULL DEFAULT 0,
                    UNIQUE (session_id, hand, seq, kind)
                );
                CREATE INDEX IF NOT EXISTS pending_by_id ON events(id) WHERE sent=0;
            """)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=15)
        db.row_factory = sqlite3.Row
        return db

    def append(self, session_id, hand, seq, kind, payload):
        event = dict(session_id=session_id, hand=hand, seq=seq, kind=kind, payload=payload)
        validate_event(event)
        key, body = event_key(event), compact(payload)
        with closing(self._connect()) as db, db:
            row = db.execute("""
                INSERT INTO events(session_id, hand, seq, kind, payload)
                VALUES (?, ?, ?, ?, ?) ON CONFLICT(session_id, hand, seq, kind) DO NOTHING
            """, (*key, body))
            if row.rowcount == 0:
                stored = db.execute("""
                    SELECT payload FROM events WHERE session_id=? AND hand=? AND seq=? AND kind=?
                """, key).fetchone()
                if stored["payload"] != body:
                    raise EventConflict("La clave de evento ya tiene otro contenido")

    def pending(self):
        with closing(self._connect()) as db:
            rows = db.execute("""
                SELECT id, session_id, hand, seq, kind, payload FROM events
                WHERE sent=0 ORDER BY id LIMIT ?
            """, (MAX_BATCH,)).fetchall()
        batch, size = [], len('{"events":[]}')
        for row in rows:
            event = self._event(row)
            size += len(compact(event).encode()) + 1
            if size > MAX_REQUEST_BYTES:
                break
            batch.append((row["id"], event))
        return batch

    def acknowledge(self, ids):
        with closing(self._connect()) as db, db:
            db.executemany("UPDATE events SET sent=1 WHERE id=?", [(i,) for i in ids])

    @staticmethod
    def _event(row):
        return dict(session_id=row["session_id"], hand=row["hand"], seq=row["seq"],
                    kind=row["kind"], payload=json.loads(row["payload"]))

    def events(self, session_id):
        with closing(self._connect()) as db:
            return [self._event(row) for row in db.execute("""
                SELECT * FROM events WHERE session_id=? ORDER BY hand, seq, id
            """, (session_id,))]

    def report(self, session_id, output_path):
        from .report import write_report
        return write_report(session_id, self.events(session_id), output_path)
