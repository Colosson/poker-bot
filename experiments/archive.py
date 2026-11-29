"""Archive published duplicate-deal results in the existing poker event journal."""

import argparse
from contextlib import closing
import hashlib
from http.client import HTTPException
import json
import math
import os
from pathlib import Path
import re
import sqlite3
import sys
from tempfile import NamedTemporaryFile

from storage.events import MAX_BATCH, MAX_REQUEST_BYTES, EventConflict, compact, event_key, validate_event
from storage.journal import Journal
from storage.sync import sync


ROOT = Path(__file__).resolve().parents[1]
DEFAULT_INPUT = ROOT / "runs" / "piloto-800-20261128"
DEFAULT_DB = ROOT / "runs" / "poker.sqlite3"


def _digest(data):
    return hashlib.sha256(compact(data).encode()).hexdigest()


def _event(session, group, seq, kind, payload):
    # In study events these two wire columns identify the occupancy/rotation
    # and its revision, deal or turn. The payload names the underlying units.
    event = dict(session_id=session, hand=group, seq=seq, kind=kind, payload=payload)
    validate_event(event)
    return event


def _checkpoint_decisions(path, report, result, seats, study_id, config_hash):
    """Export the allowlisted measurements of successful calls, never replay a match."""
    expected = None
    if result.get("status") == "complete" and type(result.get("jev_calls")) is int:
        expected = result["jev_calls"] - sum(result.get("fallbacks", {}).values())
    if not path.is_file():
        if expected:
            raise ValueError(f"{path.name}: faltan los datos de {expected} decisiones confirmadas.")
        return []
    first = report["holdout_seed_start"]
    last = first + report["requested_seeds_per_occupancy"]
    uri = path.resolve().as_uri() + "?mode=ro"
    with closing(sqlite3.connect(uri, uri=True)) as source:
        source.row_factory = sqlite3.Row
        source.execute("PRAGMA query_only=ON")
        source.execute("BEGIN")
        saved = source.execute("SELECT config FROM settings WHERE id=1").fetchone()
        keys = ("model", "strategy_sha256", "formula_version", "live_jev", "holdout_seed_start",
                "trials", "min_confidence", "state_format", "profile", "table_settings")
        cfg = json.loads(saved["config"]) if saved else None
        if not isinstance(cfg, dict) or any(cfg.get(k) != report.get(k) for k in keys):
            raise ValueError(f"{path.name}: la configuración del checkpoint difiere del informe.")
        rows = source.execute("""
            SELECT deal,hero,seq,attempt,street,chosen,pot,equity,pot_odds,inputs,outputs,latency
            FROM decision WHERE n=? AND deal>=? AND deal<? AND status='ok'
            ORDER BY deal,hero,seq,attempt
        """, (seats, first, last)).fetchall()
    if expected is not None and expected != len(rows):
        raise ValueError(f"{path.name}: se esperaban {expected} decisiones correctas y hay {len(rows)}.")
    events = []
    prior = None
    for row in rows:
        seed, hero, seq = row["deal"], row["hero"], row["seq"]
        if (type(seed) is not int or type(hero) is not int or not 0 <= hero < seats or
                type(seq) is not int or seq < 0 or (seed, hero, seq) == prior or
                not isinstance(row["chosen"], str) or not re.fullmatch(r"fold|check|call|raise_to_[1-9][0-9]*", row["chosen"])):
            raise ValueError(f"{path.name}: identificador de turno o jugada aceptada inválidos.")
        prior = seed, hero, seq
        if any(t is not None and (type(t) is not int or t < 0) for t in (row["inputs"], row["outputs"])):
            raise ValueError(f"{path.name}: conteo de tokens inválido.")
        # The event envelope has two integer identity columns. Injectively map
        # the five occupancies and six seat indices per deal to the first one;
        # the second is the true in-hand sequence. The payload keeps every axis.
        rotation = (seed * 5 + seats - 2) * 6 + hero
        events.append(_event("estudio/" + study_id, rotation, seq, "study_jev_decision", {
            "study_id": study_id, "occupancy": seats, "seed": seed, "hero": hero, "seq": seq,
            "status": "ok", "attempt": row["attempt"], "street": row["street"], "chosen": row["chosen"],
            "pot": row["pot"], "equity": row["equity"], "pot_odds": row["pot_odds"],
            "input_tokens": row["inputs"], "output_tokens": row["outputs"], "latency_ms": row["latency"],
            "model": report.get("model"), "configuration_sha256": config_hash,
        }))
    return events


