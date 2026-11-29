"""Partition and reconstruct the five published JSON artifacts using the Dokploy event journal."""

import argparse
import base64
from hashlib import sha256
from http.client import HTTPException
import json
import os
from pathlib import Path
from tempfile import NamedTemporaryFile

from experiments.archive import _backup, _connection, _StudyQueue
from storage.events import EventConflict, compact, event_key, validate_event
from storage.journal import Journal
from storage.sync import sync


ROOT = Path(__file__).resolve().parents[1]
DEFAULT = ROOT / "runs" / "mejoras-jev-20261128"
DEFAULT_DB = ROOT / "runs" / "poker.sqlite3"
FILES = ("distribucion.json", "continuaciones.json", "lecturas.json", "ab.json", "ablacion-lecturas.json")
PART_BYTES = 60 * 1024
MANIFEST = "study_result_manifest"
PART = "study_result_part"


def digest(data):
    return sha256(data).hexdigest()


def bundle(folder, session):
    """IDs are stable across retries; the source checksums include original whitespace and line endings."""
    events, listing = [], []
    for number, name in enumerate(FILES, 1):
        raw = (folder / name).read_bytes()
        if not isinstance(json.loads(raw), dict):
            raise ValueError(f"{name} debe ser un informe JSON")
        chunks = [raw[i:i + PART_BYTES] for i in range(0, len(raw), PART_BYTES)]
        listing.append(dict(file=number, name=name, bytes=len(raw), sha256=digest(raw), parts=len(chunks)))
        for i, chunk in enumerate(chunks):
            events.append(dict(session_id=session, hand=number, seq=i, kind=PART, payload={
                "sha256": digest(chunk), "b64": base64.b64encode(chunk).decode("ascii")}))
    events.append(dict(session_id=session, hand=0, seq=0, kind=MANIFEST, payload={
        "version": 1, "encoding": "base64", "files": listing, "files_sha256": digest(compact(listing).encode())}))
    for e in events:
        validate_event(e)
    return events


def reconstruct(events):
    """Return verified original bytes from JSONL or event rows exported by PostgreSQL."""
    manifests = [e for e in events if e["kind"] == MANIFEST]
    if len(manifests) != 1:
        raise ValueError("Se necesita exactamente un manifiesto")
    m = manifests[0]
    meta = m["payload"]
    files = meta["files"]
    if ((m["hand"], m["seq"]) != (0, 0) or meta["version"] != 1 or meta["encoding"] != "base64"
            or meta["files_sha256"] != digest(compact(files).encode())
            or [f["name"] for f in files] != list(FILES)):
        raise ValueError("El manifiesto es inválido")
    entries = {}
    for event in events:
        validate_event(event)
        key = event_key(event)
        if key in entries or event["session_id"] != m["session_id"]:
            raise ValueError("Evento duplicado o sesión equivocada")
        entries[key] = event["payload"]
    del entries[event_key(m)]
    result = {}
    for number, info in enumerate(files, 1):
        if info["file"] != number or type(info["parts"]) is not int or not 0 < info["parts"] <= len(events):
            raise ValueError("Índice o número de partes inválido")
        data = bytearray()
        for i in range(info["parts"]):
            piece = entries.pop((m["session_id"], number, i, PART), None)
            if piece is None:
                raise ValueError("Falta una parte del archivo")
            chunk = base64.b64decode(piece["b64"], validate=True)
            if digest(chunk) != piece["sha256"]:
                raise ValueError("SHA de parte inválido")
            data.extend(chunk)
        if len(data) != info["bytes"] or digest(data) != info["sha256"]:
            raise ValueError("Tamaño o SHA de archivo inválido")
        result[info["name"]] = bytes(data)
    if entries:
        raise ValueError("Hay eventos ajenos al manifiesto")
    return result


def archive(folder, db, *, send=False, study_id=None):
    folder = Path(folder).resolve()
    session = "estudio/" + (study_id or folder.name)
    expected = bundle(folder, session)
    reconstruct(expected)
    index = {event_key(e): e for e in expected}
    journal = Journal(db)
    for previous in journal.events(session):
        if previous != index.get(event_key(previous)):
            raise EventConflict("La sesión ya guarda resultados diferentes")
    for event in expected:
        journal.append(*event_key(event), event["payload"])
    saved = journal.events(session)
    verified = reconstruct(saved)
    backup = folder / "archivo-resultados.jsonl"
    _backup(saved, backup)
    queue = _StudyQueue(journal, session)
    if send and queue.pending():
        url, token = _connection()
        sync(queue, url, token)
    count = queue.confirmed(expected)
    if send and count != len(expected):
        raise ValueError("Falta la confirmación de eventos del estudio")
    return dict(session_id=session, status="confirmed" if count == len(expected) else "local",
                database=str(journal.path.resolve()), backup=str(backup), events=len(expected),
                confirmed=count, pending=len(expected)-count, acknowledged_this_sync=queue.acknowledged,
                files=[{"name": n, "bytes": len(b), "sha256": digest(b)} for n, b in verified.items()])


def restore(jsonl, directory):
    events = [json.loads(line) for line in Path(jsonl).read_text().splitlines() if line.strip()]
    files = reconstruct(events)
    directory = Path(directory)
    directory.mkdir(parents=True, exist_ok=True)
    for name, raw in files.items():
        path = directory / name
        if path.exists() and path.read_bytes() != raw:
            raise EventConflict(f"El archivo de destino {name} ya contiene otros datos")
    for name, raw in files.items():
        path = directory / name
        if not path.exists():
            with NamedTemporaryFile(dir=directory) as handle:
                handle.write(raw)
                handle.flush()
                os.fsync(handle.fileno())
                try:
                    os.link(handle.name, path)
                except FileExistsError:
                    if path.read_bytes() != raw:
                        raise EventConflict(f"El archivo de destino {name} ya contiene otros datos")
    return len(files)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    actions = parser.add_subparsers(dest="action", required=True)
    store = actions.add_parser("archive")
    store.add_argument("--folder", type=Path, default=DEFAULT)
    store.add_argument("--db", type=Path, default=DEFAULT_DB)
    store.add_argument("--sync", action="store_true", help="Enviar y verificar acuses de esta sesión en Dokploy")
    extract = actions.add_parser("restore")
    extract.add_argument("jsonl", type=Path)
    extract.add_argument("directory", type=Path)
    args = parser.parse_args()
    if args.action == "restore":
        print(f"{restore(args.jsonl, args.directory)} archivos verificados y reconstruidos")
        return
    try:
        receipt = archive(args.folder, args.db, send=args.sync)
    except (OSError, HTTPException, ValueError) as exc:
        parser.exit(1, f"No se pudo archivar el estudio: {exc}\n")
    receipt_path = args.folder / "archivo-dokploy.json"
    raw = json.dumps(receipt, indent=2, ensure_ascii=False) + "\n"
    temp = receipt_path.with_suffix(".json.tmp")
    temp.write_text(raw, encoding="utf-8")
    temp.replace(receipt_path)
    print(raw, end="")


if __name__ == "__main__":
    main()
