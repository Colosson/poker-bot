"""HTTP ingestion for simulator events. PostgreSQL connection uses libpq environment."""

import hashlib
import hmac
import json
import os
import sys
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

from storage.events import MAX_REQUEST_BYTES, EventConflict, compact, event_key, validate_batch


class PostgresStore:
    def __init__(self):
        import psycopg
        self.connect = psycopg.connect
        with self.connect(connect_timeout=5) as conn:
            conn.execute("""
                CREATE TABLE IF NOT EXISTS poker_events (
                    session_id text NOT NULL, hand bigint NOT NULL, seq bigint NOT NULL,
                    kind text NOT NULL, payload jsonb NOT NULL,
                    received_at timestamptz NOT NULL DEFAULT CURRENT_TIMESTAMP,
                    PRIMARY KEY (session_id, hand, seq, kind)
                )
            """)

    def save(self, events):
        # Consistent acquisition order prevents crossed concurrent batches from deadlocking.
        with self.connect(connect_timeout=5) as conn:
            for event in sorted(events, key=event_key):
                key, body = event_key(event), compact(event["payload"])
                inserted = conn.execute("""
                    INSERT INTO poker_events(session_id,hand,seq,kind,payload)
                    VALUES (%s,%s,%s,%s,%s::jsonb)
                    ON CONFLICT(session_id,hand,seq,kind) DO NOTHING
                """, (*key, body))
                if inserted.rowcount == 0:
                    matches = conn.execute("""
                        SELECT payload = %s::jsonb FROM poker_events
                        WHERE session_id=%s AND hand=%s AND seq=%s AND kind=%s
                    """, (body, *key)).fetchone()
                    if not matches or not matches[0]:
                        raise EventConflict("Conflicto de contenido")

    def ready(self):
        with self.connect(connect_timeout=3) as conn:
            conn.execute("SELECT 1")


def handler_for(store, token_digest):

    class Handler(BaseHTTPRequestHandler):
        timeout = 15

        def reply(self, status, body):
            message = compact(body).encode()
            self.send_response(status)
            self.send_header("Content-Type", "application/json")
            self.send_header("Content-Length", str(len(message)))
            self.end_headers()
            self.wfile.write(message)

        def do_GET(self):
            if self.path != "/healthz":
                return self.reply(404, {"error": "unknown path"})
            try:
                store.ready()
            except Exception:
                return self.reply(503, {"status": "unavailable"})
            self.reply(200, {"status": "ok"})

        def do_POST(self):
            if self.path != "/v1/events":
                return self.reply(404, {"error": "unknown path"})
            scheme, _, value = self.headers.get("Authorization", "").partition(" ")
            if scheme.lower() != "bearer" or not value or not hmac.compare_digest(
                    hashlib.sha256(value.encode()).hexdigest(), token_digest):
                return self.reply(401, {"error": "unauthorized"})
            if self.headers.get_content_type() != "application/json":
                return self.reply(415, {"error": "expected application/json"})
            try:
                size = int(self.headers.get("Content-Length", ""))
            except ValueError:
                return self.reply(411, {"error": "content length required"})
            if not 0 < size <= MAX_REQUEST_BYTES:
                return self.reply(413, {"error": "invalid request size"})
            try:
                message = json.loads(self.rfile.read(size))
                if not isinstance(message, dict) or set(message) != {"events"}:
                    raise ValueError("invalid envelope")
                events = message["events"]
                validate_batch(events)
            except (ValueError, RecursionError):
                return self.reply(400, {"error": "invalid events"})
            try:
                store.save(events)
            except EventConflict:
                return self.reply(409, {"error": "event content conflict"})
            except Exception as error:
                print(f"storage error: {type(error).__name__}", file=sys.stderr, flush=True)
                return self.reply(503, {"error": "storage unavailable"})
            self.reply(200, {"accepted": len(events)})

    return Handler


def main():
    token_digest = os.environ.get("POKER_INGEST_TOKEN_SHA256")
    if not token_digest and os.environ.get("POKER_INGEST_TOKEN"):
        token_digest = hashlib.sha256(os.environ["POKER_INGEST_TOKEN"].encode()).hexdigest()
    if not token_digest or len(token_digest) != 64:
        sys.exit("A valid POKER_INGEST_TOKEN_SHA256 or POKER_INGEST_TOKEN is required")
    server = ThreadingHTTPServer(("0.0.0.0", int(os.getenv("PORT", "8080"))),
                                 handler_for(PostgresStore(), token_digest))
    server.serve_forever()


if __name__ == "__main__":
    main()
