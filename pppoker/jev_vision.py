"""End-to-end Jev vision decision for PPPoker.

Sends the table screenshot to TypeSafe's Jev 1.14 (which accepts images) and
asks it to choose the hero's action among the legal options detected by OCR.
Requires TYPESAFE_API_KEY (or the project credential store) and the
``TypeSafe-Danger-Zone-Images: true`` header.

Image support is experimental in Jev; the request format is documented at
https://docs.typesafe.ai/images
"""

import base64
import io
import json
import os
import time
import uuid
from http.client import HTTPException
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

from PIL import Image

MODEL = "jev-1.14.0"
ENDPOINT = "https://api.typesafe.ai/v1/systemone"
USD_PER_MILLION_INPUT = 0.042

MAX_SIDE = 1568
MIN_SIDE = 280


def encode_image(image, max_side=MAX_SIDE):
    """Prepare a screenshot as (format, base64) within Jev's image limits."""
    im = image.convert("RGB")
    if max(im.size) > max_side:
        im.thumbnail((max_side, max_side), Image.Resampling.LANCZOS)
    buf = io.BytesIO()
    im.save(buf, "JPEG", quality=88)
    return "jpg", base64.b64encode(buf.getvalue()).decode("ascii")


POSITIONS = ("BTN", "SB", "BB", "UTG", "HJ", "CO")


def read_position(image, *, key=None, timeout=15):
    """Ask Jev only for the hero's position relative to the dealer button.

    Returns a receipt with ``position`` (one of the POSITIONS labels, when
    read), ``confidence``, cost and ``fallback`` on failure.
    """
    key = key or os.getenv("TYPESAFE_API_KEY")
    if not key:
        try:
            from credentials import enable_jev
            enable_jev()
            key = os.getenv("TYPESAFE_API_KEY")
        except (PermissionError, OSError):
            pass
    if not key:
        raise ValueError("Falta TYPESAFE_API_KEY")
    fmt, data = encode_image(image)
    ref = str(uuid.uuid4())
    body = {
        "model": MODEL,
        "state": {"table": ref},
        "assets": {ref: {"type": "image", "format": fmt, "data_base64": data}},
        "questions": {
            "position": {
                "type": "choice",
                "instructions": "What is the hero's position relative to the dealer button?",
                "criteria": {
                    "BTN": "The hero is the dealer (on the button).",
                    "SB": "The hero is the small blind.",
                    "BB": "The hero is the big blind.",
                    "UTG": "The hero is under the gun (first to act preflop).",
                    "HJ": "The hero is in the hijack.",
                    "CO": "The hero is in the cutoff.",
                },
            },
        },
    }
    started = time.monotonic()
    request = Request(ENDPOINT, data=json.dumps(body).encode(), headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
        "TypeSafe-Danger-Zone-Images": "true",
    })
    receipt = {"request_attempted": True, "position": None, "confidence": None,
               "fallback": None, "latency_ms": 0}
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.load(response)
        answer = payload["answers"]["position"]
        receipt["position"] = answer.get("choice")
        receipt["confidence"] = answer.get("confidence")
        usage = payload["usage"]
        receipt["input_tokens"] = usage["input_tokens"]
        receipt["output_tokens"] = usage["output_tokens"]
        receipt["cost_usd"] = usage["input_tokens"] * USD_PER_MILLION_INPUT / 1e6
    except HTTPError as exc:
        receipt["fallback"] = f"http_{exc.code}"
    except (URLError, OSError, HTTPException) as exc:
        reason = getattr(exc, "reason", exc)
        receipt["fallback"] = "timeout" if isinstance(reason, TimeoutError) else "network_error"
    except (KeyError, TypeError, ValueError):
        receipt["fallback"] = "invalid_response"
    receipt["latency_ms"] = round((time.monotonic() - started) * 1000, 3)
    return receipt


def read_position_majority(image, *, samples=3, key=None, timeout=15):
    """Read the position ``samples`` times and keep the majority vote.

    Jev's single position read oscillates (SB/BB/HJ flips); three independent
    votes filter the noise. Returns a receipt like ``read_position`` plus
    ``votes`` (label -> count) and ``unanimous`` (all samples agreed).
    """
    from collections import Counter
    votes = Counter()
    total_cost = 0.0
    latencies = []
    fallback = None
    for _ in range(samples):
        receipt = read_position(image, key=key, timeout=timeout)
        position = receipt.get("position")
        if position:
            votes[position] += 1
        else:
            fallback = receipt.get("fallback")
        total_cost += receipt.get("cost_usd", 0.0) or 0.0
        latencies.append(receipt.get("latency_ms", 0) or 0)
    position = votes.most_common(1)[0][0] if votes else None
    return {
        "request_attempted": True,
        "position": position,
        "votes": dict(votes),
        "unanimous": len(votes) == 1,
        "cost_usd": total_cost,
        "latency_ms": sum(latencies),
        "fallback": fallback if position is None else None,
    }


