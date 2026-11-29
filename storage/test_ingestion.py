"""Run the production HTTP handler, client and store SQL over local test doubles."""

import hashlib
import json
import sqlite3
import sys
import tempfile
import unittest
from contextlib import closing, contextmanager
from http.client import HTTPResponse
from io import BytesIO
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch
from urllib.error import HTTPError
from urllib.request import Request

from deploy.ingest import PostgresStore, handler_for
from storage.events import EventConflict, compact
from storage.journal import Journal
from storage.sync import sync


BASE = "http://127.0.0.1:1"
DUMMY_TOKEN = "unit-test-value"


class Wire:
    """In-memory connection for BaseHTTPRequestHandler and HTTPResponse."""

    def __init__(self, incoming):
        self.incoming = incoming
        self.outgoing = bytearray()

    def makefile(self, *args):
        return BytesIO(self.incoming)

    def settimeout(self, timeout):
        pass

    def sendall(self, data):
        self.outgoing.extend(data)


class IngestionTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.root = Path(directory.name)
        self.sqlite = self.root / "journal.db"
        self.remote = self.root / "remote.db"
        self.journal = Journal(self.sqlite)

        # Keep the store's own transaction boundaries, INSERT and conflict SELECT.
        # Adapt the two differences between psycopg's query syntax and SQLite's.
        @contextmanager
        def connect(**kwargs):
            with closing(sqlite3.connect(self.remote)) as db, db:
                def execute(query, parameters=()):
                    return db.execute(query.replace("%s", "?").replace("::jsonb", ""), parameters)
                yield SimpleNamespace(execute=execute)
        with patch.dict(sys.modules, {"psycopg": SimpleNamespace(connect=connect)}):
            store = PostgresStore()
        base = handler_for(store, hashlib.sha256(DUMMY_TOKEN.encode()).hexdigest())

        class QuietHandler(base):
            def log_message(self, *args):
                pass
        self.handler = QuietHandler

    def dispatch(self, request, timeout=10):
        body = request.data or b""
        lines = [f"{request.get_method()} {request.selector} HTTP/1.0",
                 f"Content-Length: {len(body)}", *[f"{k}: {v}" for k, v in request.header_items()]]
        wire = Wire(("\r\n".join(lines) + "\r\n\r\n").encode() + body)
        self.handler(wire, ("127.0.0.1", 1), SimpleNamespace())
        response = HTTPResponse(Wire(bytes(wire.outgoing)))
        response.begin()
        return response

    def post(self, records, token=DUMMY_TOKEN):
        headers = {"Content-Type": "application/json"}
        if token:
            headers["Authorization"] = f"Bearer {token}"
        req = Request(BASE + "/v1/events", data=compact({"events": records}).encode(), headers=headers)
        with self.dispatch(req) as response:
            return response.status, json.load(response)

    @staticmethod
    def event(seq, chosen="check"):
        return dict(session_id="session-a", hand=1, seq=seq, kind="decision", payload={"chosen": chosen})

    def remote_rows(self):
        with closing(sqlite3.connect(self.remote)) as db:
            return [(seq, json.loads(body)) for seq, body in db.execute(
                "SELECT seq,payload FROM poker_events ORDER BY seq")]

    def test_authenticate_validate_and_acknowledge(self):
        record = self.event(1)
        for token in ("", "wrong"):
            self.assertEqual(self.post([record], token)[0], 401)
        self.assertEqual(self.post([dict(record, hand=True)])[0], 400)
        self.assertEqual(self.remote_rows(), [])
        self.assertEqual(self.post([record]), (200, {"accepted": 1}))
        self.assertEqual(self.post([record, record]), (200, {"accepted": 2}))
        self.assertEqual(self.remote_rows(), [(1, {"chosen": "check"})])

    def test_conflict_rolls_back_earlier_insert_in_same_batch(self):
        self.assertEqual(self.post([self.event(3)])[0], 200)
        self.assertEqual(self.post([self.event(1), self.event(3, "fold")])[0], 409)
        self.assertEqual(self.remote_rows(), [(3, {"chosen": "check"})])

    def test_local_conflict_and_acknowledgement_loss_across_restart(self):
        self.journal.append(**self.event(2))
        self.journal.append(**self.event(2))
        self.journal.append(**self.event(4))
        with self.assertRaises(EventConflict):
            self.journal.append(**self.event(2, "fold"))

        def drop_after_commit(request, timeout):
            with self.dispatch(request, timeout) as response:
                self.assertEqual(response.status, 200)
            raise ConnectionResetError("Simulated loss of acknowledgement")
        with patch("storage.sync.build_opener", return_value=SimpleNamespace(open=drop_after_commit)):
            with self.assertRaises(ConnectionResetError):
                sync(self.journal, BASE, DUMMY_TOKEN)
        self.assertEqual(len(self.remote_rows()), 2)
        reopened = Journal(self.sqlite)
        self.assertEqual(len(reopened.pending()), 2)
        with patch("storage.sync.build_opener", return_value=SimpleNamespace(open=self.dispatch)):
            self.assertEqual(sync(reopened, BASE, DUMMY_TOKEN), 2)
            self.assertEqual(sync(reopened, BASE, DUMMY_TOKEN), 0)
        self.assertEqual(reopened.pending(), [])
        self.assertEqual(len(reopened.events("session-a")), 2)
        self.assertEqual(self.remote_rows(), [(2, {"chosen": "check"}), (4, {"chosen": "check"})])

    def test_sync_rejects_wrong_or_malformed_ack_before_marking_sent(self):
        self.journal.append(**self.event(1))
        for ack in (None, {"accepted": 0}, {"accepted": True}, {"accepted": 1.0}):
            with self.subTest(ack=ack):
                reply = BytesIO(compact(ack).encode())
                reply.status = 200
                opener = SimpleNamespace(open=lambda *args, **kwargs: reply)
                with patch("storage.sync.build_opener", return_value=opener):
                    with self.assertRaises(ValueError):
                        sync(self.journal, BASE, DUMMY_TOKEN)
                self.assertEqual(len(self.journal.pending()), 1)

    def test_sync_propagates_conflict_keeps_pending_batch(self):
        self.post([self.event(2)])
        self.journal.append(**self.event(1))
        self.journal.append(**self.event(2, "fold"))

        def http_opener(req, timeout):
            response = self.dispatch(req, timeout)
            if response.status >= 400:
                raise HTTPError(req.full_url, response.status, response.reason, response.headers, response)
            return response
        with patch("storage.sync.build_opener", return_value=SimpleNamespace(open=http_opener)):
            with self.assertRaises(HTTPError) as error:
                sync(self.journal, BASE, DUMMY_TOKEN)
            self.assertEqual(error.exception.code, 409)
            error.exception.close()
        self.assertEqual(len(self.journal.pending()), 2)
        self.assertEqual(self.remote_rows(), [(2, {"chosen": "check"})])

    def test_report_separates_unknown_cost_and_escapes_event_text(self):
        session = "session<local>"
        priced = dict(occupancy=3, chosen="call", model="<injected>", latency_ms=120,
                      input_tokens=500, output_tokens=40, cost_usd=.000021, usage_known=True)
        self.journal.append(session, 1, 2, "decision", priced)
        self.journal.append(session, 1, 3, "decision", dict(occupancy=3, chosen="fold",
                            latency_ms=500, usage_known=False, cost_usd=0, fallback="timeout"))
        self.journal.append(session, 1, 4, "hand_end", dict(occupancy=3, net_chips=4, big_blind=2))
        report = self.journal.report(session, self.root / "review.html").read_text()
        expected = (3, 1, 2, "+200.00", 500, 40, "0.0000210", "—", 1, 500, 1, 0)
        self.assertIn("".join(f"<td>{cell}</td>" for cell in expected), report)
        self.assertIn("Mano 1", report)
        self.assertIn("session&lt;local&gt;", report)
        self.assertIn("&lt;injected&gt;", report)
        self.assertNotIn("<injected>", report)


if __name__ == "__main__":
    unittest.main()