def study_events(directory, study_id):
    """Preserve JSON reports and the measured successful decisions from sibling checkpoints."""
    session = "estudio/" + study_id
    events = []
    for path in sorted(directory.glob("mesa-*.json")):
        name = re.fullmatch(r"mesa-([2-6])\.json", path.name)
        if not name:
            continue
        seats = int(name.group(1))
        report = json.loads(path.read_text(encoding="utf-8"))
        if (not isinstance(report, dict) or report.get("mode") != "match" or
                not isinstance(report.get("occupancies"), dict) or
                set(report["occupancies"]) != {str(seats)}):
            raise ValueError(f"{path.name}: la ocupación no coincide con el informe de match.")
        result = report["occupancies"][str(seats)]
        if not isinstance(result, dict):
            raise ValueError(f"{path.name}: resultado de ocupación inválido.")
        blocks = result.get("deal_results")
        done = result.get("completed_deal_blocks")
        requested = report.get("requested_seeds_per_occupancy")
        if (type(requested) is not int or type(done) is not int or not 0 <= done <= requested
                or result.get("completed_hands_per_policy") != seats * done or not isinstance(blocks, list)):
            raise ValueError(f"{path.name}: conteos de rotaciones o bloques incoherentes.")
        if ((blocks or report.get("live_jev") and result.get("status") == "complete")
                and len(blocks) != done):
            raise ValueError(f"{path.name}: cantidad inesperada de resultados individuales por reparto.")
        settings = {k: v for k, v in report.items() if k != "occupancies"}
        summary = {"study_id": study_id, "occupancy": seats, "source_file": path.name,
                   "source_json_sha256": _digest(report), "match": settings,
                   "published_deal_count": len(blocks),
                   "results": {k: v for k, v in result.items() if k != "deal_results"}}
        # A resumed partial run may publish a new cumulative summary. Keep
        # separate revisions instead of overwriting it or counting it as a hand.
        revision = int(_digest(summary)[:15], 16)
        events.append(_event(session, seats, revision, "study_occupancy", summary))
        config_hash = _digest({k: report.get(k) for k in (
            "model", "strategy_sha256", "formula_version", "live_jev", "trials",
            "min_confidence", "state_format", "profile", "table_settings")})
        seen = set()
        first = report.get("holdout_seed_start")
        for block in blocks:
            seed = block.get("seed") if isinstance(block, dict) else None
            if (type(seed) is not int or seed < 0 or seed in seen or type(first) is not int
                    or not first <= seed < first + requested
                    or not {"rules_bb100", "jev_bb100", "delta_bb100"}.issubset(block)):
                raise ValueError(f"{path.name}: reparto duplicado, incompleto o fuera del intervalo.")
            if any(type(block[k]) not in (float, int) or not math.isfinite(block[k])
                   for k in ("rules_bb100", "jev_bb100", "delta_bb100")):
                raise ValueError(f"{path.name}: resultado numérico incompleto para el reparto {seed}.")
            seen.add(seed)
            events.append(_event(session, seats, seed, "study_deal", {
                "study_id": study_id, "occupancy": seats, "seed": seed, "rotations_per_policy": seats,
                "strategy_sha256": report.get("strategy_sha256"), "model": report.get("model"),
                "profile": report.get("profile"), "configuration_sha256": config_hash, "result": block,
            }))
        events.extend(_checkpoint_decisions(path.with_suffix(".sqlite3"), report, result,
                                            seats, study_id, config_hash))
    if not events:
        raise ValueError("No se encontraron resultados mesa-2.json a mesa-6.json.")
    return events


def _backup(events, path):
    path.parent.mkdir(parents=True, exist_ok=True)
    with NamedTemporaryFile(mode="w", encoding="utf-8", dir=path.parent, delete=False) as out:
        tmp = Path(out.name)
        try:
            for event in events:
                out.write(compact(event) + "\n")
            out.flush()
            os.fsync(out.fileno())
        except BaseException:
            tmp.unlink(missing_ok=True)
            raise
    try:
        os.replace(tmp, path)
    finally:
        tmp.unlink(missing_ok=True)


