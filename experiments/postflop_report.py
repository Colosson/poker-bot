"""Build the Spanish report for the postflop-only study and the continuous COP session."""
import argparse
import hashlib
import json
from decimal import Decimal, ROUND_CEILING
from pathlib import Path
from statistics import mean

from experiments.cash_report import STYLE, number, table, trajectory

DEFAULT = Path(__file__).resolve().parents[1] / "runs" / "postflop-nuevos-20261128"
NAMES = {"loose_passive": "Suelto y pasivo", "calling_station": "Pagador frecuente",
         "tight_passive": "Selectivo y pasivo", "erratic_aggressive": "Agresivo irregular",
         "selective_aggressive": "Regular selectivo-agresivo", "multiway": "Más de un rival"}
STREETS = {"flop": "Flop", "turn": "Turn", "river": "River"}


def interval(ci, digits=2):
    return " a ".join(number(n, digits, True) for n in ci) if ci else "Sin estimar"


def bb(x, digits=2):
    return number(x, digits, True)


def money(x):
    return "US$" + number(x, 6)


def upper_cost(x):
    return money(Decimal(str(x)).quantize(Decimal(".000001"), rounding=ROUND_CEILING))


def subgroup_table(groups, depth=False):
    label = "Stack inicial" if depth else "Perfil"
    interval_field = "paired_ci95_bb100" if depth else "paired_ci99_bb100"
    rows = []
    for key, g in groups.items():
        name = f"{key} BB" if depth else NAMES[key]
        rows.append((name, number(g["control"]["hands"], 0), bb(g["control"]["bb100"]), bb(g["challenger"]["bb100"]),
                     bb(g["delta_bb100"]), interval(g[interval_field]), g["pairs_with_different_net"]))
    return table((label, "Manos por versión", "Local · BB/100", "Jev · BB/100", "Diferencia",
                  "IC 95 %" if depth else "IC 99 %", "Pares con saldo distinto"), rows)


def findings(groups):
    positive, negative = [], []
    for key, g in groups.items():
        ci=g["paired_ci99_bb100"]
        if not ci or not g["blocks_with_nonzero_delta"]:
            continue
        if ci[0] > 0:
            positive.append(NAMES[key].lower())
        if ci[1] < 0:
            negative.append(NAMES[key].lower())
    if positive:
        text="El intervalo completo es favorable frente a " + ", ".join(positive) + "."
    else:
        text="Ningún perfil mostró una mejora que quedara por encima de cero en su intervalo del 99 %."
    if negative:
        text += " El intervalo completo indica una pérdida frente a " + ", ".join(negative) + "."
    return text


def session_values(section):
    h=section["hero"]
    return (section["hands"], number(h["rebuys"], 0), number(h["total_invested_cop"],0),
            number(h["ending_cop"],0), bb(h["net_cop"],0), bb(h["bb100"]), number(section["table_rake_cop"],0))


