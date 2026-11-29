"""Synchronize a local journal. Run python3 -m storage.sync --help."""

import argparse
import json
import os
from http.client import HTTPException
from pathlib import Path
from urllib.parse import urlsplit
from urllib.request import HTTPRedirectHandler, Request, build_opener

from .events import compact
from .journal import Journal


class _NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def sync(journal, url, token, timeout=10):
    parsed = urlsplit(url)
    local = parsed.scheme == "http" and parsed.hostname in ("127.0.0.1", "localhost", "::1")
    if not parsed.hostname or (not local and parsed.scheme != "https") or parsed.username or parsed.password:
        raise ValueError("Usa la URL HTTPS del servicio o HTTP en localhost")
    if not token:
        raise ValueError("Falta POKER_INGEST_TOKEN")
    endpoint = url.rstrip("/") + "/v1/events"
    opener = build_opener(_NoRedirect())
    count = 0
    while True:
        pending = journal.pending()
        if not pending:
            return count
        events = [event for _, event in pending]
        request = Request(endpoint, compact({"events": events}).encode(), {
            "Content-Type": "application/json", "Authorization": f"Bearer {token}",
        }, method="POST")
        with opener.open(request, timeout=timeout) as response:
            ack = json.loads(response.read(4096))
            if (response.status != 200 or not isinstance(ack, dict) or set(ack) != {"accepted"}
                    or type(ack["accepted"]) is not int or ack["accepted"] != len(pending)):
                raise ValueError("Acuse de lote inválido")
        journal.acknowledge([row_id for row_id, _ in pending])
        count += len(pending)


def main():
    parser = argparse.ArgumentParser(description="Enviar eventos pendientes a Dokploy.")
    parser.add_argument("--db", required=True, help="Ruta al archivo SQLite del laboratorio")
    parser.add_argument("--url", default=os.getenv("POKER_INGEST_URL"), help="URL base del servicio")
    parser.add_argument("--token-file", type=Path, help="Archivo privado que contiene el token")
    args = parser.parse_args()
    if not args.url:
        parser.error("Indica --url o POKER_INGEST_URL")
    try:
        token = args.token_file.read_text().strip() if args.token_file else os.getenv("POKER_INGEST_TOKEN")
        count = sync(Journal(args.db), args.url, token)
    except (OSError, HTTPException, ValueError) as error:
        parser.exit(1, f"No se pudo completar la sincronización: {error}\n")
    print(f"Eventos confirmados: {count}")


if __name__ == "__main__":
    main()
