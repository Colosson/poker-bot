"""El entrenador (coach): una LLM de texto que analiza el digest y propone
cambios a las perillas del motor. Nunca juega: propone, el validador mide.

Uso:
  python3 -m pppoker.coach            revisión completa (usa la clave OpenAI)
  python3 -m pppoker.coach --offline  análisis determinista sin LLM (pruebas)
  python3 -m pppoker.coach --force    ignora el mínimo de manos para proponer

La salida: un informe en español + propuestas validadas contra el registro de
perillas, guardadas en runs/coach-proposals.json a la espera del validador.
"""

import argparse
import json
import os
import sys
from pathlib import Path

from . import profiles
from .digest import build as build_digest

ROOT = Path(__file__).resolve().parents[1]
DB = ROOT / "runs" / "pppoker.sqlite3"
PROPOSALS = ROOT / "runs" / "coach-proposals.json"
KEY_FILE = Path.home() / ".config" / "poker-practica" / "openai.key"
MODEL = os.environ.get("COACH_MODEL", "gpt-4o-mini")
MIN_HANDS = int(os.environ.get("COACH_MIN_HANDS", "60"))

SYSTEM = """Eres el entrenador de póker de un bot que juega en un club de PPPoker (bomb pots,
mesas cortas de 3-5 jugadores, ciegas 0.04/0.08, stacks de 20-50 BB, rake del club).

Reglas inquebrantables:
1. NO juegas manos ni ves imágenes: solo analizas estadísticas agregadas.
2. Solo puedes proponer cambios a las perillas listadas (sección.perilla), con
   valores DENTRO del rango indicado. No propongas código ni mecánicas nuevas.
3. Sé conservador: una propuesta sin evidencia suficiente es un error. Con menos
   de ~50 manos por rival o por situación, explica la observación pero no
   propongas cambios numéricos.
4. El motor ya está calibrado a 10/20 BB y con un atlas de tamaños validado.
   No toques lo que funciona: propón solo donde los datos muestren una fuga.
5. Responde SIEMPRE en español y en JSON válido con exactamente esta forma:
{"informe": "resumen en español para el usuario",
 "propuestas": [{"seccion": "...", "perilla": "...", "valor_actual": 0,
                 "valor_propuesto": 0, "razon": "...", "confianza": "baja|media|alta"}]}
Si no hay propuestas justificadas, devuelve "propuestas": [].

Perillas disponibles (sección.perilla: rango):
- deep_patches.sb_complete_min_depth_bb: 10-80 (completar la SB profunda por debajo de esta profundidad se frena)
- deep_patches.set_mining_min_depth_bb: 20-100 (mínimo de profundidad para pagar con pares buscando set)
- deep_patches.set_mining_cost_divisor: 5-40 (regla 20-a-1: coste <= stack/divisor)
- deep_patches.suited_connector_min_depth_bb: 20-100 (mínimo de profundidad para pagar con conectores suited)
- deep_patches.suited_connector_max_cost_bb: 1-10 (coste máximo en BB para pagar con conectores)
- deep_patches.reads_max_depth_bb: 10-200 (hasta qué profundidad se aplican los ajustes por rival)
- postflop_pressure_priors.width_raise: 0.05-0.4 (anchura del rango al responder a una subida)
- postflop_pressure_priors.width_bet: 0.1-0.6 (anchura del rango al apostar)
- postflop_pressure_priors.bluff_raise: 0.01-0.15 (fracción de farol al responder)
- postflop_pressure_priors.bluff_bet: 0.02-0.2 (fracción de farol al apostar)
- sampling.temperature: 0.0-0.5 (mezcla de acciones: 0 determinista, mayor = más variada)
- sampling.trials: 16-1000 (simulaciones de equity por decisión)
"""


def _openai_key():
    if os.environ.get("OPENAI_API_KEY"):
        return os.environ["OPENAI_API_KEY"]
    if KEY_FILE.is_file():
        return KEY_FILE.read_text().strip()
    return None


