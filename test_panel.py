import json
import subprocess
import sys
import tempfile
import unittest
from pathlib import Path

from panel import Controller, ROOT


class PanelIntegrationTests(unittest.TestCase):
    def setUp(self):
        folder = tempfile.TemporaryDirectory()
        self.addCleanup(folder.cleanup)
        self.folder = Path(folder.name)

    def test_manual_refresh_restore_and_lock(self):
        args = [sys.executable, str(ROOT / "panel.py"), "--folder", str(self.folder)]
        with subprocess.Popen(args, stdin=subprocess.PIPE, stdout=subprocess.PIPE, text=True) as panel:
            def send(item):
                panel.stdin.write(json.dumps(item) + "\n")
                panel.stdin.flush()
                return json.loads(panel.stdout.readline())

            self.assertEqual(json.loads(panel.stdout.readline())["status"], "idle")
            self.assertEqual(send({"cmd":"start","mode":"manual","entry":300,"big_blind":10})["status"], "running")
            second = subprocess.run(args, input="", capture_output=True, text=True, timeout=5)
            self.assertNotEqual(second.returncode, 0)
            self.assertIn("otro panel", json.loads(second.stdout)["message"])
            self.assertIsNone(send({"cmd":"hand","kind":"pfr"})["metrics"]["net"])
            send({"cmd":"hand","kind":"folded"})
            send({"cmd":"rebuy","amount":100})
            stopped = send({"cmd":"stop","stack":410})
            self.assertEqual(stopped["status"], "stopped")
            metrics = stopped["metrics"]
            self.assertEqual((metrics["pfr_pct"],metrics["vpip_pct"],metrics["net"],metrics["bb100"]), (50,50,10,50))
            panel.stdin.close()
            self.assertEqual(panel.wait(timeout=5),0)
        last = Controller(self.folder).view()
        self.assertEqual(last["session_id"], stopped["session_id"])
        self.assertEqual(last["metrics"], stopped["metrics"])

    def test_start_stop_and_new_practice_complete(self):
        ctl = Controller(self.folder, surface="pixels", hands=8, delay=0)
        self.addCleanup(ctl.shutdown)
        ctl.command({"cmd":"start","mode":"practice"})
        first = ctl.session_id
        ctl.command({"cmd":"stop"})
        ctl.child.wait(timeout=12)
        self.assertEqual(ctl.view()["status"], "stopped")
        ctl.command({"cmd":"start","mode":"practice"})
        self.assertNotEqual(ctl.session_id, first)
        ctl.child.wait(timeout=15)
        result = ctl.view()
        self.assertEqual(result["status"], "completed")
        self.assertEqual(result["metrics"]["hands"], 8)
        self.assertEqual(result["metrics"]["jev_calls"], 0)
        self.assertTrue(Path(result["report_path"]).is_file())


if __name__ == "__main__":
    unittest.main()
