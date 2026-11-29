import json
from pathlib import Path
import sqlite3
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from experiments.archive import archive
from storage.events import EventConflict
from storage.journal import Journal


def result_file(directory, seats, blocks=2, *, requested=None, partial=False):
    count = requested if requested is not None else blocks
    deals = [{"seed": 1000+i, "rules_bb100": float(-i), "jev_bb100": float(i), "delta_bb100": float(2*i)}
             for i in range(blocks)]
    occupancy = {
        "completed_deal_blocks": blocks, "completed_hands_per_policy": blocks * seats,
        "status": "provider_fallback" if partial else "complete",
        "deal_results": [] if partial else deals, "known_cost_usd": .001,
        "decision_examples": [{"deal": 1000, "hero": 0, "seq": 1, "chosen": "check"}],
    }
    report = {"mode": "match", "live_jev": True, "model": "test-model", "strategy_sha256": "test-hash",
              "profile": "study", "trials": 72, "table_settings": {"big_blind": 100},
              "holdout_seed_start": 1000, "requested_seeds_per_occupancy": count,
              "occupancies": {str(seats): occupancy}}
    path = directory / f"mesa-{seats}.json"
    path.write_text(json.dumps(report), encoding="utf-8")
    return path


def decision_checkpoint(directory, seats, rows):
    path = directory / f"mesa-{seats}.sqlite3"
    config = json.loads((directory / f"mesa-{seats}.json").read_bytes())
    with sqlite3.connect(path) as db:
        db.executescript("""
            CREATE TABLE settings(id INTEGER PRIMARY KEY, config TEXT);
            CREATE TABLE decision(n INTEGER, deal INTEGER, hero INTEGER, seq INTEGER, attempt INTEGER,
                status TEXT, chosen TEXT, inputs INTEGER, outputs INTEGER, latency REAL,
                street TEXT, pot INTEGER, equity REAL, pot_odds REAL, private_field TEXT);
        """)
        db.execute("INSERT INTO settings VALUES(1,?)", (json.dumps(config),))
        for hero, attempt, status, chosen, inputs in rows:
            db.execute("INSERT INTO decision VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                       (seats, 1000, hero, 3, attempt, status, chosen, inputs, None, 10.5,
                        "flop", 100, .65, .2, "private-dummy-field"))
        # Unrelated checkpoint rows outside the requested window must stay local.
        db.execute("INSERT INTO decision VALUES(?,?,?,?,?,?,?,?,?,?,?,?,?,?,?)",
                   (seats, 999, 0, 0, 1, "ok", "fold", 1, 0, 11, "preflop", 3, .2, .5, "private"))
    return path


class Response:
    status = 200

    def __init__(self, count):
        self.count = count

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self, size):
        return json.dumps({"accepted": self.count}).encode()


