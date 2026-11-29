"""End-to-end test of this process's visible window on an interactive Mac."""

import json
from pathlib import Path
import select
import shutil
import subprocess
from tempfile import TemporaryDirectory
import time

from PIL import Image

from display.board import read, render, targets
from native.build import build
from table.engine import Game


def main():
    with TemporaryDirectory(prefix="poker-native-") as temp:
        game = Game(2, 77)
        original, captured = (Path(temp) / name for name in ("table.png", "capture.png"))
        host = subprocess.Popen([build(), "--test"], stdin=subprocess.PIPE,
                                stdout=subprocess.PIPE, text=True, bufsize=1)

        def request(op, **args):
            host.stdin.write(json.dumps({"op": op, **args}) + "\n")
            host.stdin.flush()
            if not select.select([host.stdout], [], [], 10)[0]:
                raise RuntimeError("El host no respondió en 10 segundos.")
            line = host.stdout.readline()
            if not line:
                raise RuntimeError("El host cerró el canal de control.")
            return json.loads(line)

        def check(reply):
            if not reply.get("ok"):
                raise RuntimeError(reply.get("error", "Fallo del host."))
            return reply

        try:
            for _ in range(2):
                view = game.view()
                render(view).save(original)
                ver = {"hand": view["hand"], "seq": view["seq"]}
                check(request("show", png=str(original), **ver))
                for _ in range(8):
                    result = request("capture", path=str(captured))
                    if result.get("ok") or "foco" not in result.get("error", ""):
                        break
                    time.sleep(.15)
                check(result)
                with Image.open(captured) as image:
                    if read(image) != view:
                        raise RuntimeError("La captura del compositor difiere del estado visible.")
                target = "fold" if not view["done"] else "next"
                x, y = targets(view)[target]
                received = check(request("click", x=x, y=y, **ver))
                if received["click"] != [x, y] or any(received[k] != v for k, v in ver.items()):
                    raise RuntimeError("AppKit no confirmó la posición o la versión.")
                if request("click", x=x, y=y, **ver).get("ok"):
                    raise RuntimeError("La ventana aceptó un clic con una captura ya usada.")
                check(request("poll"))
                if target == "fold":
                    game.act(target)
        except (ValueError, RuntimeError):
            if captured.exists():
                artifacts = Path(__file__).resolve().parent / ".build" / "diagnostics"
                artifacts.mkdir(exist_ok=True)
                for item in (original, captured):
                    shutil.copyfile(item, artifacts / item.name)
            raise
        finally:
            try:
                if host.poll() is None:
                    request("quit")
            finally:
                if host.poll() is None:
                    host.terminate()
                try:
                    host.wait(timeout=2)
                except subprocess.TimeoutExpired:
                    host.kill()
                    host.wait()
        print("ScreenCaptureKit → lectura óptica → clic de AppKit confirmados en dos estados.")


if __name__ == "__main__":
    main()