_BOARD_RANKS = list("23456789TJQKA")
_RANK_LABELS = {
    "2": "a two", "3": "a three", "4": "a four", "5": "a five",
    "6": "a six", "7": "a seven", "8": "an eight", "9": "a nine",
    "T": "a ten (the card rank 10)", "J": "a jack", "Q": "a queen",
    "K": "a king", "A": "an ace",
}


def _read_board_once(image, key, timeout):
    """One Jev board read: codes + per-position confidence."""
    fmt, data = encode_image(image)
    ref = str(uuid.uuid4())
    questions = {}
    for index in range(5):
        criteria = {rank: _RANK_LABELS[rank] for rank in _BOARD_RANKS}
        criteria["none"] = "there is no card at that position"
        questions[f"rank_{index}"] = {
            "type": "choice",
            "instructions": (
                f"The image shows the community cards of a poker board in a "
                f"horizontal strip, left to right. What is the rank of card "
                f"number {index + 1}? Choose none if there is no card at that "
                f"position."
            ),
            "criteria": criteria,
        }
        suits = {"s": "spades", "h": "hearts", "d": "diamonds", "c": "clubs"}
        suits["none"] = "there is no card at that position"
        questions[f"suit_{index}"] = {
            "type": "choice",
            "instructions": (
                f"What is the suit of card number {index + 1} in the strip? "
                f"Choose none if there is no card at that position."
            ),
            "criteria": suits,
        }
    body = {
        "model": MODEL,
        "state": {"table": ref},
        "assets": {ref: {"type": "image", "format": fmt, "data_base64": data}},
        "questions": questions,
    }
    started = time.monotonic()
    request = Request(ENDPOINT, data=json.dumps(body).encode(), headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
        "TypeSafe-Danger-Zone-Images": "true",
    })
    receipt = {"codes": [], "confidence": [], "cost_usd": 0.0, "latency_ms": 0,
               "fallback": None}
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.load(response)
        for index in range(5):
            answer = payload["answers"].get(f"rank_{index}", {})
            chosen = answer.get("choice")
            suit = payload["answers"].get(f"suit_{index}", {}).get("choice")
            if chosen and chosen != "none" and suit and suit in _SUITS:
                receipt["codes"].append(f"{chosen}{suit}")
                receipt["confidence"].append(
                    min(float(answer.get("confidence") or 0),
                        float(payload["answers"][f"suit_{index}"].get("confidence") or 0)))
            else:
                break
        usage = payload["usage"]
        receipt["cost_usd"] = usage["input_tokens"] * USD_PER_MILLION_INPUT / 1e6
    except HTTPError as exc:
        receipt["fallback"] = f"http_{exc.code}"
    except (URLError, OSError, HTTPException) as exc:
        reason = getattr(exc, "reason", exc)
        receipt["fallback"] = "timeout" if isinstance(reason, TimeoutError) else "network_error"
    except (KeyError, TypeError, ValueError):
        receipt["fallback"] = "invalid_response"
    receipt["latency_ms"] = round((time.monotonic() - started) * 1000, 3)
    return receipt


