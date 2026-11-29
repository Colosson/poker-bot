"""A standalone session review; all variable text is HTML escaped."""

import math
from collections import defaultdict
from html import escape
from pathlib import Path

from .events import compact

STREETS = {"preflop": "Preflop", "flop": "Flop", "turn": "Turn", "river": "River",
           "showdown": "Showdown", "ended": "Fin de mano"}


def _cell(value):
    if value is None:
        return "—"
    if isinstance(value, (dict, list)):
        value = compact(value)
    return escape(str(value))


def _number(value):
    return type(value) in (int, float) and math.isfinite(value)


def _table(headers, rows):
    head = "".join(f"<th scope='col'>{_cell(label)}</th>" for label in headers)
    body = "".join("<tr>" + "".join(f"<td>{_cell(x)}</td>" for x in row) + "</tr>" for row in rows)
    return f"<div class='scroll'><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"


def _summaries(events):
    by_occupancy = defaultdict(lambda: {"decisions": [], "hands": []})
    for event in events:
        p = event["payload"]
        if event["kind"] in ("decision", "hand_end"):
            key = "decisions" if event["kind"] == "decision" else "hands"
            by_occupancy[p.get("occupancy")][key].append(p)
    for occupancy, group in sorted(by_occupancy.items(), key=lambda item: str(item[0])):
        decisions, hands = group["decisions"], group["hands"]
        latencies = sorted(p["latency_ms"] for p in decisions if _number(p.get("latency_ms")))
        p95 = latencies[math.ceil(.95 * len(latencies)) - 1] if latencies else None
        priced = [p["cost_usd"] for p in decisions if _number(p.get("cost_usd")) and p.get("usage_known", True)]
        cost = sum(priced)
        known_cost = f"{cost:.7f}" if priced else None
        bb = [p["net_chips"] / p["big_blind"] for p in hands if _number(p.get("net_chips"))
              and _number(p.get("big_blind")) and p["big_blind"] > 0]
        yield (occupancy, len(hands), len(decisions), f"{100 * sum(bb) / len(bb):+.2f}" if bb else None,
               sum(p.get("input_tokens", 0) or 0 for p in decisions),
               sum(p.get("output_tokens", 0) or 0 for p in decisions), known_cost,
               f"{1000 * cost / len(priced):.5f}" if priced and len(priced) == len(decisions) else None,
               len(decisions) - len(priced), f"{p95:.0f}" if p95 is not None else None,
               sum(bool(p.get("fallback")) for p in decisions), sum(bool(p.get("read_error")) for p in decisions))


def _cards(cards):
    suits = {"s": "♠", "c": "♣", "h": "♥", "d": "♦"}
    return " ".join(c[:-1] + suits.get(c[-1], c[-1]) for c in cards if isinstance(c, str) and c)


def _move(action):
    if isinstance(action, str) and action.startswith("raise_to_"):
        return "Subir a " + action[9:]
    return {"fold": "Retirarse", "call": "Igualar", "check": "Pasar"}.get(action, action)


def _opponent_section(events):
    latest = next((event for event in reversed(events) if event["kind"] == "opponent_reads"), None)
    if latest is None:
        return ""
    labels = {"unknown": "Por determinar", "regular_like": "Posible regular",
              "recreational_like": "Posible recreacional", "selective_aggressive": "Selectivo y agresivo",
              "erratic_aggressive": "Agresivo irregular", "calling_station": "Iguala con frecuencia",
              "loose_passive": "Juega muchas manos de forma pasiva", "tight_passive": "Selectivo y pasivo"}
    rows = []
    for seat, read in sorted(latest["payload"]["by_seat"].items(), key=lambda item: int(item[0])):
        rates = [f"{read[k]:.1%}" if _number(read.get(k)) else None for k in ("vpip", "pfr")]
        rows.append((int(seat) + 1, read["hands"], *rates,
                     labels.get(read["style"], read["style"]), labels.get(read["group"], read["group"])))
    return ("<h2>Lectura de los rivales al cierre</h2>" +
            _table(("Asiento", "Manos observadas", "Entrada voluntaria", "Subida preflop", "Estilo", "Perfil"), rows) +
            "<p class='note'>Las frecuencias corresponden a manos completadas en la última mesa. "
            "A partir de 30 manos, el agente compara las acciones públicas con cinco estilos simulados. "
            "La etiqueta expresa semejanza de juego. La rentabilidad del rival requiere una evaluación distinta.</p>")


