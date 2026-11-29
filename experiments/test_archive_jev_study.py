import copy
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest
from unittest.mock import patch

from experiments.archive_jev_study import FILES, MANIFEST, archive, bundle, reconstruct, restore
from storage.events import EventConflict, event_key
from storage.journal import Journal


def make_reports(folder):
    for i, name in enumerate(FILES):
        data = {"study": name, "street": "río", "sample": "a" * (170000 if i == 1 else i)}
        (folder / name).write_bytes((json.dumps(data, ensure_ascii=False, indent=2)+"\r\n").encode())


class Ack:
    status = 200

    def __init__(self, n):
        self.n = n

    def __enter__(self):
        return self

    def __exit__(self, *args):
        pass

    def read(self, max_bytes):
        return json.dumps({"accepted": self.n}).encode()


class StudyArchiveTests(unittest.TestCase):
    def test_reconstruction_exact_bytes_conflict_and_missing_file(self):
        with TemporaryDirectory() as root:
            folder = Path(root)
            db = folder / "log.sqlite"
            make_reports(folder)
            with patch("experiments.archive_jev_study._connection", side_effect=AssertionError("network")):
                first = archive(folder, db, study_id="test")
                second = archive(folder, db, study_id="test")
            self.assertEqual(first, second)
            self.assertEqual((first["events"], first["confirmed"]), (8, 0))
            self.assertEqual(restore(first["backup"], folder / "restored"), 5)
            self.assertEqual(restore(first["backup"], folder / "restored"), 5)
            for name in FILES:
                self.assertEqual((folder / name).read_bytes(), (folder / "restored" / name).read_bytes())
            (folder / FILES[0]).write_text('{"different": true}')
            with self.assertRaises(EventConflict):
                archive(folder, db, study_id="test")
            (folder / FILES[-1]).unlink()
            missing_db = folder / "other.sqlite"
            with self.assertRaises(FileNotFoundError):
                archive(folder, missing_db)
            self.assertFalse(missing_db.exists())

    def test_missing_corrupt_and_duplicate_are_rejected(self):
        with TemporaryDirectory() as root:
            folder = Path(root)
            make_reports(folder)
            original = bundle(folder, "test")
            for invalid in (original + original[:1], original[1:], original[:-1]):
                with self.assertRaises(ValueError):
                    reconstruct(invalid)
            corrupt = copy.deepcopy(original)
            corrupt[0]["payload"]["b64"] = "b29wcw=="
            with self.assertRaisesRegex(ValueError, "SHA"):
                reconstruct(corrupt)
            corrupt = copy.deepcopy(original)
            next(e for e in corrupt if e["kind"] == MANIFEST)["payload"]["files"][0]["name"] = "../another.json"
            with self.assertRaises(ValueError):
                reconstruct(corrupt)
            (folder / "out").mkdir()
            (folder / "out" / FILES[0]).write_text("other data")
            receipt = archive(folder, folder / "db.sqlite")
            with self.assertRaises(EventConflict):
                restore(receipt["backup"], folder / "out")
            self.assertFalse((folder / "out" / FILES[1]).exists())

    def test_lost_receipt_redelivers_idempotently_scopes_and_confirms(self):
        with TemporaryDirectory() as root:
            folder = Path(root)
            db = folder / "journal.sqlite"
            make_reports(folder)
            journal = Journal(db)
            journal.append("other", 1, 2, "other", {"other": True})
            remote = {}
            requests = []
            def transmit(request, timeout):
                sent = json.loads(request.data)["events"]
                requests.append(sent)
                for event in sent:
                    self.assertEqual(remote.setdefault(event_key(event), event), event)
                    self.assertEqual(event["session_id"], "estudio/test")
                if len(requests) == 1:
                    raise TimeoutError("lost ACK")
                return Ack(len(sent))
            with patch("experiments.archive_jev_study._connection", return_value=("https://invalid.test", "fake")), \
                    patch("storage.sync.build_opener") as opener:
                opener.return_value.open.side_effect = transmit
                with self.assertRaises(TimeoutError):
                    archive(folder, db, study_id="test", send=True)
                self.assertEqual(archive(folder, db, study_id="test")["confirmed"], 0)
                receipt = archive(folder, db, study_id="test", send=True)
                again = archive(folder, db, study_id="test", send=True)
            self.assertEqual(requests[0], requests[1])
            self.assertEqual((len(remote), len(requests)), (8, 2))
            self.assertEqual((receipt["status"], receipt["confirmed"], receipt["pending"]), ("confirmed", 8, 0))
            self.assertEqual(again["acknowledged_this_sync"], 0)
            self.assertEqual(len(journal.pending()), 1)
            self.assertEqual(journal.pending()[0][1]["session_id"], "other")
