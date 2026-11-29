"""Informe HTML autónomo de una sesión cash de práctica."""

import json
import math
import sqlite3
from argparse import ArgumentParser
from collections import Counter
from contextlib import closing
from html import escape
from pathlib import Path


def number(value, decimals=1, signed=False):
    if value is None:
        return "—"
    if value == 0:
        value = 0
    return format(value, f"{'+' if signed else ''},.{decimals}f").translate(
        str.maketrans(",.", ".,")
    )


def rate(numerator, denominator):
    if not denominator:
        return "Sin oportunidades"
    return f"{number(100 * numerator / denominator)} % ({numerator}/{denominator})"


def table(headers, rows):
    head = "".join(f'<th scope="col">{escape(str(label))}</th>' for label in headers)
    body = "".join(
        "<tr>" + "".join(f"<td>{escape(str(cell))}</td>" for cell in row) + "</tr>"
        for row in rows
    )
    return f'<div class="scroll"><table><thead><tr>{head}</tr></thead><tbody>{body}</tbody></table></div>'


def metric(label, value, detail=""):
    return (f'<div class="metric"><span>{escape(label)}</span><strong>{escape(value)}</strong>'
            f'<small>{escape(detail)}</small></div>')


def trajectory(points, reloads):
    """The two lines are drawn from the same BB scale and hand-end snapshots."""
    width, height = 940, 282
    left, right, top, bottom = 65, 18, 13, 38
    plot_w, plot_h = width - left - right, height - top - bottom
    start, end = points[0][0], points[-1][0]
    all_values = [v for _, balance, net in points for v in (balance, net)]
    low, high = min(0, min(all_values)), max(0, max(all_values))
    grid_step = max(1, (high - low) / 4)
    magnitude = 10 ** math.floor(math.log10(grid_step))
    step = next(mult for mult in (1, 2, 5, 10) if magnitude * mult >= grid_step) * magnitude
    floor = math.floor(low / step) * step
    ceiling = max(floor + step, math.ceil(high / step) * step)
    x = lambda n: left + (n - start) * plot_w / max(1, end - start)
    y = lambda value: top + (ceiling - value) * plot_h / (ceiling - floor)

    grid = []
    for i in range(round((ceiling - floor) / step) + 1):
        value = floor + i * step
        label = number(value, 0 if step >= 1 else 1)
        grid.append(f'<path class="grid" d="M{left} {y(value):.1f}h{plot_w}"/>'
                    f'<text x="{left - 8}" y="{y(value) + 4:.1f}" text-anchor="end">{label}</text>')
    for hand in sorted({round(start + (end - start) * i/5) for i in range(6)}):
        grid.append(f'<text x="{x(hand):.1f}" y="{height-16}" text-anchor="middle">{hand}</text>')
    series = []
    for column, cls in ((1, "stack-line"), (2, "net-line")):
        coords = " ".join(f"{x(row[0]):.1f},{y(row[column]):.1f}" for row in points)
        series.append(f'<polyline class="{cls}" points="{coords}"/>')
    markers = [f'<circle cx="{x(h):.1f}" cy="{height-bottom+2}" r="3.4"><title>'
               f'Recarga en la mano {h}</title></circle>' for h in reloads]
    return (f'<svg viewBox="0 0 {width} {height}" role="img" '
            'aria-labelledby="chart-title chart-desc"><title id="chart-title">'
            'Stack de mesa y resultado acumulado por mano, en ciegas grandes</title>'
            '<desc id="chart-desc">El eje horizontal muestra las manos jugadas. '
            'Los puntos indican las manos con recarga. Los valores por mano aparecen en el detalle.</desc>'
            + "".join(grid + series + markers) + "</svg>")


