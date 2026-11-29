"""Local panel accounting for settled practice hands and manually recorded sessions."""
import json
import sqlite3
from contextlib import closing
from datetime import datetime, timezone
from pathlib import Path


CATEGORIES = ("fold", "call", "raise", "unknown")


def _utc():
    return datetime.now(timezone.utc).isoformat()


def _amount(value, minimum):
    if type(value) is not int or not minimum <= value <= 2**63 - 1:
        raise ValueError(f"Ingresa un número entero de fichas mayor o igual que {minimum}.")
    return value


def _empty(session_id, status):
    return dict(session_id=session_id, status=status, started_utc=None, ended_utc=None, hands=0,
                classified_hands=0, vpip_pct=None, pfr_pct=None, net_chips=None, bb100=None,
                stack=None, invested=None, rebuys=0, decisions=0, jev_calls=0, cost_usd=0.0,
                unknown_cost_calls=0, read_errors=0, table_rake=None, partial_hand=None)


def _percentages(stats, vpip, pfr):
    n = stats["classified_hands"]
    if n:
        stats["vpip_pct"] = 100 * vpip / n
        stats["pfr_pct"] = 100 * pfr / n


def snapshot(db_path, session_id):
    """Read a consistent snapshot without touching an external app or creating the practice database.

    Poker rates only count settled hands. A checked big blind and a walk are dealt hands
    with zero voluntary preflop investment. An in-progress hand may already have API costs.
    """
    path = Path(db_path)
    stats = _empty(session_id, "starting")
    if not path.is_file():
        return stats
    with closing(sqlite3.connect(path.resolve().as_uri() + "?mode=ro", uri=True, timeout=2)) as db:
        if not db.execute("SELECT 1 FROM sqlite_master WHERE type='table' AND name='events'").fetchone():
            return stats
        # Only select the information the panel displays. Full decision payloads contain images'
        # decoded observations, complete menus, policy estimates and other expensive replay fields.
        rows = db.execute("""
            SELECT hand, kind,
                CASE kind
                    WHEN 'session' THEN json_array(json_extract(payload,'$.started_utc'),
                                                   json_extract(payload,'$.target_hands'))
                    WHEN 'hand_start' THEN json_array(json_extract(payload,'$.observed.seats[0].start_stack'))
                    WHEN 'hand_end' THEN json_array(json_extract(payload,'$.net_chips'),
                                                    json_extract(payload,'$.big_blind'),
                                                    json_extract(payload,'$.observed.seats[0].stack'),
                                                    json_extract(payload,'$.table_rake'))
                    WHEN 'decision' THEN json_array(json_extract(payload,'$.observed.street'),
                                                    json_extract(payload,'$.executed'),
                                                    json_extract(payload,'$.request_attempted'),
                                                    json_extract(payload,'$.cost_usd'),
                                                    json_extract(payload,'$.usage_known'),
                                                    json_extract(payload,'$.read_error'))
                    WHEN 'session_end' THEN json_array(json_extract(payload,'$.status'),
                                                       json_extract(payload,'$.ended_utc'))
                END
            FROM events WHERE session_id=? AND kind IN ('session','hand_start','decision','hand_end','session_end')
            ORDER BY hand, seq, id
        """, (session_id,))
        target_hands = None
        vpip = pfr = net = 0
        summed_bb, previous_close = 0.0, None
        priced_hands = bb_hands = 0
        hand_entered = hand_raised = unclassified = False
        for hand, kind, fields in rows:
            data = json.loads(fields)
            if kind == "session":
                stats["started_utc"], target_hands = data
                stats["status"] = "running" if target_hands is not None else "unknown"
            elif kind == "hand_start":
                stats["partial_hand"] = hand
                hand_entered = hand_raised = unclassified = False
                opening = data[0]
                if opening is not None:
                    if stats["invested"] is None:
                        stats["invested"] = opening
                    elif previous_close is not None and opening > previous_close:
                        stats["invested"] += opening - previous_close
                        stats["rebuys"] += 1
                    stats["stack"] = opening
            elif kind == "decision":
                street, executed, attempted, cost, known, error = data
                stats["decisions"] += bool(executed)
                stats["read_errors"] += bool(error)
                if attempted:
                    stats["jev_calls"] += 1
                    if known == 0 or cost is None:
                        stats["unknown_cost_calls"] += 1
                    else:
                        stats["cost_usd"] += cost
                if executed and street is None:
                    unclassified = True
                if street == "preflop" and executed:
                    hand_raised |= executed.startswith("raise_to_")
                    hand_entered |= executed == "call" or hand_raised
            elif kind == "hand_end":
                chips, blind, previous_close, fee = data
                stats["partial_hand"] = None
                stats["hands"] += 1
                if not unclassified:
                    stats["classified_hands"] += 1
                    vpip += hand_entered
                    pfr += hand_raised
                hand_entered = hand_raised = unclassified = False
                if chips is not None:
                    net += chips
                    priced_hands += 1
                    if blind and blind > 0:
                        summed_bb += chips / blind
                        bb_hands += 1
                if fee is not None:
                    stats["table_rake"] = (stats["table_rake"] or 0) + fee
                stats["stack"] = previous_close
            elif kind == "session_end":
                stats["status"], stats["ended_utc"] = data
        if target_hands and stats["hands"] == target_hands and stats["status"] == "running":
            stats["status"] = "completed"
    _percentages(stats, vpip, pfr)
    if stats["hands"] == priced_hands and stats["started_utc"] is not None:
        stats["net_chips"] = net
    if stats["hands"] and stats["hands"] == bb_hands:
        stats["bb100"] = 100 * summed_bb / stats["hands"]
    if stats["unknown_cost_calls"]:
        stats["cost_usd"] = None
    return stats