def read_board(image, *, key=None, timeout=20, votes=2):
    """Ask Jev to read the board (one Choice per position, left to right).

    Each position is voted ``votes`` times and the answers are merged: the
    code with the most votes wins; on a tie the higher-confidence vote wins.
    This filters the stylised-glyph confusions (Q/K, 8/T) that a single read
    occasionally makes. Returns a receipt with ``board`` (list of codes),
    ``agreement`` (fraction of positions where every vote agreed) plus cost
    and ``fallback`` on failure.
    """
    key = key or os.getenv("TYPESAFE_API_KEY")
    if not key:
        try:
            from credentials import enable_jev
            enable_jev()
            key = os.getenv("TYPESAFE_API_KEY")
        except (PermissionError, OSError):
            pass
    if not key:
        raise ValueError("Falta TYPESAFE_API_KEY")
    reads = [_read_board_once(image, key, timeout) for _ in range(max(1, votes))]
    merged = []
    agreed = 0
    positions = max(len(r["codes"]) for r in reads)
    for index in range(positions):
        ballots = {}
        for receipt in reads:
            if index < len(receipt["codes"]):
                code = receipt["codes"][index]
                confidence = receipt["confidence"][index]
                ballots.setdefault(code, {"count": 0, "confidence": 0.0})
                ballots[code]["count"] += 1
                ballots[code]["confidence"] = max(ballots[code]["confidence"], confidence)
        if not ballots:
            break
        best = max(ballots, key=lambda c: (ballots[c]["count"], ballots[c]["confidence"]))
        merged.append(best)
        if ballots[best]["count"] == len(reads):
            agreed += 1
    fallback = next((r["fallback"] for r in reads if r["fallback"]), None)
    return {
        "request_attempted": True,
        "board": merged or None,
        "agreement": round(agreed / max(1, positions), 2),
        "fallback": fallback if merged else fallback,
        "latency_ms": round(sum(r["latency_ms"] for r in reads), 3),
        "cost_usd": sum(r["cost_usd"] for r in reads),
        "votes": votes,
    }


_SUITS = ("s", "h", "d", "c")


def read_hero_cards_jev(image, *, key=None, timeout=20):
    """Ask Jev to read the hero's two hole cards (rank and suit per card).

    Returns a receipt with ``cards`` (list of two card codes, e.g.
    ``['Ts','Th']``) plus cost and ``fallback`` on failure.
    """
    key = key or os.getenv("TYPESAFE_API_KEY")
    if not key:
        try:
            from credentials import enable_jev
            enable_jev()
            key = os.getenv("TYPESAFE_API_KEY")
        except (PermissionError, OSError):
            pass
    if not key:
        raise ValueError("Falta TYPESAFE_API_KEY")
    fmt, data = encode_image(image)
    ref = str(uuid.uuid4())
    questions = {}
    for index in range(2):
        rank_criteria = {rank: _RANK_LABELS[rank] for rank in _BOARD_RANKS}
        rank_criteria["none"] = "there is no visible card at that spot"
        questions[f"card_{index}_rank"] = {
            "type": "choice",
            "instructions": (
                f"The image shows a poker table. What is the rank of the "
                f"hero's hole card number {index + 1} (the bottom player's "
                f"cards)? Choose none if the hero has no visible cards."
            ),
            "criteria": rank_criteria,
        }
        suit_criteria = {"s": "spades", "h": "hearts", "d": "diamonds", "c": "clubs"}
        suit_criteria["none"] = "there is no visible card at that spot"
        questions[f"card_{index}_suit"] = {
            "type": "choice",
            "instructions": (
                f"What is the suit of the hero's hole card number {index + 1}?"
            ),
            "criteria": suit_criteria,
        }
    body = {
        "model": MODEL,
        "state": {"table": ref},
        "assets": {ref: {"type": "image", "format": fmt, "data_base64": data}},
        "questions": questions,
    }
    started = time.monotonic()
    request = Request(ENDPOINT, data=json.dumps(body).encode(), headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
        "TypeSafe-Danger-Zone-Images": "true",
    })
    receipt = {"request_attempted": True, "cards": None, "fallback": None, "latency_ms": 0}
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.load(response)
        cards = []
        for index in range(2):
            rank = payload["answers"].get(f"card_{index}_rank", {}).get("choice")
            suit = payload["answers"].get(f"card_{index}_suit", {}).get("choice")
            if rank and suit and suit in _SUITS:
                cards.append(f"{rank}{suit}")
        receipt["cards"] = cards if len(cards) == 2 else None
        if receipt["cards"] is None:
            receipt["fallback"] = "incomplete_cards"
        usage = payload["usage"]
        receipt["input_tokens"] = usage["input_tokens"]
        receipt["output_tokens"] = usage["output_tokens"]
        receipt["cost_usd"] = usage["input_tokens"] * USD_PER_MILLION_INPUT / 1e6
    except HTTPError as exc:
        receipt["fallback"] = f"http_{exc.code}"
    except (URLError, OSError, HTTPException) as exc:
        reason = getattr(exc, "reason", exc)
        receipt["fallback"] = "timeout" if isinstance(reason, TimeoutError) else "network_error"
    except (KeyError, TypeError, ValueError):
        receipt["fallback"] = "invalid_response"
    receipt["latency_ms"] = round((time.monotonic() - started) * 1000, 3)
    return receipt