class TestArchive(unittest.TestCase):
    def test_new_decisions_leave_previously_archived_deal_and_summary_unchanged(self):
        with TemporaryDirectory() as work:
            directory = Path(work)
            db = directory / "journal.sqlite3"
            for n in (2, 3):
                result_file(directory, n)
            archive(directory, db, study_id="upgrade", offline=True)
            journal = Journal(db)
            originals = journal.events("estudio/upgrade")
            journal.acknowledge([i for i, _ in journal.pending()])
            decision_checkpoint(directory, 2, [(0, 1, "timeout", None, None),
                    (0, 2, "ok", "call", 88), (1, 1, "ok", "check", None),
                    (1, 2, "pending", None, None)])
            decision_checkpoint(directory, 3, [(0, 1, "ok", "raise_to_200", 55)])
            with patch("storage.sync.build_opener", side_effect=AssertionError("unexpected network")):
                first = archive(directory, db, study_id="upgrade", offline=True)
                second = archive(directory, db, study_id="upgrade", offline=True)
            self.assertEqual(first, second)
            self.assertEqual(first["successful_jev_decisions"], 3)
            self.assertEqual(first["confirmed_in_snapshot"], len(originals))
            self.assertEqual(first["pending_in_snapshot"], 3)
            all_events = journal.events("estudio/upgrade")
            self.assertEqual([e for e in all_events if e["kind"] != "study_jev_decision"], originals)
            detailed = [e["payload"] for _, e in journal.pending()]
            self.assertEqual({(e["occupancy"], e["hero"], e["chosen"]) for e in detailed},
                             {(2, 0, "call"), (2, 1, "check"), (3, 0, "raise_to_200")})
            call = next(e for e in detailed if e["chosen"] == "call")
            self.assertEqual((call["seed"], call["seq"], call["attempt"], call["street"]), (1000, 3, 2, "flop"))
            self.assertEqual((call["pot"], call["equity"], call["pot_odds"]), (100, .65, .2))
            self.assertEqual((call["input_tokens"], call["output_tokens"], call["latency_ms"]), (88, None, 10.5))
            self.assertNotIn("private-dummy-field", Path(first["backup"]).read_text())
            self.assertTrue(all(e["status"] == "ok" for e in detailed))

    def test_complete_checkpoint_count_and_settings_must_match_report(self):
        with TemporaryDirectory() as work:
            directory = Path(work)
            db = directory / "journal.sqlite3"
            src = result_file(directory, 2)
            report = json.loads(src.read_bytes())
            result = report["occupancies"]["2"]
            result.update(jev_calls=3, fallbacks={"timeout": 1})
            src.write_text(json.dumps(report))
            with self.assertRaisesRegex(ValueError, "faltan"):
                archive(directory, db, offline=True)
            checkpoint = decision_checkpoint(directory, 2, [(0, 1, "ok", "call", 20)])
            with self.assertRaisesRegex(ValueError, "se esperaban 2"):
                archive(directory, db, offline=True)
            with sqlite3.connect(checkpoint) as saved:
                saved.execute("UPDATE settings SET config='{}'")
            with self.assertRaisesRegex(ValueError, "configuración"):
                archive(directory, db, offline=True)
            self.assertFalse(db.exists())

    def test_offline_backup_and_idempotence_only_log_published_granularity(self):
        with TemporaryDirectory() as work:
            directory = Path(work)
            db = directory / "journal.sqlite3"
            first = result_file(directory, 2)
            result_file(directory, 4, blocks=1, requested=2, partial=True)
            with patch("experiments.archive._connection", side_effect=AssertionError("Offline credential access")), \
                    patch("storage.sync.build_opener", side_effect=AssertionError("Offline network access")):
                one = archive(directory, db, study_id="sample", offline=True)
                backup = Path(one["backup"]).read_bytes()
                first.write_text(json.dumps(json.loads(first.read_bytes()), indent=4, sort_keys=True))
                two = archive(directory, db, study_id="sample", offline=True)
            self.assertEqual(one, two)
            self.assertEqual(one["events_in_snapshot"], 4)
            self.assertEqual(one["confirmed_in_snapshot"], 0)
            events = Journal(db).events("estudio/sample")
            self.assertEqual(len(events), 4)
            self.assertEqual(set(e["kind"] for e in events), {"study_occupancy", "study_deal"})
            self.assertEqual(backup, Path(two["backup"]).read_bytes())
            parsed = [json.loads(line) for line in backup.splitlines()]
            self.assertCountEqual(parsed, events)
            four = next(e["payload"] for e in events if e["hand"] == 4)
            self.assertEqual(four["published_deal_count"], 0)
            self.assertEqual(four["results"]["completed_hands_per_policy"], 4)
            self.assertEqual(four["results"]["decision_examples"][0]["chosen"], "check")

    def test_resumed_study_adds_summary_revision_and_conflicting_deal_is_rejected(self):
        with TemporaryDirectory() as work:
            directory = Path(work)
            db = directory / "journal.sqlite3"
            result_file(directory, 3, blocks=1, requested=2, partial=True)
            archive(directory, db, study_id="study", offline=True)
            src = result_file(directory, 3)
            final = archive(directory, db, study_id="study", offline=True)
            self.assertEqual(final["events_in_snapshot"], 3)
            historical = Journal(db).events("estudio/study")
            self.assertEqual(len(historical), 4)
            changed = json.loads(src.read_bytes())
            changed["occupancies"]["3"]["deal_results"][0]["jev_bb100"] = 25
            src.write_text(json.dumps(changed))
            with self.assertRaises(EventConflict):
                archive(directory, db, study_id="study", offline=True)
            self.assertEqual(historical, Journal(db).events("estudio/study"))

    def test_sync_receipts_survive_interrupted_batch_and_ignore_other_sessions(self):
        with TemporaryDirectory() as work:
            directory = Path(work)
            db = directory / "journal.sqlite3"
            journal = Journal(db)
            journal.append("not-the-study", 1, 0, "decision", {"chosen": "check"})
            result_file(directory, 2, blocks=102)
            batches = []

            def accept(request, timeout):
                events = json.loads(request.data)["events"]
                self.assertTrue(all(e["session_id"] == "estudio/study" for e in events))
                batches.append(len(events))
                if len(batches) == 2:
                    raise TimeoutError("mock transport interrupted")
                return Response(len(events))

            with patch("experiments.archive._connection", return_value=("https://invalid.test", "test")), \
                    patch("storage.sync.build_opener") as opener:
                opener.return_value.open.side_effect = accept
                first = archive(directory, db, study_id="study")
                self.assertEqual(first["status"], "pending")
                self.assertEqual(first["acknowledged_this_sync"], 100)
                self.assertEqual(first["confirmed_in_snapshot"], 100)
                self.assertEqual(first["pending_in_snapshot"], 3)
                recovered = archive(directory, db, study_id="study")
                repeated = archive(directory, db, study_id="study")
            self.assertEqual(batches, [100, 3, 3])
            self.assertEqual(recovered["confirmed_in_snapshot"], 103)
            self.assertEqual(recovered["acknowledged_this_sync"], 3)
            self.assertEqual(repeated["acknowledged_this_sync"], 0)
            self.assertEqual(journal.pending()[0][1]["session_id"], "not-the-study")

    def test_duplicate_seed_rejected_before_any_writes(self):
        with TemporaryDirectory() as work:
            directory = Path(work)
            db = directory / "journal.sqlite3"
            src = result_file(directory, 6)
            report = json.loads(src.read_bytes())
            deals = report["occupancies"]["6"]["deal_results"]
            deals[1]["seed"] = deals[0]["seed"]
            src.write_text(json.dumps(report))
            with self.assertRaises(ValueError):
                archive(directory, db, study_id="invalid", offline=True)
            self.assertFalse(db.exists())


if __name__ == "__main__":
    unittest.main()