STYLE = """
:root{color-scheme:light;--ink:#192c28;--muted:#435952;--line:#cedbd3;--green:#096753;--blue:#2a598f;--amber:#a65014}
*{box-sizing:border-box}body{background:#fafbf7;color:var(--ink);font:16px/1.5 -apple-system,BlinkMacSystemFont,Arial,sans-serif;margin:0}
main{max-width:1100px;margin:auto;padding:clamp(20px,4vw,52px)}h1,h2,h3{line-height:1.15;letter-spacing:-.025em}
h1{font-size:clamp(1.9rem,5vw,3.35rem);margin:.35em 0}h2{margin:0 0 .65em;font-size:clamp(1.35rem,2.7vw,1.9rem)}
h3{font-size:1.1rem}.intro{max-width:80ch;font-size:1.06rem}.metrics{display:grid;grid-template-columns:repeat(auto-fit,minmax(165px,1fr));gap:10px;margin:24px 0}
.metric{padding:14px 16px;border:1px solid var(--line);background:#fff;border-radius:8px}.metric span,.metric small{color:var(--muted);display:block}.metric strong{display:block;font-size:1.6rem;line-height:1.5}
section{margin:26px 0 0;border-top:1px solid var(--line);padding-top:24px}p{max-width:85ch}.note,caption,figcaption{font-size:.9rem;color:var(--muted)}
.scroll{max-width:100%;overflow:auto;margin:12px 0}table{width:100%;border-collapse:collapse;background:#fff;font-size:.91rem;font-variant-numeric:tabular-nums}
th,td{text-align:right;vertical-align:middle;border-bottom:1px solid var(--line);padding:9px 10px;white-space:nowrap}th{font-weight:650;background:#edf3ec}th:first-child,td:first-child{text-align:left}
figure{margin:0}svg{display:block;width:100%;height:auto;background:white;border:1px solid var(--line);border-radius:8px}
svg text{fill:var(--muted);font-size:13px}svg .grid{stroke:#dce5dd;stroke-width:1;fill:none}polyline{fill:none;stroke-width:2;stroke-linejoin:round;stroke-linecap:round;vector-effect:non-scaling-stroke}
.stack-line{stroke:var(--green)}.net-line{stroke:var(--blue);stroke-dasharray:6 4}circle{fill:var(--amber)}
.legend{display:flex;gap:18px;flex-wrap:wrap;font-size:.92rem;margin:10px 0}.legend span::before{content:"";display:inline-block;width:19px;border:2px solid var(--green);margin-right:6px;vertical-align:middle}
.legend .net::before{border:0;border-top:3px dashed var(--blue)}.legend .reload::before{width:8px;height:8px;border:0;background:var(--amber);border-radius:50%}
details{margin:1rem 0}summary{font-weight:650;cursor:pointer}a{color:#135a87}a:focus-visible,summary:focus-visible{outline:2px solid var(--blue);outline-offset:3px}
.hand-examples{display:grid;grid-template-columns:repeat(auto-fit,minmax(min(240px,100%),1fr));gap:14px}
.hand-examples article{background:white;border-top:3px solid var(--green);padding:12px 16px}
.hand-examples article h3{margin:.25rem 0 .6rem}.hand-examples article p{margin:.5rem 0}.hole{font-size:1.15rem;font-weight:650}
@media print{main{padding:0}section{break-inside:avoid}.scroll{overflow:visible}details:not([open]){display:none}}
"""


DEPTH_LABELS = ("Hasta 5 BB", "Más de 5 a 10 BB", "Más de 10 a 20 BB", "Más de 20 BB")
STREETS = {"preflop": "Preflop", "flop": "Flop", "turn": "Turn", "river": "River"}
STYLES = {"jev": "Jev", "tight_aggressive": "Selectivo y agresivo",
          "loose_passive": "Amplio y pasivo", "loose_aggressive": "Amplio y agresivo"}


def depth_band(chips, bb):
    return sum(chips > cap * bb for cap in (5, 10, 20))


def record_turn(counts, action):
    counts["turns"] += 1
    counts["opportunities"] += bool(action["can_raise"])
    counts["raises"] += action["chosen"].startswith("raise_to_")
    if action["chosen"] in ("call", "check", "fold"):
        counts[action["chosen"]] += 1
    counts["allin"] += bool(action["allin"])
    counts["paid"] += action["paid"]