def _call_llm(messages):
    """One text completion via OpenAI (JSON output). Returns the parsed dict."""
    import urllib.request
    key = _openai_key()
    if not key:
        raise RuntimeError("Sin clave de OpenAI (usa --offline o configura la clave).")
    body = json.dumps({
        "model": MODEL,
        "messages": messages,
        "response_format": {"type": "json_object"},
        "temperature": 0.2,
    }).encode()
    request = urllib.request.Request(
        "https://api.openai.com/v1/chat/completions", data=body,
        headers={"Content-Type": "application/json",
                 "Authorization": f"Bearer {key}"})
    with urllib.request.urlopen(request, timeout=120) as response:
        payload = json.load(response)
    content = payload["choices"][0]["message"]["content"]
    return json.loads(content)


def _context():
    digest = build_digest(DB) if DB.exists() else {}
    from cash_strategy.knobs import KNOB_RANGES, knobs
    current = knobs()
    perillas = [
        {"seccion": section, "perilla": name, "rango": list(rango),
         "valor_actual": current[section].get(name)}
        for (section, name), rango in sorted(KNOB_RANGES.items())
    ]
    return {
        "digest": digest,
        "rivales": profiles.summaries(),
        "perillas": perillas,
        "manos_minimas": MIN_HANDS,
    }


def offline_report(context):
    """Deterministic analysis without an LLM (diagnostics, no proposals)."""
    digest = context["digest"]
    lines = []
    hands = digest.get("hands_with_result", 0)
    lines.append(f"Manos con resultado: {hands} · BB/100: {digest.get('bb_per_100')}.")
    health = digest.get("reading_health", {})
    lost = health.get("reason_no_click_point", 0) + health.get("reason_table_changed", 0)
    if lost:
        lines.append(f"Salud de lectura: {lost} turnos sin clic (no_click_point/table_changed).")
    profiles_ = context["rivales"]
    if profiles_:
        for rival in profiles_:
            lines.append(
                f"{rival['name']}: {rival['hands']} manos, VPIP {rival['vpip']}, PFR {rival['pfr']}.")
    else:
        lines.append("Sin perfiles de rivales con suficientes observaciones todavía.")
    return {"informe": "\n".join(lines), "propuestas": []}


def run(offline=False, force=False):
    context = _context()
    if offline:
        result = offline_report(context)
    else:
        user = json.dumps(context, ensure_ascii=False, indent=2)
        result = _call_llm([
            {"role": "system", "content": SYSTEM},
            {"role": "user", "content": (
                "Analiza estos datos del club y propone ajustes SOLO si la evidencia lo "
                "justifica.\n\n" + user)},
        ])
    informe = result.get("informe", "")
    from cash_strategy.knobs import validate_proposal
    validas, rechazadas = [], []
    for proposal in result.get("propuestas") or []:
        ok, error = validate_proposal(proposal)
        if ok:
            validas.append(proposal)
        else:
            rechazadas.append({**proposal, "motivo_rechazo": error})
    PROPOSALS.write_text(json.dumps(
        {"generado": True, "offline": offline, "propuestas": validas,
         "rechazadas": rechazadas}, ensure_ascii=False, indent=2))
    print(informe)
    if validas:
        print(f"\nPropuestas guardadas para el validador: {len(validas)}")
        for proposal in validas:
            print(f"  · {proposal['seccion']}.{proposal['perilla']}: "
                  f"{proposal.get('valor_actual')} → {proposal.get('valor_propuesto')}")
    if rechazadas:
        print(f"Propuestas rechazadas por fuera de rango: {len(rechazadas)}")
    return 0


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--offline", action="store_true",
                        help="Análisis determinista sin llamar a la LLM")
    parser.add_argument("--force", action="store_true",
                        help="Permitir propuestas aunque haya pocas manos")
    args = parser.parse_args()
    try:
        return run(offline=args.offline, force=args.force)
    except RuntimeError as error:
        print(f"Coach sin conexión: {error}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