def build(folder):
    def load(file):
        return json.loads((folder/file).read_text(encoding="utf-8"))
    study, cash = load("ab.json"),load("cash500.json")
    if (study["status"],cash["status"])!=("complete","complete"):
        raise ValueError("Faltan resultados definitivos")
    action, calibration = load("valor-postflop.json"), load("calibracion-perfiles.json")
    quote, cash_quote = load("cotizacion.json"), load("cash500-cotizacion.json")
    pairs = (folder/cash["hand_log"]).read_bytes()
    if hashlib.sha256(pairs).hexdigest() != cash["hand_log_sha256"]:
        raise ValueError("Los pares de manos no coinciden con el cierre")
    log = [json.loads(line) for line in pairs.splitlines()]
    overall=study["overall"]
    ab_usage, cash_usage = study["usage"],cash["usage"]
    known=ab_usage["known_usd"]+cash_usage["known_usd"]
    upper=ab_usage["committed_upper_usd"]+cash_usage["committed_upper_usd"]
    unknown=ab_usage["unknown_usage"]+cash_usage["unknown_usage"]
    total=2*overall["control"]["hands"]
    methods=study["settings"]
    snapshots = []
    points = [(0,10.,0.)]
    cumulative = 0
    reloads=[]
    for pair in log:
        hand=pair["jev"]
        cumulative+=hand["hero_net_cop"]
        points.append((hand["hand"],hand["closing"][0]/10000,cumulative/10000))
        if hand["rebuys"][0]:
            reloads.append(hand["hand"])
        if hand["hand"] in (100,200,300,400,500):
            snapshots.append((hand["hand"],number(hand["closing"][0],0),number(cumulative,0),len(reloads)))
    if len(log)!=500 or cumulative!=cash["jev"]["hero"]["net_cop"]:
        raise ValueError("El saldo final de la gráfica no cuadra con la sesión")
    profile_table = table(("Perfil simulado", "Entra voluntariamente", "Sube preflop", "Apuesta si puede pasar",
                           "Paga al enfrentar apuesta"),
                          ((NAMES[f],*(number(v[k])+" %" for k in
                            ("vpip_pct","pfr_pct","post_free_bet_pct","post_call_when_priced_pct")))
                           for f,v in calibration["pooled"].items()))
    per_street = []
    for key,label in STREETS.items():
        counts=study["advice_by_street"].get(key,{})
        per_street.append((label, counts.get("calls",0), counts.get("changed_same_draw",0),
                           number(counts.get("inputs",0),0),money(counts.get("known_usd",0))))
    cash_headers=("Versión","Manos","Recompras","Total aportado · COP","Stack final · COP",
                  "Neto · COP","BB/100","Comisión total mesa · COP")
    value_rows = []
    for family, r in action["by_rival"].items():
        shifts = [t["change_raise_probability"] for t in action["turns"] if t["rival"] == family]
        shift_pp = 100 * mean(shifts) if shifts else None
        value_rows.append((NAMES[family], r["decisions"], bb(shift_pp, 1), bb(r["gain_per_decision_bb"],3),
                           interval(r["ci99_bb"],3)))
    values = table(("Rival al consultar", "Decisiones", "Cambio en frecuencia de apuesta · puntos porcentuales",
                    "Cambio estimado · BB por consulta", "IC 99 % · BB"), value_rows)
    heads_up = [r for r in action["turns"] if r["rival"] != "multiway"]
    labeled = [r for r in heads_up if r["inferred_public_style"] not in (None, "unknown")]
    correct = sum(r["inferred_public_style"] == r["rival"] for r in labeled)
    cost_rows = []
    for label, q, usage in (("A/B",quote,ab_usage),("Sesión de 500",cash_quote,cash_usage)):
        cost_rows.append((label,money(q["expected_usd"]),usage["ok"],usage["attempts"],
                          number(usage["input_tokens"],0),number(usage["output_tokens"],0),
                          money(usage["known_usd"]),upper_cost(usage["committed_upper_usd"])))
    funds = table(cash_headers,[(label,*session_values(cash[key])) for label,key in (("Reglas locales","control"),("Jev postflop","jev"))])
    state_graph = trajectory(points,reloads)
    if cash["first_advice_change_hand"] is None:
        effect="Jev tomó la misma acción que el sorteo local en todas las consultas de esta sesión."
    else:
        effect=f"Jev cambió la acción local por primera vez en la mano {cash['first_advice_change_hand']}."
    all_ci=overall["paired_ci95_bb100"]
    direction=("El intervalo admite tanto una pérdida como una ganancia." if all_ci[0]<0<all_ci[1] else
               "El intervalo favorece al híbrido en estas mesas." if all_ci[0]>0 else
               "El intervalo favorece al control local en estas mesas." if all_ci[1]<0 else
               "El intervalo alcanza cero.")
    cash_limits=upper_cost(upper)
    billing_note = (f"En {unknown} intentos quedó pendiente confirmar el consumo. Si se reserva el máximo de esos "
                    f"intentos, el gasto total queda acotado por {cash_limits}." if unknown
                    else "Todos los intentos tienen consumo confirmado.")
    css=STYLE+"""
    header h1, h2 {font-family:Georgia,serif} header p {margin:.5em 0} .jump a{display:inline-block;margin:.25em 1em .25em 0}
    h3{margin:1.5em 0 .4em} a{color:#08543d} details{margin:1em 0} summary{cursor:pointer;font-weight:600}
    figure{margin:0}.figure-shell{max-width:940px} .figure-shell svg{width:100%;height:auto} .data li{margin:.3em 0}
    """
    html=f"""<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Jev solo postflop · Cash con rivales nuevos</title><style>{css}</style></head><body><main>
<header><p class="note">28 de noviembre de 2026 · Hold’em cash simulado · Seis jugadores</p><h1>Jev solo postflop</h1>
<p class="intro">En {number(total,0)} manos, añadir Jev después del flop cambió el resultado en
<strong>{bb(overall['delta_bb100'])} BB por 100 manos</strong> frente a las reglas locales,
con intervalo del 95 % de {interval(all_ci)}. {direction}</p>
<nav class="jump"><a href="#perfiles">Resultados por rival</a><a href="#sesion">Sesión de 500 manos</a><a href="#costos">Costo</a><a href="#datos">Datos</a></nav></header>
<section><h2>Comparación a 10 y 20 BB</h2>
<p>Cada par tuvo las mismas cartas, el mismo asiento y los mismos individuos. Preflop, ambos jugaron con las reglas
locales. Cuando hubo varias acciones admisibles en flop, turn o river, la versión con Jev combinó el
75 % de las frecuencias locales con el 25 % de las frecuencias del modelo. El tamaño de apuesta y el sorteo fueron comunes.
Jev recibió las cartas propias y la acción pública, incluidas lecturas obtenidas de {methods['warmup_hands_per_lineup']} manos previas por mesa.</p>
{subgroup_table(study['by_depth'],depth=True)}
<p>La comparación reinicia los stacks en cada mano. Se rotaron seis posiciones por reparto, con
{methods['blocks_per_cell']} repartos independientes por profundidad y composición. Las ciegas fueron 5.000/10.000
COP de práctica y el rake fue del 5 % con tope de 3 BB en manos con flop. Todos los resultados de juego descuentan esa comisión.</p></section>
<section id="perfiles"><h2>Frente a qué perfiles cambia el resultado</h2>
<h3>Cuando queda un solo rival al empezar el flop</h3><p>{findings(study['by_initial_heads_up_rival'])}
La clasificación usa el perfil del rival simulado que llegó al flop frente al agente, antes de cualquier consejo de Jev.
Se incluyen los flops en los que hubo un turno para actuar. Los all-ins preflop que fueron directamente a showdown
figuran en el resultado de mesa completa. Las cifras expresan el resultado por cien manos del grupo.</p>
{subgroup_table(study['by_initial_heads_up_rival'])}
<h3>Mesas según su composición inicial</h3>
<p>En las primeras cuatro composiciones hubo tres rivales del perfil indicado, un cuarto recreacional distinto y un regular.
La mesa de referencia tuvo dos regulares selectivo-agresivos y tres recreacionales. Estas cifras incluyen botes con varios
jugadores y manos que terminaron preflop.</p>
{subgroup_table(study['by_focal'])}
<p class="note">Los intervalos remuestrean bloques de reparto dentro de cada profundidad y composición. Para consultar
cinco perfiles simultáneamente, se muestran intervalos del 99 % por perfil. Con pocos pares de saldo distinto,
la incertidumbre puede ser mayor de lo que sugiere el intervalo. Los rivales son individuos sintéticos con parámetros
distintos dentro de cada estilo.</p>
<details><summary>Cómo jugaron los cinco perfiles en la calibración independiente</summary>
<p>Se observaron {number(calibration['total_hands'],0)} manos. Cada frecuencia usa las oportunidades que tuvo el jugador para esa acción.</p>{profile_table}</details>
</section>
<section><h2>Valor de las probabilidades que asignó Jev</h2>
<p>Para las {action['all_turns']['decisions']} consultas reales, simulamos {number(action['simulations'],0)} continuaciones sin costo de API.
En cada decisión conservamos las cartas privadas ya repartidas. En cada uno de {action['draws_per_turn']} futuros,
comparamos apostar con la alternativa pasiva sobre las mismas cartas futuras y el mismo azar del rival.
Las decisiones posteriores siguieron las reglas locales. La tabla muestra cuánto valió cambiar las frecuencias de las
dos acciones, por turno consultado. El perfil corresponde al rival que seguía en el bote al pedir el consejo.</p>{values}
<p>En los {len(heads_up)} turnos consultados con un solo rival, el lector asignó un estilo específico en {len(labeled)}.
Ese estilo coincidió con el del simulador en {correct} turnos. Si el lector aún dudaba, Jev recibía las frecuencias
observadas y la indicación de estilo desconocido. Este recuento incluye consultas repetidas a un mismo rival.</p>
<p class="note">Se evalúan situaciones que alcanzó el agente, con las cartas privadas de esos repartos.
Cada jugador solo ve sus cartas y la información pública. El intervalo aproxima la variación entre bloques de mesa y reparto.
Esta medida por consulta se interpreta por separado del resultado total por cien manos.</p></section>
<section id="sesion"><h2>500 manos con 100.000 COP iniciales</h2>
<p>Los seis jugadores arrancaron con 100.000 COP cada uno. Al perder todas sus fichas, el jugador volvió a entrar
por 100.000 COP antes de la mano siguiente. El máximo por entrada fue de 300.000 COP. Un stack que superó esa cifra
con ganancias siguió en juego. Cada versión jugó 500 manos con los mismos mazos, posiciones y cinco rivales nuevos.
Los stacks y las lecturas de cada versión evolucionaron con sus propias jugadas.</p>{funds}
<p>{effect} La diferencia final entre versiones fue de <strong>{bb(cash['delta_jev_minus_control_cop'],0)} COP</strong>.
La columna de comisión suma lo cobrado a toda la mesa. Una sola trayectoria de 500 manos describe esa sesión.</p>
<figure class="figure-shell">{state_graph}<figcaption>Trayectoria de Jev en BB. La línea verde es el stack en mesa,
la segunda línea es el resultado acumulado tras descontar todos los aportes. Cada punto inferior marca una recompra.
Una BB equivale a 10.000 COP.</figcaption></figure>
<details><summary>Saldo y recompras de Jev cada 100 manos</summary>
{table(("Mano","Stack al cierre · COP","Neto acumulado · COP","Recompras acumuladas"),snapshots)}</details></section>
<section id="costos"><h2>Costo real de las dos pruebas</h2>
<p>El costo conocido según los recibos y la tarifa fue de <strong>{money(known)}</strong>.
{billing_note} Los importes en dólares corresponden a la API y los resultados en COP corresponden a fichas simuladas.
TypeSafe cobra US$0,042 por millón de tokens de entrada a Jev 1.14 y ofrece los tokens de salida sin cargo.
<a href="https://docs.typesafe.ai/models">Tarifa de TypeSafe</a></p>
{table(("Prueba","Estimado antes de jugar","Respuestas válidas","Intentos","Tokens entrada","Tokens salida","Costo conocido","Máximo contabilizado"),cost_rows)}
<h3>Uso de Jev por calle en el A/B</h3>{table(("Calle","Consultas válidas","Acciones cambiadas","Tokens entrada","Costo conocido"),per_street)}
<p>{overall['challenger']['changed']} consultas cambiaron la acción frente al mismo sorteo local en
{number(overall['challenger']['turns'],0)} turnos del agente. Todas las decisiones preflop se resolvieron localmente.</p></section>
<section id="datos"><h2>Datos de la prueba</h2><ul class="data">
<li><a href="ab.json">Resultados A/B por stack, composición y rival único</a> · <a href="cotizacion.json">Cotización del A/B</a></li>
<li><a href="cash500.json">Cierre de las 500 manos y saldos por jugador</a> · <a href="cash500-manos.jsonl">Registro completo de los 500 pares de manos</a> · <a href="cash500-cotizacion.json">Cotización de la sesión</a></li>
<li><a href="valor-postflop.json">Valor estimado de cada recomendación</a> · <a href="calibracion-perfiles.json">Frecuencias observadas de los rivales</a></li>
</ul></section></main></body></html>"""
    path=folder/"informe.html"
    path.write_text(html,encoding="utf-8")
    return path


if __name__=="__main__":
    cli=argparse.ArgumentParser(description=__doc__)
    cli.add_argument("--folder",type=Path,default=DEFAULT)
    print(build(cli.parse_args().folder))
