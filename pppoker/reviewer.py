"""A text-only LLM reviewer that double-checks Jev's decision and corrects
clear mistakes while the strategy is being fine-tuned.

Jev sees the table (vision); the reviewer works on the structured context and
answers OK or CORRECT: <action>. Overrides are logged so they can be folded
back into the code over time.
"""

import json
import os
import time
from urllib.error import HTTPError, URLError
from urllib.request import Request, urlopen

ENDPOINT = "https://api.openai.com/v1/chat/completions"
MODEL = "gpt-4o-mini"

SYSTEM = (
    "You are a poker coach reviewing a bot's no-limit hold'em decision made from "
    "the given structured state (not the image). Reply with exactly one of: "
    "'OK' if the bot's chosen action is reasonable, or 'CORRECT: <action>' where "
    "<action> is one of the legal actions, when the choice is clearly wrong. "
    "Enforce these rules: call only when the hand's equity exceeds the pot odds "
    "required; fold weak unpaired hands facing raises (trash like 85o, J6o, 52o); "
    "bet or raise for value with strong made hands; do not fold pairs, big aces "
    "(AK, AQ, AJ) or KQs/QJs/JTs to normal-sized bets; follow the call_verdict "
    "field when present."
)


def review_decision(context, legal, chosen, *, key=None, timeout=15):
    """Return a receipt dict with ``override`` (legal action id) when the
    reviewer corrects the decision, plus ``verdict``/``fallback`` audit fields.
    """
    key = key or os.getenv("OPENAI_API_KEY")
    if not key:
        try:
            from credentials import enable_reviewer
            enable_reviewer()
            key = os.getenv("OPENAI_API_KEY")
        except (PermissionError, OSError):
            pass
    if not key:
        raise ValueError("Falta OPENAI_API_KEY")
    summary = json.dumps({"state": context, "legal_actions": legal,
                          "bot_chosen": chosen}, ensure_ascii=False)
    body = {
        "model": MODEL,
        "messages": [
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": summary},
        ],
        "temperature": 0.2,
    }
    started = time.monotonic()
    request = Request(ENDPOINT, data=json.dumps(body).encode(), headers={
        "Content-Type": "application/json",
        "Authorization": f"Bearer {key}",
    })
    receipt = {"request_attempted": True, "verdict": None, "override": None,
               "fallback": None, "latency_ms": 0}
    try:
        with urlopen(request, timeout=timeout) as response:
            payload = json.load(response)
        text = (payload["choices"][0]["message"]["content"] or "").strip()
        if text.upper().startswith("OK"):
            receipt["verdict"] = "ok"
        else:
            action = text.split(":", 1)[-1].strip().lower()
            if action in legal:
                receipt["verdict"] = "override"
                receipt["override"] = action
            else:
                receipt["verdict"] = "override_illegal"
                receipt["override_raw"] = text
    except HTTPError as exc:
        receipt["fallback"] = f"http_{exc.code}"
    except (URLError, OSError) as exc:
        reason = getattr(exc, "reason", exc)
        receipt["fallback"] = "timeout" if isinstance(reason, TimeoutError) else "network_error"
    except (KeyError, TypeError, ValueError):
        receipt["fallback"] = "invalid_response"
    receipt["latency_ms"] = round((time.monotonic() - started) * 1000, 3)
    return receipt
