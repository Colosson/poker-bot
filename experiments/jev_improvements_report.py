"""Render the paired short cash study from its verified result files."""
import argparse
import json
from pathlib import Path

from experiments.short_stack_report import number, table

DEFAULT = Path(__file__).resolve().parents[1] / "runs" / "mejoras-jev-20261128"


def interval(bounds, digits=2):
    return " a ".join(number(v, digits, signed=True) for v in bounds)


def signed(value, digits=2):
    return number(value, digits, signed=True)


def percent(fraction):
    return "—" if fraction is None else number(100 * fraction) + " %"


def move(action, bb):
    if action.startswith("raise_to_"):
        return "Subir a " + number(int(action[9:]) / bb, 2).rstrip("0").rstrip(",") + " BB"
    return {"call": "Igualar", "fold": "Retirarse", "check": "Pasar"}[action]


def conclusion(bounds, name):
    if bounds[0] <= 0 <= bounds[1]:
        return f"La muestra admite tanto una pérdida como una ganancia al {name}."
    if bounds[0] > 0:
        return f"En estas mesas el intervalo favorece {name}."
    return f"En estas mesas el intervalo indica una pérdida al {name}."


def build(folder):
    def load(name):
        return json.loads((folder / (name + ".json")).read_text(encoding="utf-8"))

    ab, ablation = load("ab"), load("ablacion-lecturas")
    distro, continuation, reads, quote = (load(k) for k in ("distribucion", "continuaciones", "lecturas", "cotizacion-ab"))
    if ab["status"] != "complete" or ab["common_blocks"] != ab["settings"]["blocks_per_depth"]:
        raise ValueError("El A/B de manos completas sigue pendiente")
    calibration = next(t for t in quote["targets"] if t["blocks_per_depth"] == ab["common_blocks"])
    arms = ab["by_depth"]
    hands = sum(r["control"]["hands"] for r in arms.values())
    turns = sum(r["challenger"]["turns"] for r in arms.values())
    changes = sum(r["challenger"].get("changed", 0) for r in arms.values())
    usage = ab["usage"]
    blocks = number(ab["common_blocks"], 0)
    total_hands = number(2 * hands, 0)
    by_depth = table(("Stack de entrada", "Manos por versión", "Local · BB/100", "Con Jev · BB/100",
                      "Diferencia", "IC 95 % · BB/100", "Acciones cambiadas"),
                     ((f"{d} BB", number(r["control"]["hands"], 0), signed(r["control"]["bb100"]),
                       signed(r["challenger"]["bb100"]), signed(r["delta_bb100"]),
                       interval(r["paired_ci95_bb100"]), r["challenger"].get("changed", 0)) for d, r in arms.items()))
    contexts = {"unopened": "Bote sin abrir", "isolation": "Después de uno o más limps",
                "facing_open": "Frente a una apertura", "facing_reraise": "Frente a una resubida",
                "postflop": "Después del flop"}
    advice_rows = []
    for context, counts in ab["advice_by_context"].items():
        advice_rows.append((contexts.get(context, context), number(counts["valid_calls"], 0),
                            number(counts["input_tokens"], 0), counts["changed_same_draw"],
                            number(counts["changed_pct"], 1) + " %"))
    advice_table = table(("Situación", "Consultas válidas", "Tokens entrada", "Jugadas cambiadas", "% cambiado"),
                         advice_rows)
    blind_note = ("Cada versión juega las mismas cartas desde los seis asientos. Las decisiones comparten el "
                  "mismo sorteo de acción y el mismo tamaño de apuesta admisible. El resultado descuenta una "
                  "comisión del 5 % con tope de 3 BB cuando hay flop. El stack vuelve a su nivel inicial en "
                  "cada reparto de evaluación. Los intervalos del 95 % se obtienen con 1.000 remuestreos "
                  "de bloques de reparto y condicionan a los cinco rivales y sus historiales de calentamiento.")
    read_rows = []
    for n, r in reads["checkpoints"]["pooled"].items():
        true_regulars = r["group_matrix"]["regular_like"]
        read_rows.append((n, f'{r["classified"]} / {r["seats"]}', percent(r["coverage"]),
                          f'{true_regulars["regular_like"]} / {sum(true_regulars.values())}',
                          percent(r["regular_precision"]), r["novices_classified_regular"]))
    profiles = table(("Manos por rival", "Perfiles asignados", "Cobertura", "Regulares detectados",
                      "Acierto entre etiquetas «regular»", "Recreacionales etiquetados «regular»"), read_rows)
    stress = reads["robustness"]
    stable = stress["pooled"]["stable"]
    variable = stress["pooled"]["temporary_20pct"]
    compare_reads = table(("Stack", "Local sin lectura · BB/100", "Local con lectura · BB/100",
                           "Diferencia", "IC 95 % · BB/100", "Manos con otra acción"),
                          ((f"{d} BB", signed(r["control"]["bb100"]), signed(r["with_reads"]["bb100"]),
                            signed(r["delta_bb100"]), interval(r["paired_ci95_bb100"]),
                            r["hands_with_actual_first_divergence"]) for d, r in ablation["by_depth"].items()))
    example = next(s for s in continuation["spots"] if s["hand_class"] == "76s" and s["depth_bb"] == 20)
    styles = {"loose_passive": "Juega muchas manos y suele pagar", "tight_aggressive": "Selectivo y agresivo",
              "loose_aggressive": "Juega muchas manos y suele subir"}
    action_rows = []
    for key, profile in [*example["profiles"].items(), ("pooled", example["equal_styles"])]:
        delta = profile["alternative_minus_reference"]
        action_rows.append((styles.get(key, "Promedio de los tres"), signed(delta["delta_bb"], 3),
                            interval(delta["paired_ci95_bb"], 3)))
    example_table = table(("Perfil rival en la simulación", "Apostar menos pasar · BB", "IC 95 % · BB"), action_rows)
    runs = continuation["selected_states_equal_weight"]
    preflop_rows = []
    for spot in continuation["spots"]:
        if spot["scenario"] == "postflop" or spot["depth_bb"] > 20:
            continue
        line = {"unopened": "Sin entradas", "limped": "Tras un limp", "facing_open": "Frente a apertura"}[spot["scenario"]]
        delta = spot["equal_styles"]["alternative_minus_reference"]
        first, second = (move(a, spot["public_view"]["big_blind_amount"]) for a in spot["actions"])
        preflop_rows.append((spot["depth_bb"], spot["position"], spot["hand_class"], line, first, second,
                             signed(delta["delta_bb"], 3), interval(delta["paired_ci95_bb"], 3)))
    preflop = table(("Stack · BB", "Posición", "Mano", "Situación", "A", "B", "B menos A · BB", "IC 95 % · BB"),
                    preflop_rows)
    weights_vs_old = runs["distribution_minus_legacy_primary"]
    weights_vs_control = runs["distribution_minus_local_primary"]
    dist = distro["summary"]["primary"]
    example_distribution = next(r for r in distro["rows"] if r["hand_class"] == "76s")
    variant = next(v for v in example_distribution["variants"] if not v["reversed"])
    estimate = number(calibration["expected_usd"], 5)
    cap = number(ab["max_usd"], 2)
    unknown = usage["unknown_usage"]
    unknown_note = (f'En {unknown} intentos el proveedor no confirmó el consumo. Al reservar su máximo, el costo total '
                    f'queda acotado por US${number(usage["committed_upper_usd"], 6)}.' if unknown
                    else "Todos los intentos tienen un consumo registrado.")
    methods_link = "../estudio-short-stack-20261128/informe.html"
    html = f"""<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1">
<title>Jev en cash de 10 y 20 BB</title><style>
*{{box-sizing:border-box}}body{{font:16px/1.55 system-ui,sans-serif;background:#faf9f4;color:#192d29;margin:0}}
main{{max-width:1080px;margin:auto;padding:clamp(20px,5vw,62px)}}h1,h2{{font-family:Georgia,serif;line-height:1.15}}
h1{{font-size:clamp(32px,5vw,54px);margin:.2em 0 .4em}}h2{{margin-top:2em;font-size:clamp(24px,3vw,32px)}}
header{{border-bottom:3px solid #4f6d58;padding-bottom:1em}}p{{max-width:85ch}}a{{color:#13583f}}
.scroll{{max-width:100%;overflow-x:auto}}table{{width:100%;border-collapse:collapse;font-size:.89em;font-variant-numeric:tabular-nums}}
td,th{{padding:.65em .8em;text-align:left;border-bottom:1px solid #c4cfc7}}th{{background:#e5ece3}}
tr:last-child td{{border-bottom:2px solid #8ea599}}.data{{padding-left:1.15em}}.data li{{padding:.13em 0}}
small{{color:#486054}}@media(max-width:550px){{td,th{{min-width:75px}}}}
</style></head><body><main>
<header><small>28 de noviembre de 2026 · Texas Hold’em sin límite · Seis jugadores</small>
<h1>Jev en cash de 10 y 20 BB</h1>
<p>En {total_hands} manos de prueba, incorporar Jev cambió el rendimiento en
<strong>{signed(ab['delta_bb100'])} BB/100</strong> frente al control local con la misma lectura de rivales
(IC 95 % de {interval(ab['paired_ci95_bb100'])}). {conclusion(ab['paired_ci95_bb100'], 'incorporar Jev')}</p></header>
<h2>Resultados con Jev</h2>
<p>Las ciegas fueron 5.000/10.000 COP de práctica. Cada jugador empezó cada mano con 100.000 o 200.000,
dentro del máximo de entrada de 300.000. En cada mesa hubo cuatro recreacionales de estilos distintos y un regular
selectivo. Cada versión partió de las mismas 80 manos públicas de historial por configuración.</p>
{by_depth}
<p>En {number(turns,0)} turnos del agente, el modelo cambió {changes} jugadas frente al sorteo local en el mismo estado.
Se jugaron {blocks} bloques por profundidad. {blind_note}</p>
<p>La cotización previa fue de US${estimate}. Se registraron {usage['ok']} respuestas válidas en {usage['attempts']} intentos,
{number(usage['input_tokens'],0)} tokens de entrada y {number(usage['output_tokens'],0)} de salida.
El costo conocido según el consumo y la tarifa de la prueba fue de <strong>US${number(usage['known_usd'],6)}</strong>.
{unknown_note} El techo operativo para esta ejecución se fijó en US${cap}. Los COP de la mesa son fichas simuladas.</p>
<h3>En qué turnos se gastaron los tokens</h3>{advice_table}
<p>Una jugada cambiada cuenta cuando, ante la misma situación y el mismo sorteo, el consejo hizo ejecutar otra acción.
Esta frecuencia permite elegir dónde probar una consulta adicional. El valor de la acción se mide jugando su continuación.</p>
<h2>Cuándo creer la lectura de un rival</h2>
<p>El clasificador se entrenó con {number(reads['training_hands'],0)} manos. Se evaluó por separado en
{number(reads['heldout_hands'],0)} manos de {reads['tables']} mesas nuevas. Se siguieron los mismos cinco rivales de cada
mesa en cada punto de medición. Cada fila incluye 96 regulares y 384 recreacionales simulados.</p>
{profiles}
<p>En otras {stress['paired_tables']} mesas emparejadas probamos qué ocurre cuando cada rival se aparta de su estilo en
{stress['switching_hands_per_evaluated_seat']} de {stress['hands_per_table_per_arm']} manos. Con cartas y asientos idénticos,
la lectura detectó <strong>{stable['true_regular_predictions']} de {stable['regulars']} regulares</strong> con estilo estable
y <strong>{variable['true_regular_predictions']} de {variable['regulars']}</strong> al variar el estilo.
En este último caso, {variable['false_regular_predictions']} recreacionales también recibieron la etiqueta de regular.
El porcentaje de rivales a los que acertó su estilo específico pasó de {percent(stable['exact_style_recovery_all_seats'])}
a {percent(variable['exact_style_recovery_all_seats'])}.</p>
<p>El agente observa la entrada voluntaria al bote, la subida preflop y la respuesta postflop al enfrentar una apuesta
o tener la oportunidad de apostar. Las cartas ocultas, el dinero ganado y el estilo que el simulador asignó al rival quedan
fuera del clasificador. Un perfil indica semejanza con uno de estos cinco patrones. Un jugador de otro estilo puede recibir
una etiqueta equivocada incluso después de muchas manos.</p>
<h2>¿Las lecturas mejoran las decisiones locales?</h2>
<p>Con otra semilla se repitieron {number(ablation['hands_per_arm'],0)} manos por versión. Una jugó con lecturas de los
rivales y otra sin ellas. El cambio combinado fue <strong>{signed(ablation['delta_bb100'])} BB/100</strong>
(IC 95 % de {interval(ablation['paired_ci95_bb100'])}). {conclusion(ablation['paired_ci95_bb100'], 'usar las lecturas')}</p>
{compare_reads}
<p>Los dos recorridos tomaron acciones distintas en {ablation['hands_with_actual_first_divergence']} manos
y terminaron con distinto saldo en {ablation['hands_with_different_net']}. Ambos brazos del A/B de Jev usaron el ajuste local por estilo. La mesa de práctica sigue identificando y mostrando perfiles,
y envía la lectura pública a Jev al consultarlo. Después de esta medición dejamos el ajuste automático de
las frecuencias locales como opción experimental con <code>--apply-read-adjustments</code>.</p>
<h2>Qué aportó usar todas las probabilidades de Jev</h2>
<p>Reprocesamos {distro['historical_responses_evaluated']} respuestas archivadas en {distro['matched_spots']} decisiones
seleccionadas, con dos órdenes de presentación. Cada acción recibe el 75 % de su probabilidad local y el 25 % de la que
asigna Jev. El tamaño de apuesta queda fijado por la estrategia local. Frente al método anterior, que daba todo el voto
de Jev a una sola acción, los pesos cambiaron en {dist['weights_changed_vs_top_choice']} decisiones. Con el mismo sorteo,
la jugada cambió en {dist['changed_vs_top_choice']} frente al método anterior y en {dist['changed_vs_local']} frente a la
regla local, en el orden principal.</p>
<p>Jugamos {number(continuation['rollout_hands'],0)} continuaciones sin llamadas al modelo. Cada primera acción se comparó con
la alternativa usando las mismas cartas ocultas y las mismas cartas futuras, condicionadas a la historia pública. Los
12 estados de archivo incluyen cuatro de 10 BB, cuatro de 20 BB y cuatro de 30 BB. Promediando esos estados y tres perfiles
por igual, el valor esperado de las nuevas frecuencias cambió en {signed(weights_vs_old['delta_bb'],3)} BB por decisión
frente al voto anterior (IC 95 % de {interval(weights_vs_old['paired_ci95_bb'],3)}) y en
{signed(weights_vs_control['delta_bb'],3)} frente al control local. Estos intervalos miden la variación de los repartos
simulados en esos estados concretos. La prueba de manos completas estima el efecto sobre BB/100.</p>
<h2>Una mano en la que importa quién paga</h2>
<p>Con 7♥ 6♥ en ciega grande a 20 BB, el flop fue A♥ 6♦ Q♣ y el bote era de 2,5 BB. La regla local apostaba
1 BB el {percent(example_distribution['local_family_weights']['raise'])} de las veces. Jev asignó a apostar un
{percent(variant['jev_probabilities']['raise'])} y la mezcla resultó en {percent(variant['distribution_family_weights']['raise'])}.
Simulamos {number(continuation['draws_per_spot_and_style'],0)} repartos por perfil para comparar apostar con pasar.</p>
{example_table}
<p>Para el entrenamiento con novatos, el siguiente ensayo puede medir con rivales nuevos cuándo conviene
pasar con pareja débil frente a quienes igualan a menudo. El mismo cambio
perjudicaría en este ejemplo contra el agresivo que juega muchas manos.</p>
<details><summary>Ver las seis decisiones preflop estudiadas a 10 y 20 BB</summary>
<p>Cada fila compara dos acciones manteniendo la misma posición, apuesta previa y mano del agente.
La diferencia expresa el valor esperado adicional de la opción B sobre la A, promediado entre tres estilos
de rivales simulados. Las posiciones son botón (BTN), ciega pequeña (SB) y asiento anterior al cutoff (HJ).
La letra s indica cartas del mismo palo y la o, de palos distintos.</p>{preflop}</details>
<h2>Datos y reproducción</h2><ul class="data">
<li><a href="ab.json">A/B con Jev, por profundidad y posición</a> · <a href="cotizacion-ab.json">Cotización previa</a></li>
<li><a href="lecturas.json">Lecturas y matrices de confusión</a> · <a href="ablacion-lecturas.json">Prueba con y sin lectura</a></li>
<li><a href="distribucion.json">Respuestas archivadas y sorteos</a> · <a href="continuaciones.json">Valor de las alternativas y supuestos de simulación</a></li>
<li><a href="{methods_link}">Tablas preflop por mano, posición y profundidad y fuentes del estudio anterior</a></li>
</ul></main></body></html>"""
    path = folder / "informe.html"
    path.write_text(html, encoding="utf-8")
    return path


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=DEFAULT)
    print(build(parser.parse_args().folder))