def _hand_review(hand, events):
    end = next((e["payload"] for e in events if e["kind"] == "hand_end"), {})
    delta = end.get("net_chips")
    outcome = f"{delta:+d} fichas" if type(delta) is int else "Sin terminar"
    rows, decisions = [], []
    hole_cards = ""
    for event in events:
        p = event["payload"]
        state = p.get("observed") or {}
        if not isinstance(state, dict):
            state = {}
        if state.get("seats") and not hole_cards:
            hole_cards = _cards(state["seats"][state["hero"]]["cards"])
        if event["kind"] not in ("action", "decision", "hand_end"):
            continue
        is_end = event["kind"] == "hand_end"
        actor = p.get("actor", state.get("actor"))
        player = "Mesa" if is_end else ("Agente" if event["kind"] == "decision" else f"Asiento {actor+1}" if type(actor) is int else "Rival")
        rows.append((event["seq"], STREETS.get(state.get("street"), state.get("street")), player,
                     _cards(state.get("board", [])), state.get("final_pot" if is_end else "pot"),
                     "Reparto del bote" if is_end else _move(p.get("executed", p.get("chosen"))),
                     p.get("read_error") or p.get("fallback")))
        if event["kind"] == "decision":
            choices = ", ".join(f"{a['label']} {a['amount'] if a['amount'] else ''}".strip()
                                for a in state.get("legal", []))
            equity = p.get("eligible_equity", p.get("equity"))
            odds = p.get("pot_odds")
            math_note = (f"La parte estimada del bote elegible frente a manos aleatorias fue del {equity:.1%}. "
                         f"Igualar requería un {odds:.1%}." if _number(equity) and _number(odds) else "")
            if _number(p.get("checkdown_ev_chips")):
                math_note += f" Sin apuestas posteriores, el valor incremental estimado fue {p['checkdown_ev_chips']:+.1f} fichas."
            decisions.append(f"<details class='decision'><summary>Decisión {_cell(event['seq'])} · "
                             f"{_cell(_move(p.get('chosen')))} · {_cell(p.get('model'))}</summary>"
                             f"<p>{_cell(math_note)}</p><p>Jugadas posibles · {_cell(choices)}</p>"
                             f"<p>{_cell(p.get('input_tokens'))} tokens de entrada · "
                             f"{_cell(p.get('latency_ms'))} ms</p>"
                             f"<details><summary>Registro técnico</summary><pre>{_cell(compact(p))}</pre>"
                             f"</details></details>")
    table = _table(("Paso", "Calle", "Actor", "Comunitarias", "Bote", "Acción", "Incidencia"), rows)
    rake = end.get("table_rake")
    rake_note = f"<p>La mesa descontó {_cell(rake)} fichas de comisión.</p>" if _number(rake) else ""
    return (f"<details class='hand'><summary><strong>Mano {_cell(hand)}</strong>"
            f"<span>{_cell(hole_cards)} · {outcome} · {len(decisions)} decisiones</span></summary>"
            f"{rake_note}{table}{''.join(decisions)}</details>")


def write_report(session_id, events, output_path):
    if not events:
        raise ValueError("La sesión no tiene eventos")
    hands = defaultdict(list)
    for event in events:
        if event["kind"] != "session":
            hands[event["hand"]].append(event)
    summary = _table(("Jugadores", "Manos", "Decisiones", "bb/100", "Tokens entrada", "Tokens salida",
                      "USD conocidos", "USD/1.000 decisiones", "Sin costo confirmado", "p95 (ms)",
                      "Respaldos", "Errores de lectura"), _summaries(events))
    reviews = "".join(_hand_review(hand, items) for hand, items in sorted(hands.items()))
    path = Path(output_path)
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1"><title>Sesión de práctica · {_cell(session_id)}</title>
<style>
*{{box-sizing:border-box}}body{{margin:0;background:#f8f5ec;color:#1d302a;font:16px/1.5 system-ui,sans-serif}}
main{{width:min(1160px,100%);margin:0 auto;padding:clamp(20px,4vw,60px)}}header{{border-bottom:2px solid #24483b;padding-bottom:18px}}
h1,h2,strong{{font-family:Georgia,serif}}h1{{font-size:clamp(34px,5vw,60px);letter-spacing:-.045em;margin:0}}
h2{{font-size:26px;margin:30px 0 12px}}header p,.note{{color:#52675d;margin:3px 0;font-size:14px}}
.scroll{{max-width:100%;overflow-x:auto}}table{{width:100%;border-collapse:collapse;text-align:left;font-size:13px;font-variant-numeric:tabular-nums}}
th,td{{padding:9px 10px;border-bottom:1px solid #cbd3c5}}th{{font-weight:600;background:#e3eadf;line-height:1.3}}td{{background:#fcfaf4}}
.hand{{border-top:1px solid #a6b4a7}}summary{{cursor:pointer;padding:12px 0}}summary strong{{font-size:19px}}
summary span{{margin-left:18px;color:#435d50;font-size:14px}}.decision{{margin-left:12px;font-size:14px}}
pre{{padding:12px;background:#e7ede3;white-space:pre-wrap;overflow-wrap:anywhere}}.note{{margin-top:9px}}
</style></head><body><main><header><h1>Sesión de práctica</h1><p>{_cell(session_id)} · Hold’em cash · Fichas de práctica</p></header>
<h2>Resultados por ocupación</h2>{summary}<p class="note">bb/100 expresa el resultado en ciegas grandes por cien manos. El p95 indica el tiempo que cubre el 95 % de las decisiones.</p>
{_opponent_section(events)}<h2>Manos de la sesión</h2>{reviews}</main></body></html>""", encoding="utf-8")
    return path
