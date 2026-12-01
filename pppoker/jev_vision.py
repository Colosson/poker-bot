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


_BOARD_RANKS = list("23456789TJQKA")
_RANK_LABELS = {
    "2": "a two", "3": "a three", "4": "a four", "5": "a five",
    "6": "a six", "7": "a seven", "8": "an eight", "9": "a nine",
    "T": "a ten (the card rank 10)", "J": "a jack", "Q": "a queen",
    "K": "a king", "A": "an ace",
}


def read_board(image, *, key=None, timeout=20):
    """Ask Jev to read the board ranks (one Choice per position, left to right).

    Returns a receipt with ``board`` (list of rank letters, e.g. ``['K','A','7']``)
    plus cost and ``fallback`` on failure. Suit colours are read by the pixel
    check, not here.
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
    receipt = {"request_attempted": True, "board": None, "fallback": None, "latency_ms": 0}
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.load(response)
        ranks = []
        for index in range(5):
            answer = payload["answers"].get(f"rank_{index}", {})
            chosen = answer.get("choice")
            suit = payload["answers"].get(f"suit_{index}", {}).get("choice")
            if chosen and chosen != "none" and suit and suit in _SUITS:
                ranks.append(f"{chosen}{suit}")
            else:
                break
        receipt["board"] = ranks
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


def decide_with_vision(image, legal, *, key=None, timeout=25, context=None):
    """Ask Jev to choose among ``legal`` actions by looking at ``image``.

    ``legal`` is a dict ``{action_id: description}``. ``context`` is an optional
    dict of OCR-extracted facts (pot, to_call, blinds, hero_cards) that is sent
    as text alongside the image. Returns a receipt dict with ``chosen`` (when
    legal) and audit fields; ``fallback`` is set on any failure instead of
    raising.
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
    state = {"table": ref}
    if context:
        state["context"] = context
    body = {
        "model": MODEL,
        "state": state,
        "assets": {ref: {"type": "image", "format": fmt, "data_base64": data}},
        "questions": {
            "action": {
                "type": "choice",
                "instructions": (
                    "Choose the best action for the hero in this no-limit hold'em "
                    "table to maximize chip EV. The screenshot shows the hero's hole "
                    "cards, the community cards, the pot, the blinds, the stacks and "
                    "the available action buttons. "
                    "Value betting: bet or raise for value with strong made hands and "
                    "strong draws, sizing the bet at about 2/3 pot as a default. Reserve "
                    "full-pot or larger bets for very strong hands (sets, straights, "
                    "flushes) and wet, coordinated boards, to charge draws. Use smaller "
                    "bets (1/3 to 1/2 pot) on dry or paired boards and heads-up. "
                    "Consider board texture: on a monotone board (all one suit) opponents "
                    "may hold a flush or flush draw, so be cautious without a strong hand "
                    "and size up to charge draws when you have value. Recognize your own "
                    "flush and straight draws. "
                    "Do NOT fold strong starting hands: any pocket pair (22+), strong aces "
                    "(AK, AQ, AJ) or big suited cards (KQs, QJs, JTs); call or raise with "
                    "them even facing a normal-sized bet. Fold genuinely weak hands: low "
                    "unpaired and unsuited unconnected cards. "
                    "Consider stack depth (SPR): with short effective stacks prefer larger "
                    "bets or all-in with strong hands; with deep stacks size up to build a "
                    "big pot. Avoid over-committing one-pair hands in large pots. "
                    "Do not donk bet: when out of position against the preflop aggressor, "
                    "prefer checking to let them bet rather than leading out. On the river, "
                    "fold to bets when you have no pair and no showdown value (air); only "
                    "call river bets with a made hand or a reasonable bluff-catcher. "
                    "In multiway pots (three or more opponents) tighten up significantly: "
                    "continue only with strong made hands and strong draws, and fold weak "
                    "hands such as ace-high with no pair to any bet. The `context` field "
                    "carries OCR-read pot, blinds, call amount and `call_pot_odds` (the "
                    "fraction of the final pot you must put in to call, i.e. the minimum "
                    "equity a call needs); use it to corroborate the screenshot. The "
                    "`local` field is the repo's own strategy engine preflop guidance "
                    "(hand class and equity versus one and three opponents); trust it "
                    "as the authoritative read on hand strength. Choose the "
                    "legal action with the strongest case."
                ),
                "criteria": dict(legal),
            },
            "flush_draw": {
                "type": "noul",
                "instructions": (
                    "Is the hero on a flush draw or holding a made flush? That is, "
                    "do the hero's two hole cards plus the board cards contain four "
                    "or more cards of the same suit?"
                ),
            },
            "straight_draw": {
                "type": "noul",
                "instructions": (
                    "Does the hero have a straight draw? That is, do the hero's two "
                    "hole cards plus the board cards contain four cards to a straight "
                    "(open-ended or gutshot)?"
                ),
            },
            "board_monotone": {
                "type": "noul",
                "instructions": (
                    "Is the board monotone? That is, are all visible community cards "
                    "the same suit, so opponents could hold a flush?"
                ),
            },
            "position": {
                "type": "choice",
                "instructions": (
                    "What is the hero's position relative to the dealer button?"
                ),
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
    receipt = {"model": MODEL, "request_attempted": True, "fallback": None,
               "chosen": None, "confidence": None, "input_tokens": 0,
               "output_tokens": 0, "cost_usd": 0.0}
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.load(response)
        usage = payload["usage"]
        receipt["input_tokens"] = usage["input_tokens"]
        receipt["output_tokens"] = usage["output_tokens"]
        receipt["cost_usd"] = usage["input_tokens"] * USD_PER_MILLION_INPUT / 1e6
        answer = payload["answers"]["action"]
        chosen = answer["choice"]
        for name in ("flush_draw", "straight_draw", "board_monotone"):
            score = payload["answers"].get(name, {}).get("noul")
            receipt[name] = bool(score is not None and score > 0.5)
            receipt[f"{name}_score"] = score
        receipt["position"] = payload["answers"].get("position", {}).get("choice")
        if chosen not in legal:
            receipt["fallback"] = "illegal_choice"
        else:
            receipt["chosen"] = chosen
            receipt["confidence"] = answer.get("confidence")
    except HTTPError as exc:
        receipt["fallback"] = f"http_{exc.code}"
        if exc.code == 400:
            receipt["fallback"] += " (límites de imagen, cabecera o referencia)"
    except (URLError, OSError, HTTPException) as exc:
        reason = getattr(exc, "reason", exc)
        receipt["fallback"] = "timeout" if isinstance(reason, TimeoutError) else "network_error"
    except (KeyError, TypeError, ValueError):
        receipt["fallback"] = "invalid_response"
    receipt["latency_ms"] = round((time.monotonic() - started) * 1000, 3)
    return receipt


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
        questions[f"card_{index}_rank"] = {
            "type": "choice",
            "instructions": (
                f"The image shows a poker table. What is the rank of the "
                f"hero's hole card number {index + 1} (the bottom player's "
                f"cards)?"
            ),
            "criteria": {rank: _RANK_LABELS[rank] for rank in _BOARD_RANKS},
        }
        questions[f"card_{index}_suit"] = {
            "type": "choice",
            "instructions": (
                f"What is the suit of the hero's hole card number {index + 1}?"
            ),
            "criteria": {"s": "spades", "h": "hearts", "d": "diamonds", "c": "clubs"},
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
