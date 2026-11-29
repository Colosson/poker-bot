"""Shared event contract for the journal and the ingestion service."""

import json

KEY_FIELDS = ("session_id", "hand", "seq", "kind")
MAX_BATCH = 100
MAX_EVENT_BYTES = 128 * 1024
MAX_REQUEST_BYTES = 1024 * 1024


class EventConflict(ValueError):
    """Two different event bodies share an idempotency key."""


def compact(value):
    return json.dumps(value, sort_keys=True, allow_nan=False, separators=(",", ":"))


def event_key(event):
    return tuple(event[field] for field in KEY_FIELDS)


def validate_event(event):
    if not isinstance(event, dict) or set(event) != {*KEY_FIELDS, "payload"}:
        raise ValueError("El formato del evento es inválido")
    for field in ("session_id", "kind"):
        value = event[field]
        if not isinstance(value, str) or not value.strip() or len(value) > 128 or "\0" in value:
            raise ValueError(f"Identificador inválido: {field}")
    for field in ("hand", "seq"):
        value = event[field]
        if type(value) is not int or not 0 <= value <= 2**63 - 1:
            raise ValueError(f"Entero inválido: {field}")
    if not isinstance(event["payload"], dict):
        raise ValueError("payload debe ser un objeto JSON")
    if len(compact(event).encode()) > MAX_EVENT_BYTES:
        raise ValueError("El evento supera el tamaño permitido")


def validate_batch(events):
    if not isinstance(events, list) or not 1 <= len(events) <= MAX_BATCH:
        raise ValueError("Cantidad de eventos inválida")
    for event in events:
        validate_event(event)