def session_data(config, hands):
    hero, bb, n = config["hero"], config["big_blind"], config["seats"]
    initial = list(config["opening_stacks"])
    closing = initial.copy()
    deposits, reload_counts = [0] * n, [0] * n
    vpip, pfr = [0] * n, [0] * n
    depths = [Counter() for _ in DEPTH_LABELS]
    streets = {key: Counter() for key in STREETS}
    totals = Counter()
    points, reloads = [(0, initial[hero]/bb, 0.0)], []
    peak_net = drawdown = 0
    hand_rows = []
    for hand in hands:
        h = hand["hand"]
        opening, ending, rebuys = hand["opening"], hand["closing"], hand["rebuys"]
        if [v + r for v, r in zip(closing, rebuys)] != opening:
            raise ValueError(f"El saldo de apertura no concilia en la mano {h}")
        if ending[hero] - opening[hero] != hand["net"] or sum(opening) - sum(ending) != hand["rake"]:
            raise ValueError(f"El resultado o la comisión no concilian en la mano {h}")
        closing = ending
        for i in range(n):
            deposits[i] += rebuys[i]
            reload_counts[i] += rebuys[i] > 0
        if rebuys[hero]:
            reloads.append(h)
        totals["net"] += hand["net"]
        totals["rake"] += hand["rake"]
        totals["showdown"] += bool(hand["hero_showdown"])
        totals["payout"] += hand["hero_payout"] > 0
        totals["busts"] += ending[hero] == 0 and opening[hero] > 0
        group = depths[depth_band(opening[hero], bb)]
        group["hands"] += 1
        group["net"] += hand["net"]
        peak_net = max(peak_net, totals["net"])
        drawdown = max(drawdown, peak_net - totals["net"])
        points.append((h, ending[hero]/bb, totals["net"]/bb))
        moves = []
        entered, raised = set(), set()
        for action in hand["actions"]:
            if action["street"] == "preflop":
                if action["chosen"].startswith("raise_to_"):
                    raised.add(action["seat"])
                    entered.add(action["seat"])
                elif action["chosen"] == "call":
                    entered.add(action["seat"])
            if action["seat"] != hero:
                continue
            moves.append(action)
            record_turn(totals, action)
            record_turn(depths[depth_band(action["stack"], bb)], action)
            record_turn(streets[action["street"]], action)
        for seat in entered:
            vpip[seat] += 1
        for seat in raised:
            pfr[seat] += 1
        last = moves[-1] if moves else None
        hand_rows.append((
            h, " ".join(hand["hero_cards"]), " ".join(hand["board"]) or "—",
            number(opening[hero]/bb), number(rebuys[hero]/bb), number(hand["net"]/bb, 2, True),
            number(ending[hero]/bb), number(hand["rake"]/bb, 2), action_label(last, bb) if last else "Sin turno",
        ))
    return dict(closing=closing, deposits=deposits, reload_counts=reload_counts, totals=totals,
                depths=depths, streets=streets, reloads=reloads, points=points,
                drawdown=drawdown, hand_rows=hand_rows, vpip=vpip, pfr=pfr)


def action_label(action, bb):
    chosen = action["chosen"]
    if chosen.startswith("raise_to_"):
        return "Apostó o subió a " + number(int(chosen.removeprefix("raise_to_"))/bb, 2) + " BB"
    return {"fold": "Se retiró", "call": "Igualó", "check": "Pasó"}.get(chosen, chosen)


def comparison_section(directory, config, hands, turns):
    path = directory / "decisiones-comparadas.json"
    if not path.exists():
        return ""
    report = json.loads(path.read_text(encoding="utf-8"))
    totals = report["totals"]
    if report["hands"] != hands or totals["turns"] != turns or report["hero"] != config["hero"]:
        return ""
    shoves = report["facing_allin"]["facing_price_setting_shove"]
    bb = config["big_blind"]
    suits = {"c":"♣", "d":"♦", "h":"♥", "s":"♠"}

    def cards(values):
        return escape(" ".join(c[:-1] + suits.get(c[-1], c[-1]) for c in values) or "Sin comunitarias")

    examples = []
    for item in report["examples"]:
        raiser = item.get("last_aggressor")
        pressure = ""
        if item["flags"]["facing_price_setting_shove"] and raiser:
            pressure = f' El asiento {int(raiser["seat"])+1} había apostado todas sus fichas.'
        odds = item["call_pot_odds"]
        price = (f'La igualada exigía {number(100*odds,1)} % de equity sobre el bote neto.'
                 if item["call_cop"] and odds is not None else "Jev podía pasar gratis.")
        if item["call_cop"] and odds is None:
            price = "El bote neto no cubría ninguna parte del pago."
        resolve = lambda label: escape(action_label({"chosen": item[label]}, bb))
        examples.append(
            f'<article><h3>Mano {int(item["hand"])} · {escape(STREETS[item["street"]])}</h3>'
            f'<p class="hole">{cards(item["hero_cards"])} · {cards(item["board"])}</p>'
            f'<p>Stack {number(item["stack_cop"]/bb,2)} BB. Bote {number(item["pot_cop"]/bb,2)} BB. '
            f'Costo de igualar {number(item["call_cop"]/bb,2)} BB.{pressure}</p>'
            f'<p><strong>Jev</strong> · {resolve("jev")}.<br><strong>Reglas</strong> · {resolve("rules")}.</p>'
            f'<p class="note">{price} Equity estimada frente a manos aleatorias en los botes elegibles '
            f'{number(100*item["eligible_equity"],1)} %.</p></article>'
        )
    if shoves["turns"]:
        reaction = (f'En {shoves["distinct_hands"]} manos, la última apuesta o subida de un rival fue all-in '
                    f'y seguía fijando el precio para Jev. En esas {shoves["turns"]} decisiones, '
                    f'Jev igualó {shoves["jev_calls"]} veces, se retiró {shoves["jev_folds"]} y resubió '
                    f'{shoves["jev_raises"]}. En {shoves["jev_allin_calls"]} de las igualadas puso todo su stack.')
    else:
        reaction = "Jev no afrontó ninguna decisión cuyo precio lo fijara una apuesta all-in de un rival."
    return (f'<section><h2>Qué eligió Jev al enfrentarse a un all-in</h2><p>{reaction}</p>'
            f'<p>En el conjunto de la sesión, Jev y las reglas coincidieron en {totals["agree"]} de '
            f'{turns} turnos al evaluar el mismo estado. Jev apostó o subió {totals["jev_raises"]} veces. '
            f'Las reglas lo habrían hecho {totals["rules_raises"]} veces.</p>'
            f'<div class="hand-examples">{"".join(examples)}</div>'
            '<p class="note">Cada ejemplo muestra las cartas y el precio disponibles al decidir. La equity '
            'pondera los posibles repartos del bote contra manos aleatorias.</p>'
            '<a href="decisiones-comparadas.json">Ver decisiones comparadas y sus definiciones</a></section>')