class ManualJournal:
    """Independent local ledger. No data from this journal enters the practice outbox."""
    def __init__(self, path):
        self.path = Path(path)
        self.path.parent.mkdir(parents=True, exist_ok=True)
        with closing(self._connect()) as db:
            db.execute("PRAGMA journal_mode=WAL")
            db.executescript("""
                CREATE TABLE IF NOT EXISTS manual_sessions (
                    session_id TEXT PRIMARY KEY NOT NULL,
                    entry INTEGER NOT NULL CHECK(entry>0),
                    big_blind INTEGER NOT NULL CHECK(big_blind>0),
                    started_utc TEXT NOT NULL, ended_utc TEXT
                );
                CREATE UNIQUE INDEX IF NOT EXISTS one_open_session ON manual_sessions ((1))
                    WHERE ended_utc IS NULL;
                CREATE TABLE IF NOT EXISTS manual_events (
                    id INTEGER PRIMARY KEY,
                    session_id TEXT NOT NULL REFERENCES manual_sessions(session_id),
                    utc TEXT NOT NULL, kind TEXT NOT NULL, category TEXT, amount INTEGER
                );
                CREATE INDEX IF NOT EXISTS manual_session_events ON manual_events(session_id,id);
            """)

    def _connect(self):
        db = sqlite3.connect(self.path, timeout=3)
        db.execute("PRAGMA foreign_keys=ON")
        return db

    def latest(self):
        with closing(self._connect()) as db:
            row = db.execute("SELECT session_id FROM manual_sessions ORDER BY rowid DESC LIMIT 1").fetchone()
            return row[0] if row else None

    def start(self, session_id, entry=100000, big_blind=10000):
        if not isinstance(session_id, str) or not session_id.strip() or len(session_id) > 128:
            raise ValueError("Identificador de sesión inválido.")
        _amount(entry, 1)
        _amount(big_blind, 1)
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT entry,big_blind,ended_utc FROM manual_sessions WHERE session_id=?",
                             (session_id,)).fetchone()
            if row:
                if row != (entry, big_blind, None):
                    raise ValueError("Esta sesión ya existe con otros datos o está cerrada.")
            else:
                if db.execute("SELECT 1 FROM manual_sessions WHERE ended_utc IS NULL").fetchone():
                    raise ValueError("Ya hay una sesión manual activa.")
                db.execute("INSERT INTO manual_sessions VALUES(?,?,?,?,NULL)", (session_id, entry, big_blind, _utc()))
        return self.snapshot(session_id)

    def _append(self, session_id, kind, category=None, amount=None, close=False):
        with closing(self._connect()) as db, db:
            db.execute("BEGIN IMMEDIATE")
            row = db.execute("SELECT ended_utc FROM manual_sessions WHERE session_id=?", (session_id,)).fetchone()
            if not row or row[0] is not None:
                raise ValueError("La sesión manual no está activa.")
            now = _utc()
            if kind:
                db.execute("INSERT INTO manual_events(session_id,utc,kind,category,amount) VALUES(?,?,?,?,?)",
                           (session_id, now, kind, category, amount))
            if close:
                db.execute("UPDATE manual_sessions SET ended_utc=? WHERE session_id=?", (now, session_id))
        return self.snapshot(session_id)

    def hand(self, session_id, category):
        if category not in CATEGORIES:
            raise ValueError("Selecciona una categoría preflop válida.")
        return self._append(session_id, "hand", category=category)

    def rebuy(self, session_id, amount):
        return self._append(session_id, "rebuy", amount=_amount(amount, 1))

    def balance(self, session_id, stack):
        return self._append(session_id, "balance", amount=_amount(stack, 0))

    def stop(self, session_id, final_stack=None):
        if final_stack is None:
            return self._append(session_id, None, close=True)
        return self._append(session_id, "balance", amount=_amount(final_stack, 0), close=True)

    def snapshot(self, session_id):
        with closing(self._connect()) as db:
            # The session header and its event stream must represent the same boundary.
            db.execute("BEGIN")
            row = db.execute("SELECT entry,big_blind,started_utc,ended_utc FROM manual_sessions WHERE session_id=?",
                             (session_id,)).fetchone()
            if row is None:
                raise ValueError("Sesión manual desconocida.")
            entry, bb, started, ended = row
            stats = _empty(session_id, "stopped" if ended else "running")
            stats.update(started_utc=started, ended_utc=ended, invested=entry, stack=entry)
            vpip = pfr = 0
            for kind, category, amount in db.execute("""
                SELECT kind,category,amount FROM manual_events WHERE session_id=? ORDER BY id
            """, (session_id,)):
                if kind == "hand":
                    stats["hands"] += 1
                    stats["stack"] = None
                    if category != "unknown":
                        stats["classified_hands"] += 1
                        vpip += category in ("raise", "call")
                        pfr += category == "raise"
                elif kind == "rebuy":
                    stats["rebuys"] += 1
                    stats["invested"] += amount
                    if stats["stack"] is not None:
                        stats["stack"] += amount
                elif kind == "balance":
                    stats["stack"] = amount
        _percentages(stats, vpip, pfr)
        if stats["stack"] is not None:
            stats["net_chips"] = stats["stack"] - stats["invested"]
            if stats["hands"]:
                stats["bb100"] = 100 * stats["net_chips"] / bb / stats["hands"]
        return stats
