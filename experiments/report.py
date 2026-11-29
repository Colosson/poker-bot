"""Build an offline Spanish report from five matched runs and the preflop table."""
import argparse
import csv
import json
from html import escape
from math import comb
from pathlib import Path
from statistics import median

from strategy.preflop import DATA, TRIALS
from table.engine import RANKS


def fmt(x, decimals=1, signed=False):
    if x is None:
        return "—"
    return format(x, f"{'+' if signed else ''},.{decimals}f").translate(str.maketrans(",.", ".,"))


def interval(values):
    return " a ".join(fmt(v, 1, True) for v in values) if values else "—"


def table(headers, rows):
    head = "".join(f"<th scope='col'>{escape(str(h))}</th>" for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{escape(str(v))}</td>" for v in row) + "</tr>" for row in rows)
    return f"<div class='scroll'><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>"


def refs(*items):
    return " · ".join(f'<a href="{url}">{title}</a>' for title, url in items)


def disagreements_section(d):
    t = d["totals"]
    comparisons = table(
        ("Jugadores", "Decisiones", "Misma jugada", "Jev apostó o subió", "Reglas habrían apostado o subido"),
        [(r["jugadores"], r["turns"], f"{r['agree']} ({fmt(100*r['agree']/r['turns'])} %)",
          r["jev_raises"], r["rules_raises"]) for r in d["rows"]])
    def cards(hand):
        return " ".join(c[:-1] + {"s":"♠","h":"♥","d":"♦","c":"♣"}[c[-1]] for c in hand) or "—"
    def action(e, key):
        chosen = e[key]
        if chosen.startswith("raise_to_"):
            verb = "Subir a " if e["call_chips"] else "Apostar "
            return verb + fmt(int(chosen.split("_")[-1]) / e["bb_chips"], 1) + " BB"
        return {"check":"Pasar", "call":"Igualar", "fold":"Retirarse"}[chosen]
    examples = table(("Jugadores", "Cartas propias", "Comunitarias", "Bote antes de actuar", "Jev", "Reglas"),
        [(e["jugadores"], cards(e["hero_cards"]), cards(e["board"]), fmt(e["pot_chips"]/e["bb_chips"],1)+" BB",
          action(e, "jev"), action(e, "rules")) for e in d["examples"]])
    matrix = d["family_matrix"]
    return (f'<section><h2>Dónde se separaron las decisiones</h2><p>Volvimos a jugar las 800 manos con '
            f'las acciones registradas. Se reprodujeron el saldo y la comisión de cada reparto. En los '
            f'{fmt(t["turns"],0)} turnos reales de Jev, las reglas habrían elegido exactamente la misma jugada '
            f'{fmt(t["agree"],0)} veces ({fmt(100*t["agree"]/t["turns"])} %).</p>{comparisons}'
            f'<p>Las reglas habrían apostado o subido en {t["rules_raises"]} ocasiones. En esos turnos Jev pasó '
            f'{matrix["check"]["raise"]} veces e igualó {matrix["call"]["raise"]}. También pagó '
            f'{matrix["call"]["fold"]} veces cuando las reglas se habrían retirado. Estas frecuencias describen '
            f'los estados que alcanzó Jev. El efecto de cambiar una sola decisión requeriría jugar sus continuaciones.</p>'
            f'<h3>Tres manos del piloto</h3>{examples}<p><a href="discrepancias.json">Decisiones por calle y menús de los ejemplos</a></p></section>')


def matrix():
    with DATA.open() as source:
        known = {row["hand"]: row for row in csv.DictReader(source)}
    ranks = RANKS[::-1]
    rows = []
    for i, r in enumerate(ranks):
        cells = []
        for j, s in enumerate(ranks):
            name = r+r if i == j else r+s+"s" if i < j else s+r+"o"
            p = [float(known[name][f"equity_{n}_opponents"]) for n in range(1,6)]
            values = ",".join(str(round(x*100,1)) for x in p)
            cells.append(f"<td data-prob='{values}'><b>{name}</b><small>{fmt(100*p[0])}%</small></td>")
        rows.append("<tr>"+"".join(cells)+"</tr>")
    return "<div class='scroll'><table id='grid' aria-label='Equity por mano inicial y ocupación'><tbody>"+"".join(rows)+"</tbody></table></div>"


def write_report(directory, estimate):
    raw = [json.loads((directory/f"mesa-{n}.json").read_text()) for n in range(2,7)]
    rows = [run["occupancies"][str(n)] for n,run in enumerate(raw,2)]
    if len({(r["strategy_sha256"], r["holdout_seed_start"], r["requested_seeds_per_occupancy"],
             json.dumps(r["table_settings"], sort_keys=True)) for r in raw}) != 1:
        raise ValueError("Las cinco corridas difieren en configuración o versión.")
    nseeds = raw[0]["requested_seeds_per_occupancy"]
    stake = raw[0]["table_settings"]
    sb, bb = stake["small_blind"], stake["big_blind"]
    budget = sum(r["max_usd"] for r in raw)
    known = sum(r["known_cost_usd"] for r in rows)
    reserve = sum(r["committed_upper_usd"] for r in raw)
    missing = sum(r["unknown_usage"] for r in rows)
    calls = sum(r["jev_calls"] for r in rows)
    hands = sum(r["completed_hands_per_policy"] for r in rows)
    good = [(n,r) for n,r in enumerate(rows,2) if r["status"]=="complete"]
    pos = [str(n) for n,r in good if r["paired_delta_bb100"]>0]
    neg = [str(n) for n,r in good if r["paired_delta_bb100"]<0]
    unresolved = [str(n) for n,r in good if r["simultaneous_99pct_ci_bb100"] and
                  r["simultaneous_99pct_ci_bb100"][0] <= 0 <= r["simultaneous_99pct_ci_bb100"][1]]
    rule_signal = [str(n) for n,r in good if r["simultaneous_99pct_ci_bb100"] and r["simultaneous_99pct_ci_bb100"][1]<0]
    estimate_data = json.loads(estimate.read_text())
    tier = estimate_data["combined"][str(nseeds)]
    results = table(("Jugadores","Manos por estrategia","Reglas","Jev","Diferencia","IC 95 % pareado","IC 99 % por mesa¹"),
                    [(n,r["completed_hands_per_policy"],fmt(r["rules_bb100"]),fmt(r["jev_bb100"]),
                      fmt(r["paired_delta_bb100"],1,True),interval(r["paired_95pct_ci_bb100"]),
                      interval(r["simultaneous_99pct_ci_bb100"])) for n,r in enumerate(rows,2)])
    costs = table(("Jugadores","Estado","Intentos Jev","Tokens entrada","Costo medido USD","p95 (s)","Rake mesa con reglas²","Rake mesa con Jev²"),
                  [(n,{"complete":"Completa"}.get(r["status"],r["status"]),r["jev_calls"],fmt(r["inputs"],0),
                    fmt(r["known_cost_usd"],5),fmt(r["jev_latency_p95_ms"]/1000 if r["jev_latency_p95_ms"] is not None else None,2),
                    fmt(r["rules_table_rake_bb100"]),fmt(r["jev_table_rake_bb100"])) for n,r in enumerate(rows,2)])
    per_deal = []
    for n, r in good:
        deltas = [v["delta_bb100"] for v in r["deal_results"]]
        per_deal.append((n,sum(x>0 for x in deltas),sum(x==0 for x in deltas),sum(x<0 for x in deltas),
                         fmt(median(deltas),1,True),fmt(min(deltas),1,True),fmt(max(deltas),1,True)))
    distribution = table(("Jugadores","Jev ganó más","Empate","Reglas ganaron más","Mediana","Mínimo","Máximo"), per_deal)
    outs = table(("Outs fijos distintos","Flop → turn","Turn → river","Flop → river, dos cartas"),
                 [(n,fmt(100*n/47,2)+" %",fmt(100*n/46,2)+" %",fmt(100*(1-comb(47-n,2)/comb(47,2)),2)+" %") for n in (2,4,8,9,12,15)])
    # The pot is 100 chips before the bet; the caller can claim all matched chips.
    odds = table(("Apuesta rival, % del bote","Equity mínima sin comisión","Equity mínima con 5 %³"),
                 [(fmt(100*f,0)+" %",fmt(100*f/(1+2*f),2)+" %",fmt(100*f/((1+2*f)*.95),2)+" %") for f in (.25,.5,.75,1,2)])
    examples = []
    for n, row in good:
        for e in row.get("decision_examples",[])[:1]:
            action = {"call":"Igualar","fold":"Retirarse","check":"Pasar"}.get(e["chosen"],str(e["chosen"]).replace("raise_to_","Subir a "))
            examples.append((n,e["deal"],e["hero"]+1,e["street"],fmt(e["pot"]/bb,2),action,
                             fmt(e["equity"]*100)+" %" if e["equity"] is not None else "—",
                             fmt(e["pot_odds"]*100)+" %" if e["pot_odds"] is not None else "—"))
    examples_html = table(("Jugadores","Reparto","Asiento","Calle","Bote (BB)","Acción Jev","Equity global","Precio neto del call"),examples)
    with (directory/"repartos.csv").open("w",newline="",encoding="utf-8") as out:
        w=csv.writer(out)
        w.writerow(("jugadores","semilla","reglas_bb100","jev_bb100","diferencia_bb100"))
        for n,r in good:
            for d in r["deal_results"]:
                w.writerow((n,d["seed"],d["rules_bb100"],d["jev_bb100"],d["delta_bb100"]))
    signtext = ("La diferencia observada favoreció a Jev en mesas de " + ", ".join(pos) + " jugadores. ") if pos else ""
    signtext += ("Las reglas obtuvieron más fichas en mesas de " + ", ".join(neg) + " jugadores. ") if neg else ""
    if len(good)<5:
        signtext += "Las ocupaciones incompletas figuran sin estimación de rendimiento. "
    decision = "Mantendría las reglas como referencia." if not pos else "Revisaría cada ocupación por separado."
    if rule_signal:
        decision += " Tras ajustar por las cinco comparaciones, la señal favorece a las reglas en mesas de " + ", ".join(rule_signal) + " jugadores."
    if unresolved:
        decision += " En las mesas de " + " y ".join(unresolved) + " jugadores, los intervalos también admiten una ventaja de Jev."
    inputs = sum(r["inputs"] for r in rows)
    next_tier = estimate_data["combined"]["100"]
    extrap = known * 100/nseeds if len(good)==5 else None
    sensitivity = ""
    sensitivity_file = directory/"sensibilidad.json"
    if sensitivity_file.exists():
        sensitivity = sensitivity_section(json.loads(sensitivity_file.read_text()))
    gg = refs(("Tarifas de Hold’em 6-max, GGPoker","https://legal.ggpoker.com/poker-games/texas-holdem/"),
              ("Cobro preflop, ayuda de GGPoker","https://help.ggpoker.nl/article/Cashgames---Veelgestelde-vragen"))
    caps = table(("Ciegas en USD", "Rake", "2 jugadores", "3 jugadores", "4 jugadores", "5 o 6 jugadores"),
                 [("0,01 / 0,02","5 %","2,5 BB","5 BB","7,5 BB","10 BB"),
                  ("1 / 2","5 %","0,75 BB","1,5 BB","2,25 BB","3 BB")])
    disagreements = json.loads((directory/"discrepancias.json").read_text())
    if disagreements["strategy_sha256"] != raw[0]["strategy_sha256"] or disagreements["totals"]["turns"] != calls:
        raise ValueError("El registro de decisiones no coincide con las corridas.")
    audit = json.loads((directory/"auditoria-opciones.json").read_text())
    if audit["strategy_sha256"] != raw[0]["strategy_sha256"] or audit["turns"] != calls:
        raise ValueError("La auditoría del menú no coincide con las corridas.")
    source_outs = refs(("Outs y cartas que también ayudan al rival, PokerStars","https://www.pokerstars.com/poker/learn/lesson/calculating-outs/"))
    source_call = refs(("Pot odds y equity realizable, GTO Wizard","https://blog.gtowizard.com/what-are-pot-odds-in-poker/"))
    source_spr = refs(("Stack efectivo y SPR, GTO Wizard","https://blog.gtowizard.com/stack-to-pot-ratio/"))
    page = f"""<!doctype html><html lang="es"><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Jev frente a las reglas · Informe de práctica</title><style>
*{{box-sizing:border-box}}body{{margin:0;background:#f9f7f1;color:#18352c;font:16px/1.55 system-ui,sans-serif}}main{{max-width:1140px;margin:auto;padding:clamp(18px,4vw,55px)}}
header,section{{padding:17px 0;border-bottom:1px solid #cad4ca}}h1,h2,h3{{font-family:Georgia,serif;line-height:1.12;color:#18392d}}h1{{font-size:clamp(34px,5vw,55px);margin:.3em 0}}h2{{font-size:28px;margin:12px 0}}h3{{font-size:21px}}p{{max-width:95ch}}.result{{font-size:19px}}.note,small{{font-size:14px;color:#495c53}}.scroll{{overflow:auto}}table{{border-collapse:collapse;width:100%;font-size:14px;font-variant-numeric:tabular-nums}}th,td{{text-align:left;vertical-align:top;padding:8px;border-bottom:1px solid #d1d8ce}}th{{background:#e2eadf}}a{{color:#175d49}}summary,label,select{{font-weight:600}}summary,select{{cursor:pointer}}select{{background:#fffefa;font:inherit;padding:5px 12px;border:1px solid #608070;border-radius:3px}}#grid{{min-width:760px;margin:.7em 0}}#grid td{{text-align:center;padding:4px 2px;border:2px solid #f9f7f1}}#grid td small{{display:block;font-size:12px;color:#273b32}}@media print{{summary,select{{color:black}}section{{break-inside:avoid}}#grid{{min-width:0}}}}
</style><main><header><p>Mesa de práctica · Hold’em cash</p><h1>¿Juega mejor Jev que las reglas?</h1>
<p class="result">{fmt(hands*2,0)} manos completadas, {fmt(hands,0)} por estrategia. {signtext}</p><p>{decision}</p></header>
<section><h2>Ganancia neta por ocupación</h2><p>Las cifras están en ciegas grandes por 100 manos (bb/100), después de la comisión. Una diferencia positiva favorece a Jev.</p>{results}
<p class="note">¹ Se remuestrean repartos completos con todas sus rotaciones. Se muestran el intervalo marginal del 95 % y el del 99 % para cada mesa como ajuste exploratorio por cinco comparaciones. Con solo {nseeds} repartos por ocupación, los extremos de estos intervalos son sensibles a unos pocos botes grandes.</p>
<details><summary>Quién ganó más en cada reparto y cuánto influyen los extremos</summary><p>Los tres primeros conteos comparan el saldo de cada estrategia después de rotarla por todos los asientos del reparto. La mediana y los extremos son diferencias Jev menos reglas en bb/100.</p>{distribution}</details>
<p><a href="repartos.csv">Descargar resultados por reparto</a> · <a href="archivo-eventos.jsonl">Registros del piloto y sus decisiones en JSONL</a></p></section>
{disagreements_section(disagreements)}
<section><h2>¿Podía Jev apostar?</h2><p>Sí. Reconstruimos el mensaje del modelo con la versión exacta del piloto. En {fmt(audit['menus_offering_raise'],0)} de {fmt(calls,0)} turnos había tres o cuatro tamaños legales. Una prueba local verificó que el adaptador aplicaba correctamente las {fmt(audit['serialized_raise_ids_accepted_by_decoder_in_mock'],0)} opciones de apuesta o subida al recibirlas como respuesta.</p>
<p>Siempre se listaban primero pasar, retirarse o igualar, según el turno. Cada tamaño de apuesta competía como opción independiente. TypeSafe indica que el orden puede influir en la elección. El registro conservó la acción elegida. Haría falta una prueba controlada para saber si el orden, los tamaños o la información de valor de la apuesta explican la pasividad. <a href="auditoria-opciones.json">Auditoría de los menús</a> · <a href="https://docs.typesafe.ai/model-jaggedness">Sensibilidad del modelo</a> · <a href="https://docs.typesafe.ai/primitives/choice">Cómo selecciona una opción Jev</a></p></section>
<section><h2>Costo y funcionamiento</h2><p>Antes de jugar estimamos US$ {fmt(tier['estimated_usd'],5)} para {tier['calls']} consultas. El techo aprobado fue de US$ {fmt(budget,2)}. Se hicieron <b>{fmt(calls,0)} consultas</b> con {fmt(inputs,0)} tokens de entrada medidos. El costo calculado con el uso devuelto por la API fue de <b>US$ {fmt(known,5)}</b>. Quedaron {missing} consultas sin medición. Incluidas las reservas pendientes, el total contabilizado fue de US$ {fmt(reserve,5)}.</p>{costs}
<p class="note">² Comisión total cobrada a todos los jugadores de la mesa por cada cien manos. Los resultados netos ya incluyen su efecto. El mensaje compacto promedió {fmt(inputs/calls,0)} tokens de entrada por decisión. Jev 1.14 factura US$0,042 por millón de tokens de entrada y la salida es gratuita. <a href="https://docs.typesafe.ai/models">Tarifa del proveedor</a></p></section>
<section><h2>Cómo se compararon las estrategias</h2><p>Los dos agentes recibieron la misma información pública y sus propias cartas. Para cada ocupación jugamos {nseeds} repartos reservados y situamos al agente una vez en cada asiento. Regla y Jev enfrentaron por separado a los mismos rivales programados; esos rivales usan las acciones disponibles y azar reproducible, sin evaluar sus cartas. El motor resolvió las manos directamente para medir la política sin errores de pantalla.</p>
<p>Las ciegas fueron {sb}/{bb} fichas, con {stake['buy_in_bb']} BB iniciales por jugador en cada mano. La mesa simulada retuvo {stake['rake_bps']/100:g} % del bote disputado al llegar al flop hasta {stake['rake_cap_bb']} BB por mano. Devolvió lo no igualado. Las ganancias elevadas en bb/100 reflejan estos rivales sintéticos y la influencia de unos pocos botes grandes.</p>
<details><summary>Ver una decisión de Jev en cada ocupación</summary>{examples_html}</details><p><a href="fuentes-del-piloto.zip">Código y tabla de probabilidades usados en el piloto</a></p></section>
<section><h2>Qué cobra una mesa real</h2><p>Como referencia, estos son los topes publicados para dos niveles de Hold’em 6-max de GGPoker, convertidos a ciegas grandes. El mismo porcentaje tiene un efecto distinto según el nivel y cuántos jugadores reciben cartas.</p>{caps}
<p>A US$0,01/0,02 con seis jugadores, el tope publicado equivale a 10 BB. El tope del piloto fue de 3 BB. La ayuda de GGPoker también contempla cobro preflop cuando hay una resubida (3-bet) o superior. El simulador del piloto empezó a cobrar al llegar al flop. {gg}</p></section>
<section><h2>Las 169 manos iniciales</h2><p>La matriz muestra el porcentaje esperado del bote en el showdown si todos llegan al river, frente a cartas rivales uniformes y contando los empates. Se simularon {fmt(TRIALS,0)} repartos por clase. El error estándar máximo por celda es de 0,5 puntos porcentuales. Las diagonales son parejas; «s» indica el mismo palo y «o» palos distintos.</p>
<label for="seats">Jugadores en la mano </label><select id="seats">{"".join(f"<option value='{n-2}'>{n}</option>" for n in range(2,7))}</select>{matrix()}
<p class="note">Contra un rival, AA obtiene cerca del 86 % del bote en esta simulación. Contra cinco ronda el 50 %. Un rival que solo continúa con manos fuertes cambia esas probabilidades. Puedes consultar los valores y el número de combinaciones en el archivo CSV adjunto.</p><a href="../../strategy/data/preflop_equity.csv">Tabla completa en CSV</a></section>
<section><h2>Cuándo paga el precio de igualar</h2><p>Para un call que cierra la acción, el umbral es el importe a igualar dividido por el bote final elegible después de la comisión. Con un bote de 10 BB y una apuesta rival de 5 BB, igualar cuesta 5 para disputar 20. Con rake de 1 BB, el umbral sube de 25 % a 26,32 %. Si una parte del bote corresponde solo a otros jugadores, el agente calcula los derechos por capa. {source_call}</p>{odds}
<p class="note">³ Ejemplo continuo para una decisión terminal, un solo bote, cobro del 5 % y tope sin activar. Si quedan apuestas por hacer, influyen qué cartas llegarán, cuánto se pueda ganar o perder y la posición.</p>
<h3>Proyectos en el flop y el turn</h3>{outs}<p>La última columna calcula la probabilidad de ver al menos una de las cartas de un conjunto fijo, usando extracción sin reemplazo. Por ejemplo, un proyecto de color de nueve cartas tiene 19,15 % en la próxima carta y 34,97 % si se ven ambas. Pagar una apuesta en el flop solo garantiza ver el turn si la acción queda cerrada. Una carta que completa el color también puede completar una mano superior para otro jugador. {source_outs}</p>
<h3>Stack, posición y decisión</h3><p>Con 30 BB en el bote, un stack efectivo de 30 BB produce un SPR de 1; con 150 BB efectivos, el SPR es 5. En la segunda situación queda más dinero por disputar en calles futuras. El agente ahora considera profundidad y SPR frente a cada rival, posición posflop, cartas que completan proyectos y equity elegible en botes secundarios. La política local usa estos factores al elegir si continúa y cuánto sube; Jev recibe los mismos datos. {source_spr}</p></section>
{sensitivity}<section><h2>Qué probar después</h2><ol>
<li>Revisar cómo Jev interpreta las opciones de apostar y subir. Usar manos reservadas con apuestas por valor claras y controles donde convenga pasar o retirarse. Comparar dos presentaciones de las mismas acciones y medir jugada elegida, tokens por decisión y costo.</li>
<li>Probar ambas políticas contra rivales que utilicen sus cartas. Medir por separado los resultados ante un rival que paga con frecuencia, uno selectivo y otro que resube. Después variar una sola condición por tanda, por ejemplo el stack efectivo o la tabla de comisiones.</li>
<li>Reservar semillas nuevas y fijar de antemano la mejora mínima relevante, por ejemplo 5 bb/100. La regla de adopción de este proyecto pide 1.000 repartos por ocupación y un intervalo ajustado favorable. Aun con esa muestra, un intervalo amplio puede dejar la decisión abierta.</li></ol>
<p>Como referencia de presupuesto, 100 repartos nuevos por ocupación sumarían 4.000 manos. A la tasa de uso observada costarían aproximadamente US$ {fmt(extrap if extrap is not None else next_tier['estimated_usd'],3)}. Un cambio en rivales o en las opciones del modelo puede cambiar esa cifra.</p></section>
<script>const sel=document.getElementById('seats');function paint(){{document.querySelectorAll('[data-prob]').forEach(cell=>{{const p=Number(cell.dataset.prob.split(',')[Number(sel.value)]);cell.querySelector('small').textContent=p.toFixed(1).replace('.',',')+' %';cell.style.background='hsl(142 25% '+(95-.39*p)+'%)';}})}}sel.addEventListener('change',paint);paint();</script></main></html>"""
    dest=directory/"informe.html"
    dest.write_text(page,encoding="utf-8")
    return dest


def sensitivity_section(data):
    base = {(r["players"],r["depth_bb"],r["rake_bps"]):r for r in data["scenarios"]}
    effects = data["paired_rake_effects"]
    values = []
    for e in effects:
        n, d = e["players"], e["depth_bb"]
        taxed = base[n,d,500]
        values.append((n,d,fmt(base[n,d,0]["hero_net_bb100"]),fmt(taxed["hero_net_bb100"]),
                       fmt(e["delta_hero_net_bb100"],1,True),interval(e["paired_95pct_ci_bb100"]),
                       fmt(taxed["table_rake_bb100"])))
    total = sum(r["same_state_rake_comparisons"] for r in base.values())
    different = sum(r["same_state_actions_changed"] for r in base.values())
    body = table(("Jugadores","Stack (BB)","Reglas sin rake","Reglas con rake","Cambio neto","IC 95 % del cambio","Rake de toda la mesa"),values)
    return (f'<section><h2>Qué cambió al variar stacks y comisión</h2><p>En una prueba local adicional se jugaron '
            f'{fmt(data["hands"],0)} manos con reglas en 18 configuraciones. Cada alternativa usó los mismos '
            f'{data["seed_blocks_per_cell"]} repartos y rotó los asientos. En {fmt(different,0)} de '
            f'{fmt(total,0)} decisiones ({fmt(100*different/total,2)} %) cambió la jugada elegida cuando se modificó '
            f'únicamente la tarifa en el mismo estado. La comisión también reduce el premio cuando la jugada no cambia.</p>'
            f'{body}<p class="note">Resultados en bb/100. La diferencia es el efecto combinado del cobro y de las '
            f'decisiones que cambió en esta referencia. El rake de mesa suma lo cobrado a todos los jugadores. '
            f'Esta prueba local costó US$0 en inferencia.</p><a href="sensibilidad.json">Resultados detallados por escenario</a></section>')


if __name__=="__main__":
    parser=argparse.ArgumentParser(description=__doc__)
    parser.add_argument("directory",type=Path)
    parser.add_argument("--estimate",type=Path,required=True)
    a=parser.parse_args()
    print(write_report(a.directory,a.estimate))