def control_section(control, hands, net, bb, raises, opportunities, rebuys):
    if not control:
        return ""
    rows = [
        ["Jev", hands, number(net, 0, True), number(100*net/(bb*hands), 2, True) if hands else "—",
         rebuys, rate(raises, opportunities)],
        ["Reglas", control["hands"], number(control["net_cop"], 0, True),
         number(control["bb100"], 2, True), control["rebuys"], rate(control["raises"], control["opportunities"])],
    ]
    return (f'<section><h2>Recorrido de control con reglas</h2>'
            f'{table(("Política", "Manos", "Resultado (COP)", "BB/100", "Recargas", "Apostó o subió"), rows)}'
            '<p class="note">El control usó las mismas barajas, los mismos asientos y perfiles rivales. '
            'Las decisiones de cada política cambian los stacks y los turnos que alcanza después. '
            'La diferencia describe estas dos trayectorias de juego.</p></section>')


def write_report(directory, config, hands, usage):
    directory = Path(directory)
    data = session_data(config, hands)
    h, bb, count = config["hero"], config["big_blind"], len(hands)
    totals = data["totals"]
    initial = config["opening_stacks"][h]
    final = data["closing"][h]
    added = data["deposits"][h]
    cash_in = initial + added
    net = totals["net"]
    bb100 = 100 * net / (bb * count) if count else None
    opportunity = rate(totals["raises"], totals["opportunities"])
    reload_count = data["reload_counts"][h]
    target_hands = config["hands"]
    if count > target_hands:
        raise ValueError("Hay más manos terminadas que las configuradas")
    title = f"Sesión cash de Jev · {count} manos"
    overview = (f'Jev terminó con {number(final, 0)} COP en la mesa tras aportar '
                f'{number(cash_in, 0)} COP en fichas de práctica. El resultado de juego fue '
                f'<strong>{number(net, 0, True)} COP</strong>.')
    if count < target_hands:
        overview += f' El informe contiene {count} de las {target_hands} manos previstas.'
    cards = "".join((
        metric("Resultado neto", number(net/bb, 2, True) + " BB", number(bb100, 2, True) + " BB por 100 manos"),
        metric("Recargas de Jev", str(reload_count), number(added, 0) + " COP añadidos"),
        metric("Apuestas y subidas", number(totals["raises"], 0),
               f'{totals["opportunities"]} oportunidades'),
        metric("Costo conocido de Jev", "US$ " + number(usage["known_usd"], 4),
               f'{number(usage["calls"], 0)} llamadas'),
    ))
    hero_balance = table(("Concepto", "COP de práctica", "BB"), [
        ["Entrada inicial", number(initial,0), number(initial/bb,2)],
        ["Recargas", number(added,0), number(added/bb,2)],
        ["Total aportado · saldo de equilibrio", number(cash_in,0), number(cash_in/bb,2)],
        ["Stack final sobre la mesa", number(final,0), number(final/bb,2)],
        ["Resultado final menos aportes", number(net,0,True), number(net/bb,2,True)],
    ])
    seat_rows = []
    for seat, start in enumerate(config["opening_stacks"]):
        end = data["closing"][seat]
        extra = data["deposits"][seat]
        seat_rows.append((f'{seat+1} · {"Jev" if seat == h else "Rival"}', STYLES.get(config["styles"][seat], config["styles"][seat]),
                          number(start,0), data["reload_counts"][seat], number(extra,0), number(end,0),
                          number(end-start-extra,0,True), rate(data["vpip"][seat], count),
                          rate(data["pfr"][seat], count)))
    seats_table = table(("Asiento", "Perfil", "Entrada (COP)", "Recargas", "Recargado (COP)",
                         "Stack final (COP)", "Resultado (COP)", "VPIP", "PFR"), seat_rows)
    depth_rows = []
    for label, group in zip(DEPTH_LABELS, data["depths"]):
        depth_rows.append([label, group["hands"], number(group["net"]/bb, 2, True) if group["hands"] else "—",
                           group["turns"], rate(group["raises"], group["opportunities"]), group["allin"]])
    depth_table = table(("Stack de Jev", "Manos al abrir", "Resultado de esas manos (BB)",
                         "Turnos al actuar", "Apostó o subió", "All-ins voluntarios"), depth_rows)
    street_table = table(("Calle", "Turnos", "Apostó o subió", "Igualó", "Pasó", "Se retiró"),
                         ((STREETS[k], g["turns"], rate(g["raises"], g["opportunities"]),
                           g["call"],g["check"],g["fold"]) for k,g in data["streets"].items()))
    details = table(("Mano", "Cartas de Jev", "Comunitarias", "Inicio (BB)", "Recarga (BB)", "Neto (BB)",
                     "Cierre (BB)", "Rake mesa (BB)", "Última acción de Jev"), data["hand_rows"])
    graph = trajectory(data["points"], data["reloads"])
    short_groups = data["depths"][:2]
    short_hands = sum(g["hands"] for g in short_groups)
    short_raise = sum(g["raises"] for g in short_groups)
    short_opp = sum(g["opportunities"] for g in short_groups)
    short_text = (f'Jev comenzó {short_hands} manos con 10 BB o menos. Cuando tenía ese stack justo '
                  f'antes de actuar, pudo apostar o subir en {short_opp} turnos y lo hizo en {short_raise}.')
    paid = usage["committed_usd"]
    unknown = usage["unknown_usage"]
    budget = (f'Se registraron {number(usage["input_tokens"],0)} tokens de entrada y '
              f'{number(usage["output_tokens"],0)} de salida. El costo conocido fue de '
              f'US$ {number(usage["known_usd"],5)}. El importe contabilizado contra el presupuesto '
              f'fue US$ {number(paid,5)} sobre un tope de US$ {number(usage["max_usd"],2)}.')
    if unknown:
        budget += f' Quedaron {unknown} llamadas sin medición de consumo.'
    if "successes" in usage:
        budget += f' Se recibieron {number(usage["successes"],0)} respuestas válidas.'
    if count:
        extrema = [p[1] for p in data["points"][1:]]
        graph_note = (f'Stack mínimo al cierre {number(min(extrema),2)} BB y máximo {number(max(extrema),2)} BB. '
                      f'La mayor caída del resultado acumulado desde un máximo previo fue '
                      f'{number(data["drawdown"]/bb,2)} BB.')
    else:
        graph_note = "El gráfico muestra la entrada inicial."
    reload_note = (f'Jev acabó {totals["busts"]} manos sin fichas. Cada recarga ocurre al abrir la '
                   'siguiente mano y vuelve a financiar el asiento.')
    check = control_section(config.get("control"), count, net, bb, totals["raises"], totals["opportunities"], reload_count)
    comparison = comparison_section(directory, config, count, totals["turns"])
    fee_pct = config["rake_bps"] / 100
    page = f"""<!doctype html><html lang="es"><head><meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>{escape(title)}</title><style>{STYLE}</style></head>
<body><main><header><h1>{escape(title)}</h1><p class="intro">{overview}</p>
<p class="note">{config['seats']} jugadores. Ciegas de {number(config['small_blind'],0)} y {number(bb,0)} COP.
Compra máxima de {number(config['max_buy_in'],0)} COP por entrada. Semilla {int(config['seed'])}.
Fichas simuladas y costos de inferencia separados en USD.</p></header>
<div class="metrics">{cards}</div>
<section><h2>Trayectoria del stack</h2><figure>{graph}<figcaption>
<div class="legend"><span>Stack en mesa (BB)</span><span class="net">Resultado acumulado (BB)</span><span class="reload">Recarga</span></div>
Cada punto de la trayectoria corresponde al cierre de una mano. La mano 0 muestra el saldo inicial. {graph_note}</figcaption></figure></section>
<section><h2>Entradas, recargas y resultado</h2>{hero_balance}<p>{reload_note}
Jev cobró parte del bote en {totals['payout']} manos y llegó a la comparación de cartas en {totals['showdown']}.</p>
<h3>Saldos y participación de la mesa</h3>{seats_table}<p class="note">VPIP mide la proporción de manos en que
el asiento igualó o subió voluntariamente antes del flop. PFR mide las manos en que subió al menos una vez antes del flop.
Cada mano cuenta una vez por jugador y por indicador. Las ciegas obligatorias por sí solas nunca suman.</p>
<p class="note">La comisión del simulador fue de
{number(fee_pct,2)} % del bote disputado, con tope de {number(config['rake_cap'],0)} COP por mano que llegó al flop.
La mesa pagó {number(totals['rake'],0)} COP de rake en total. La suma de los resultados de los asientos
ya incorpora esta comisión.</p></section>
<section><h2>Decisiones con stack corto</h2><p>{short_text}</p>{depth_table}
<p class="note">La mano y su resultado se asignan al stack antes de poner las ciegas. Cada turno se clasifica
por las fichas que le quedaban a Jev justo antes de actuar. La tasa de agresión divide las apuestas y subidas
por los turnos en que el reglamento le permitió abrir o subir. Las veces que sólo podía igualar o retirarse
quedan fuera del denominador. Los all-ins voluntarios incluyen las igualadas con todo el stack.</p>
<h3>Decisiones por calle</h3>{street_table}
<p>En conjunto, Jev apostó o subió en {opportunity}. Las frecuencias y los saldos corresponden a una
sesión con stacks que se arrastran de una mano a otra.</p></section>
{comparison}{check}<section><h2>Consumo de Jev</h2><p>{budget}</p></section>
<section><p><a href="manos.csv" download>Descargar las manos en CSV</a></p>
<details><summary>Detalle de las {count} manos</summary>{details}</details></section>
</main></body></html>"""
    directory.mkdir(parents=True, exist_ok=True)
    dest = directory / "informe.html"
    dest.write_text(page, encoding="utf-8")
    return dest


