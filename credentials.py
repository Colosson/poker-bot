"""Project-specific credentials, read only by clients that actually use them."""

import os
import re
import subprocess
from pathlib import Path


KEY_FILE = Path.home() / ".config" / "poker-practica" / "typesafe.key"
OPENAI_KEY_FILE = Path.home() / ".config" / "poker-practica" / "openai.key"


def enable_jev():
    if not os.environ.get("TYPESAFE_API_KEY") and KEY_FILE.is_file():
        if KEY_FILE.stat().st_mode & 0o077:
            raise PermissionError(f"Se requieren permisos 0600 en {KEY_FILE}")
        os.environ["TYPESAFE_API_KEY"] = KEY_FILE.read_text().strip()


def enable_reviewer():
    if not os.environ.get("OPENAI_API_KEY") and OPENAI_KEY_FILE.is_file():
        if OPENAI_KEY_FILE.stat().st_mode & 0o077:
            raise PermissionError(f"Se requieren permisos 0600 en {OPENAI_KEY_FILE}")
        os.environ["OPENAI_API_KEY"] = OPENAI_KEY_FILE.read_text().strip()


def import_copied_key():
    # An explicit, one-off CLI action. Do not print or pass the value as an argument.
    key = subprocess.check_output(["/usr/bin/pbpaste"]).decode().strip()
    if not re.fullmatch(r"(?:apikey_|ts_)[A-Za-z0-9_.-]{16,400}", key):
        raise SystemExit("El portapapeles no contiene una clave de TypeSafe reconocida.")
    KEY_FILE.parent.mkdir(mode=0o700, parents=True, exist_ok=True)
    with os.fdopen(os.open(KEY_FILE, os.O_WRONLY | os.O_CREAT | os.O_EXCL, 0o600), "w") as f:
        f.write(key + "\n")
    subprocess.run(["/usr/bin/pbcopy"], input=b"", check=True)
    print("Clave dedicada guardada con permisos 0600. Portapapeles vacío.")


if __name__ == "__main__":
    import argparse
    parser = argparse.ArgumentParser()
    parser.add_argument("action", choices=["import-copied-typesafe-key"])
    parser.parse_args()
    import_copied_key()