class _StudyQueue:
    """Same sender/ack protocol as Journal, scoped to this one study's rows."""

    def __init__(self, journal, session):
        self.journal = journal
        self.session = session
        self.acknowledged = 0

    def pending(self):
        with closing(sqlite3.connect(self.journal.path)) as db:
            rows = db.execute(
                "SELECT id, hand, seq, kind, payload FROM events "
                "WHERE session_id=? AND sent=0 ORDER BY id LIMIT ?", (self.session, MAX_BATCH)
            ).fetchall()
        batch = []
        size = len('{"events":[]}')
        for row_id, hand, seq, kind, payload in rows:
            event = dict(session_id=self.session, hand=hand, seq=seq, kind=kind, payload=json.loads(payload))
            size += len(compact(event).encode()) + 1
            if size > MAX_REQUEST_BYTES:
                break
            batch.append((row_id, event))
        return batch

    def acknowledge(self, ids):
        self.journal.acknowledge(ids)
        self.acknowledged += len(ids)

    def confirmed(self, events):
        with closing(sqlite3.connect(self.journal.path)) as db:
            rows = db.execute(
                "SELECT hand,seq,kind FROM events WHERE session_id=? AND sent=1", (self.session,)
            )
            acked = {(self.session, *row) for row in rows}
        return sum(event_key(event) in acked for event in events)


def _connection():
    private = ROOT / "deploy" / ".local"
    url = os.environ.get("POKER_INGEST_URL")
    token = os.environ.get("POKER_INGEST_TOKEN")
    if not url and not token:
        url = (private / "ingest-url").read_text().strip()
        token = (private / "ingest-token").read_text().strip()
    if not url or not token:
        raise ValueError("Configura juntos POKER_INGEST_URL y POKER_INGEST_TOKEN.")
    return url, token


def archive(directory, db_path, *, study_id=None, backup=None, offline=False):
    directory = Path(directory).resolve()
    study_id = directory.name if study_id is None else study_id
    if not isinstance(study_id, str) or not study_id.strip():
        raise ValueError("Falta el identificador del estudio.")
    events = study_events(directory, study_id)
    backup = Path(backup).resolve() if backup else directory / "archivo-eventos.jsonl"
    db_path = Path(db_path).resolve()
    sources = {p.resolve() for pattern in ("mesa-*.json", "mesa-*.sqlite3*") for p in directory.glob(pattern)}
    if backup == db_path or backup in sources or db_path in sources:
        raise ValueError("El respaldo necesita un archivo distinto del Journal y de los resultados fuente.")
    journal = Journal(db_path)
    prior = {event_key(e): e for e in journal.events(events[0]["session_id"])}
    for event in events:
        key = event_key(event)
        if key in prior and compact(prior[key]) != compact(event):
            raise EventConflict("Este estudio ya registra un reparto distinto con la misma clave.")
    # Publish the cumulative summary once all of its referenced deals are durable.
    for event in sorted(events, key=lambda e: e["kind"] == "study_occupancy"):
        journal.append(*event_key(event), event["payload"])
    _backup(events, backup)
    receipts = _StudyQueue(journal, events[0]["session_id"])
    status = "offline" if offline else "confirmed"
    error = None
    if not offline:
        try:
            if receipts.pending():
                url, token = _connection()
                sync(receipts, url, token)
        except (OSError, HTTPException, ValueError) as exc:
            status = "pending"
            error = str(exc)
    approved = receipts.confirmed(events)
    outcome = {
        "study_id": study_id, "session_id": receipts.session, "status": status,
        "database": str(journal.path.resolve()), "backup": str(backup), "events_in_snapshot": len(events),
        "occupancies": [e["hand"] for e in events if e["kind"] == "study_occupancy"],
        "published_deal_blocks": sum(e["kind"] == "study_deal" for e in events),
        "successful_jev_decisions": sum(e["kind"] == "study_jev_decision" for e in events),
        "confirmed_in_snapshot": approved, "pending_in_snapshot": len(events) - approved,
        "acknowledged_this_sync": receipts.acknowledged,
    }
    if error:
        outcome["delivery_error"] = error
    return outcome


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--input", type=Path, default=DEFAULT_INPUT, help="Carpeta con mesa-N.json")
    parser.add_argument("--db", type=Path, default=DEFAULT_DB)
    parser.add_argument("--study-id", help="Identificador estable, por defecto el nombre de la carpeta")
    parser.add_argument("--backup", type=Path, help="Respaldo JSONL de los eventos publicados")
    parser.add_argument("--offline", action="store_true", help="Guardar en SQLite y JSONL sin hacer solicitudes")
    args = parser.parse_args()
    try:
        outcome = archive(args.input, args.db, study_id=args.study_id, backup=args.backup, offline=args.offline)
    except (OSError, sqlite3.Error, ValueError) as exc:
        parser.exit(1, f"No se pudo archivar: {exc}\n")
    print(json.dumps(outcome, indent=2, ensure_ascii=False))
    return 2 if outcome["status"] == "pending" else 0


if __name__ == "__main__":
    sys.exit(main())