def regenerate(directory):
    """Regenerate a closed session using local files and a read-only snapshot."""
    directory = Path(directory).resolve()
    result = json.loads((directory / "resultado.json").read_text(encoding="utf-8"))
    cfg = result["config"]
    session = f"cash/{directory.name}/jev"
    source = (directory / "sesion.sqlite3").as_uri() + "?mode=ro"
    with closing(sqlite3.connect(source, uri=True)) as db:
        db.execute("BEGIN")
        closing_rows = db.execute("SELECT payload FROM events WHERE session_id=? AND kind='cash_result'",
                                  (session,)).fetchall()
        if len(closing_rows) != 1 or json.loads(closing_rows[0][0]) != result:
            raise ValueError("El cierre de la sesión y resultado.json deben coincidir.")
        logged = db.execute("SELECT hand,payload FROM events WHERE session_id=? AND kind='cash_hand' ORDER BY hand",
                            (session,)).fetchall()
    hands = [json.loads(body) for _, body in logged]
    expected = list(range(1, cfg["hands"] + 1))
    if ([index for index, _ in logged] != expected or [h["hand"] for h in hands] != expected
            or result["result"]["hands"] != len(hands)):
        raise ValueError("La sesión debe contener todas las manos consecutivas antes de regenerar el informe.")
    return write_report(directory, {**cfg, "control": result.get("control")}, hands, result["usage"])


if __name__ == "__main__":
    parser = ArgumentParser(description="Regenerar el informe de una sesión cash cerrada a partir de sus archivos locales.")
    parser.add_argument("directory", type=Path, help="Directorio de la sesión")
    try:
        print(regenerate(parser.parse_args().directory))
    except (OSError, ValueError, sqlite3.Error, KeyError) as error:
        parser.exit(1, str(error) + "\n")
