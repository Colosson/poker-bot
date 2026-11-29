"""Build the offline Spanish study report, including any completed result files."""

import argparse
import json
from html import escape
from pathlib import Path

from cash_strategy.short_stack import opening_frequency, open_plan, tempered
from table.engine import Game


ROOT = Path(__file__).resolve().parents[1]
DEFAULT = ROOT / "runs" / "estudio-short-stack-20261128"
DEPTHS = (10, 15, 20, 30)
POSITIONS = ("UTG", "HJ", "CO", "BTN", "SB")
RANKS = "AKQJT98765432"
TEMPERATURE = .35
BB = 10_000


def number(value, digits=1, signed=False):
    if value is None:
        return "—"
    formatted = format(value, f"{'+' if signed else ''},.{digits}f")
    return formatted.translate(str.maketrans(".,", ",."))


def table(headers, rows):
    head = "".join(f'<th scope="col">{escape(str(h))}</th>' for h in headers)
    body = "".join("<tr>" + "".join(f"<td>{escape(str(cell))}</td>" for cell in row) + "</tr>" for row in rows)
    return '<div class="scroll"><table><thead><tr>' + head + '</tr></thead><tbody>' + body + "</tbody></table></div>"


def load_result(path):
    return json.loads(path.read_text(encoding="utf-8")) if path.exists() else None


def range_data():
    classes = [(rank + rank if i == j else rank + other + "s" if i < j else other + rank + "o")
               for i, rank in enumerate(RANKS) for j, other in enumerate(RANKS)]
    combos = [6 if len(h) == 2 else 4 if h.endswith("s") else 12 for h in classes]
    assert sum(combos) == 1326
    profiles = {}
    for depth in DEPTHS:
        profiles[depth] = {}
        for pos in POSITIONS:
            probs = []
            for hand in classes:
                p = opening_frequency(hand, pos, depth, limpers=0)
                probs.append(tempered({"raise": p, "passive": 1-p}, TEMPERATURE).get("raise", 0))
            rate = sum(p * count for p, count in zip(probs, combos)) / sum(combos)
            profiles[depth][pos] = {"cells": [round(100*p, 4) for p in probs], "pct": round(100*rate, 4)}
    return {"classes": classes, "combos": combos, "profiles": profiles}


def size_examples():
    rows = []
    for depth in DEPTHS:
        game = Game(6, 5119, small_blind=BB//2, big_blind=BB, buy_in_bb=depth, rake_bps=500, rake_cap_bb=3)
        while game.actor != game.button:
            game.act("fold")
        view = game.view(observer=game.actor)
        raises = [a for a in view["legal"] if a["id"].startswith("raise_to_")]
        menu = " / ".join(number(a["amount"], 0) for a in raises)
        amounts = []
        for hand in ("AA", "77"):
            _, target = open_plan(hand, {"position": "BTN", "bb": BB}, view, depth, 0, raises, "fold")
            amounts.append(number(next(a["amount"] for a in raises if a["id"] == target), 0))
        rows.append([f"{depth} BB", number(depth*BB, 0), menu, *amounts, number((depth-2.5)/5.5, 2)])
    return table(["Stack efectivo", "Entrada (COP)", "Subidas del menú (COP)", "AA abre a", "77 abre a¹", "SPR²"], rows)


def verdict(ci):
    low, high = ci
    if low > 0:
        return "Mejora en esta prueba"
    if high < 0:
        return "Retroceso en esta prueba"
    return "Diferencia incierta"


def interval(bounds):
    return f"[{number(bounds[0], 2, True)}; {number(bounds[1], 2, True)}]"


def eval_section(data):
    if not data:
        return '<p class="notice">La evaluación local aún no ha publicado su archivo de resultados.</p>'
    rows, aggression = [], []
    for depth in data["depths"]:
        control, candidate = depth["control"], depth["candidate"]
        ci = depth["paired_95pct_ci_bb100"]
        rows.append([f'{depth["depth_bb"]} BB', number(depth["hands_per_policy"], 0),
                     number(control["net_bb100"], 2, True), number(candidate["net_bb100"], 2, True),
                     number(depth["delta_bb100"], 2, True), interval(ci), verdict(ci)])
        for title, result in [("Base", control), ("Estudiada", candidate)]:
            aggression.append([f'{depth["depth_bb"]} BB', title, number(result["vpip_pct"])+" %",
                number(result["pfr_pct"])+" %", f'{result["raises"]} / {result["raise_opportunities"]}',
                number(result["raise_pct"])+" %", result["allin_raises"], result["allin_calls"]])
    pooled = data["pooled_equal_depths"]
    verdict_text = verdict(pooled["paired_95pct_ci_bb100"])
    totals = table(["Prof.", "Manos por política", "Base BB/100", "Estudiada BB/100", "Diferencia", "IC 95 %", "Lectura"], rows)
    rates = table(["Prof.", "Política", "VPIP", "PFR", "Subidas / oportunidades", "Frecuencia", "All-in subiendo", "All-in pagando"], aggression)
    tested_depths = ", ".join(str(d["depth_bb"]) for d in data["depths"])
    return f'''<div class="finding"><strong>{verdict_text}</strong> · Diferencia conjunta
       {number(pooled["delta_bb100"], 2, True)} BB/100, IC 95 % {interval(pooled["paired_95pct_ci_bb100"])}.</div>
       <p>Se jugaron {number(data["hands_across_policies"], 0)} manos simuladas entre ambas políticas,
       con {number(data["blocks_per_depth"], 0)} repartos independientes que se repitieron en las seis posiciones y a {tested_depths} BB.
       Cada mano empieza con stacks iguales. Cada brazo enfrenta los mismos cinco rivales simulados de tres estilos.
       Cada profundidad pesa lo mismo en la estimación conjunta. Se comparan dos políticas locales, con {data["inference_calls"]} consultas a Jev.</p>
       {totals}<p class="note">Diferencia = resultado neto de la política estudiada menos el de las reglas base. Cada intervalo se obtiene
       mediante 1.000 remuestreos de repartos completos y conserva el emparejamiento de cartas y asientos. Los intervalos por
       profundidad son individuales. El signo del resultado absoluto de la política estudiada figura en su propia columna.</p>
       <details><summary>Participación y agresión observadas</summary>{rates}<p class="note">VPIP cuenta manos con inversión voluntaria preflop.
       PFR cuenta manos con alguna subida preflop. Las oportunidades de subir incluyen apuestas postflop.
       Una mano puede contener varias oportunidades.</p></details>
       <p><a href="evaluacion.json">Resultados, semillas, perfiles y contadores por posición</a></p>'''


def jev_section(data):
    if not data or not data.get("live"):
        return '<p class="notice">La muestra remota aún no ha publicado resultados verificados.</p>'
    rows = []
    labels = {"fold": "Retirarse", "check": "Pasar", "call": "Igualar", "raise": "Subir"}
    scenarios = {"unopened": "Primera apertura", "limped": "Con limper", "facing_open": "Frente a apertura",
                 "postflop": "Postflop", "temperature_zero": "Control T = 0"}
    for case in data.get("cases", []):
        valid = [r for r in case.get("results", []) if r.get("provider_used")]
        if not valid:
            continue
        valid.sort(key=lambda r:r.get("reversed", False))
        show = lambda key: " / ".join(labels.get(r.get(key), r.get(key) or "—") for r in valid)
        rows.append([f'{case["depth_bb"]} BB', scenarios.get(case["scenario"], case["scenario"]), case["position"],
                     " ".join(case["hero_cards"]), number(case["pot_bb"], 2), show("raw_jev_family"), show("chosen_family")])
    cases_table = table(["Prof.", "Situación", "Posición", "Cartas", "Bote (BB)", "Jev A / B", "Híbrido A / B"], rows)
    return f'''<p><strong>{number(data["valid_remote"], 0)} respuestas válidas de {number(data["attempts"], 0)} intentos.</strong>
        Se buscó el primer estado mixto por profundidad y situación antes de consultar. Se invirtió el orden de las opciones
        y se mantuvo la semilla de selección en cada pareja. El archivo contiene {data["complete_pairs"]} parejas completas
        y {data["local_controls"]} estados de control locales.</p>
        <div class="metricrow"><div><b>{data["order_changed_raw"]} / {data["complete_pairs"]}</b>cambios en la opción de Jev por orden</div>
        <div><b>{data["order_changed_executed"]} / {data["complete_pairs"]}</b>cambios en la acción híbrida por orden</div>
        <div><b>{number(data["known_cost_usd"], 9)} USD</b>costo conocido</div></div>
        <p>El resultado híbrido difirió de la acción local en {data["local_vs_executed_differences"]} de {data["valid_remote"]} respuestas.
        Se contabilizaron {number(data["input_tokens"], 0)} tokens de entrada, {number(data["output_tokens"], 0)} de salida
        y {data["unknown_usage"]} intentos con uso desconocido. La estimación máxima comprometida fue
        de {number(data["committed_upper_usd"], 9)} USD. Este diseño mide coincidencia y sensibilidad de orden.
        Una estimación de fichas ganadas por el híbrido requiere jugar manos completas con ese brazo.</p>
        <details><summary>Estados comparados y decisiones A / B</summary>{cases_table}
        <p class="note">A usa el orden inicial y B el inverso. La columna híbrida muestra la acción sorteada con el tamaño local.
        Las cartas usan s = picas, h = corazones, d = diamantes y c = tréboles.</p></details>
        <p><a href="muestra-jev.json">Muestra completa y uso por solicitud</a></p>'''


def shared_draw_section(audit):
    if not audit:
        return ""
    changes = []
    for row in audit["rows"]:
        variant = next((v for v in row["variants"] if not v["reversed"] and v["changed"]), None)
        if variant:
            labels = {"raise": "subir", "check": "pasar", "call": "igualar", "fold": "abandonar"}
            changes.append(f'{escape(row["hand_class"])} desde {escape(row["position"])} a {row["depth_bb"]} BB '
                           f'pasó de {labels[row["local_family_on_shared_draw"]]} a {labels[variant["hybrid_family"]]}.')
    example = " ".join(changes[:2])
    return f'''<h3>¿Qué cambió al aplicar el peso de Jev?</h3><p>La auditoría reutilizó el mismo número aleatorio
        para sortear primero con los pesos locales y después con los pesos híbridos. Aislando esa diferencia,
        la acción cambió en <strong>{audit["changed_spots_primary"]} de {audit["matched_spots"]} estados</strong>
        con el orden original y en {audit["changed_spots_reversed"]} con el inverso. {example}
        Se hicieron {audit["provider_calls_during_audit"]} llamadas adicionales.
        <a href="control-misma-extraccion.json">Auditoría por estado</a></p>'''


def replay_section(data):
    if not data:
        return ""
    totals = data["totals"]
    examples = []
    suits = {"s": "♠", "c": "♣", "h": "♥", "d": "♦"}
    def action(raw):
        if raw.startswith("raise_to_"):
            return "Subir a "+number(int(raw.rsplit("_", 1)[1]), 0)
        return {"fold": "Abandonar", "call": "Igualar", "check": "Pasar"}[raw]
    for row in data["examples"]:
        cards = " ".join(c[0]+suits[c[1]] for c in row["hero_cards"])
        examples.append([row["hand"], row["position"], cards, number(row["effective_bb"], 2), number(row["pot_cop"], 0),
                         action(row["historical_jev"]), action(row["sampled_plan"])])
    return f'''<h3>Las decisiones de la sesión anterior en COP</h3><p>Se reconstruyeron {data["historical_hands"]}
        manos y se ofrecieron a la política estudiada los mismos {totals["turns"]} turnos observados.
        Ante {totals["raise_opportunities"]} oportunidades de subir, Jev había subido {totals["historical_jev_raises"]} veces.
        La política estudiada propuso subir {totals["sampled_plan_raises"]} veces, {totals["pure_raise_turns"]} de manera
        determinista y {totals["sampled_raises_from_mixes"]} por sorteo. Cada mano siguió las acciones históricas para
        recuperar fielmente el turno siguiente. La repetición permite comparar decisiones individuales. Para medir las
        fichas ganadas por jugar otra línea se usa el ensayo de repartos emparejados de arriba.</p>
        {table(["Mano","Pos.","Cartas","Stack (BB)","Bote (COP)","Acción original","Propuesta (COP)"], examples)}
        <p><a href="replay-cop.json">Repetición completa de la sesión en COP</a></p>'''


STYLE = """
:root{--ink:#132f2a;--paper:#f7f4ec;--tint:#e6ece2;--green:#174f46;--line:#cfcec0;--amber:#a2622b}
*{box-sizing:border-box}html{scroll-behavior:smooth}body{margin:0;color:var(--ink);background:var(--paper);font:16px/1.55 Inter,-apple-system,BlinkMacSystemFont,"Segoe UI",sans-serif}
main,header>div,nav>div{max-width:1060px;margin:auto;padding:0 28px}header{background:#143d35;color:#f8f2df;border-bottom:5px solid #be925c;padding:38px 0 32px}
h1,h2{font-family:"Iowan Old Style","Palatino Linotype",Georgia,serif;font-weight:500;line-height:1.12;letter-spacing:-.035em}
h1{font-size:clamp(36px,6vw,64px);margin:4px 0 14px}header p{color:#d4e1d4;margin:0;max-width:74ch}header small{letter-spacing:.12em;text-transform:uppercase;color:#eed3a1}
nav{border-bottom:1px solid var(--line);background:#efeee3}nav>div{display:flex;gap:18px;align-items:center;overflow:auto}nav a{white-space:nowrap;padding:12px 0;color:var(--ink);font-size:.87rem}
section{padding:26px 0 27px;border-bottom:1px solid var(--line)}h2{font-size:clamp(28px,4vw,40px);margin:.15em 0 .35em}h3{font-size:1.03rem;margin:1.2em 0 .3em}p{max-width:85ch;margin:.65em 0}a{color:#195b51;text-decoration-thickness:1px;text-underline-offset:3px}
.note,small{font-size:.875rem;color:#475e55}.source{font-size:.86rem}.scroll{overflow-x:auto;margin:16px 0}table{width:100%;border-collapse:collapse;font-variant-numeric:tabular-nums}th,td{padding:9px 11px;text-align:left;border-bottom:1px solid var(--line);white-space:nowrap}th{font-size:.79rem;color:#3c594f;background:#e9eadd}td{font-size:.91rem}details{margin:14px 0}summary{cursor:pointer;font-weight:650;color:#174e44}select,button{font:inherit}
.controls{display:flex;align-items:end;gap:16px;flex-wrap:wrap}.controls label{font-size:.84rem;color:#3c554c;display:flex;flex-direction:column;gap:3px}select{background:white;border:1px solid #9ba89b;border-radius:5px;padding:5px 24px 5px 9px;color:var(--ink)}.range-box{display:grid;grid-template-columns:minmax(0,1.45fr) minmax(210px,.78fr);gap:30px;margin:18px 0;align-items:start}
.grid{display:grid;grid-template-columns:repeat(13,minmax(0,1fr));gap:2px}.cell{color:#293c34;background:#ecebe1;border:1px solid #d7d8ca;border-radius:3px;font:600 clamp(9px,1.4vw,13px)/1.2 "SFMono-Regular",Consolas,monospace;cursor:pointer;aspect-ratio:1.4;padding:0}.cell:focus-visible,.cell.selected{outline:3px solid #aa6228;outline-offset:-2px;position:relative;z-index:1}.readout{background:#e7eadc;padding:20px;border-radius:5px}.readout strong{display:block;font:500 38px/1.2 Georgia,serif}.readout p{margin:6px 0}.scale{display:flex;gap:6px;align-items:center;font-size:.8rem}.swatch{display:inline-block;background:linear-gradient(90deg,#ecebe1,#174f46);width:90px;height:10px;border-radius:3px}
.metricrow{display:flex;gap:10px;flex-wrap:wrap;margin:16px 0}.metricrow>div,.finding,.notice{background:var(--tint);padding:12px 15px;border-radius:3px}.metricrow>div{font-size:.85rem;flex:1 1 185px}.metricrow b{display:block;font-size:1.35rem}.finding{border-left:4px solid var(--green)}.notice{color:#645034;background:#eee7d8}.footer{padding:20px 0 44px;color:#647066;font-size:.8rem}
@media(max-width:700px){main,header>div,nav>div{padding-inline:14px}.range-box{grid-template-columns:1fr;gap:10px}.readout{padding:12px 15px}.cell{font-size:clamp(8px,2.2vw,12px);aspect-ratio:1.15}.grid{gap:1px}nav>div{gap:14px}th,td{padding:7px}.readout strong{font-size:28px}}
@media(prefers-reduced-motion:reduce){html{scroll-behavior:auto}}@media print{nav,.controls{display:none}.range-box{break-inside:avoid}section{border-color:#999}body{background:white}.cell,header,.finding{print-color-adjust:exact}details>summary{display:none}details{display:block}}
"""


SCRIPT = """
const data=JSON.parse(document.getElementById('ranges').textContent);
const depth=document.getElementById('depth'), position=document.getElementById('position'), grid=document.getElementById('grid');
const fmt=n=>Number(n).toLocaleString('es-CO',{maximumFractionDigits:1,minimumFractionDigits:1});
let selected=data.classes.indexOf('A5s');
function describe(index){
  selected=index;const profile=data.profiles[depth.value][position.value], hand=data.classes[index], cell=grid.children[index];
  for(const b of grid.children){b.classList.remove('selected');b.setAttribute('aria-pressed','false');b.tabIndex=-1;}
  cell.classList.add('selected');cell.setAttribute('aria-pressed','true');cell.tabIndex=0;
  document.getElementById('hand').textContent=hand+' · '+fmt(profile.cells[index])+' %';
  document.getElementById('detail').textContent=data.combos[index]+' combinaciones. '+(hand.endsWith('s')?'Cartas del mismo palo.':hand.endsWith('o')?'Cartas de distinto palo.':'Pareja de mano.');
}
function paint(){
  const profile=data.profiles[depth.value][position.value];grid.replaceChildren();
  data.classes.forEach((hand,i)=>{
    const p=profile.cells[i],t=p/100,b=document.createElement('button');
    b.type='button';b.textContent=hand;b.className='cell';b.dataset.index=i;b.title=hand+' · '+fmt(p)+' %';
    b.setAttribute('aria-label',hand+', abrir '+fmt(p)+' por ciento');
    b.style.backgroundColor='rgb('+[236,235,225].map((n,j)=>Math.round(n+( [23,79,70][j]-n)*t)).join(',')+')';
    b.style.color=p>=62?'#fff':'#172c25';
    b.addEventListener('click',()=>describe(i));grid.appendChild(b);
  });describe(selected);
  document.getElementById('rate').textContent=fmt(profile.pct)+' %';
  document.getElementById('caption').textContent='Apertura total · '+position.value+' · '+depth.value+' BB';
}
grid.addEventListener('keydown',e=>{
  const offsets={ArrowRight:1,ArrowLeft:-1,ArrowDown:13,ArrowUp:-13};
  if(!(e.key in offsets))return;e.preventDefault();const next=selected+offsets[e.key];
  if(next>=0&&next<169){describe(next);grid.children[next].focus();}
});
depth.addEventListener('change',paint);position.addEventListener('change',paint);paint();
"""


def build(folder=DEFAULT):
    folder = Path(folder)
    folder.mkdir(parents=True, exist_ok=True)
    evaluation = load_result(folder / "evaluacion.json")
    jev = load_result(folder / "muestra-jev.json")
    audit = load_result(folder / "control-misma-extraccion.json")
    replay = replay_section(load_result(folder / "replay-cop.json"))
    matrix = range_data()
    opening_table = table(("Profundidad", *POSITIONS), [
        [f"{d} BB", *(number(matrix["profiles"][d][p]["pct"])+" %" for p in POSITIONS)] for d in DEPTHS])
    samples = [("K9s", "UTG", 20), ("K9s", "BTN", 20), ("76s", "BTN", 10),
               ("76s", "BTN", 20), ("T8s", "UTG", 20), ("T8s", "BTN", 20), ("72o", "BTN", 10)]
    example_table = table(["Cartas", "Posición", "Stack", "Probabilidad de abrir"], [
        [h, pos, f"{d} BB", number(matrix["profiles"][d][pos]["cells"][matrix["classes"].index(h)])+" %"]
        for h, pos, d in samples])
    header_claim = ""
    if evaluation:
        est = evaluation["pooled_equal_depths"]
        header_claim = (f'<p class="finding"><strong>{verdict(est["paired_95pct_ci_bb100"])}.</strong> '
                        f'La diferencia media entre la política estudiada y las reglas base fue '
                        f'{number(est["delta_bb100"], 2, True)} BB/100 (IC 95 % '
                        f'{interval(est["paired_95pct_ci_bb100"])}). Cada una jugó las mismas cartas desde los seis asientos.</p>')
    markup = f"""<!doctype html>
<html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width, initial-scale=1">
<title>Cash con 10 a 30 BB · Estudio de mesa</title><style>{STYLE}</style></head>
<body><header><div><small>Cuaderno de investigación · 28 de noviembre de 2026</small>
<h1>Cash con 10 a 30 ciegas</h1><p>Qué manos abre el agente, cuánto arriesga y cómo cambia su resultado
al considerar la posición y el stack efectivo en una mesa simulada de seis jugadores.</p></div></header>
<nav aria-label="Secciones"><div><a href="#mesa">Mesa</a><a href="#rangos">Rangos de apertura</a>
<a href="#precios">Defensa y tamaños</a><a href="#resultados">Resultados</a><a href="#jev">Muestra de Jev</a></div></nav>
<main><section id="mesa"><h2>La mesa y el dinero en juego</h2>{header_claim}
<p>La unidad del estudio es la ciega grande (BB). A escala de práctica, SB = 5.000 COP y BB = 10.000 COP.
Entrar con 100.000, 150.000, 200.000 o 300.000 COP equivale a 10, 15, 20 o 30 BB. Frente a un solo rival, el
stack efectivo al comienzo de la mano es el menor de los dos stacks antes de descontar las ciegas.
Con 300.000 frente a 100.000, solo se pueden disputar 100.000 de cada asiento. Con varios rivales
pueden formarse botes secundarios con distintos jugadores elegibles.</p>
<p>El nivel monetario (por ejemplo, microlímites o límites bajos) se refiere al importe de las apuestas.
La profundidad expresa cuántas BB quedan por jugador. Cambiar la etiqueta monetaria a COP conserva la aritmética
y no aporta datos sobre con qué frecuencia jugadores humanos pagarían o farolearían en ese nivel.</p>
<p>El experimento mantiene las ciegas fijas, omite los antes y evalúa fichas netas. Aplica comisión del 5 % al bote
disputado, con tope de 3 BB y cobro desde el flop. En un torneo, los premios por posición pueden cambiar el valor
monetario de las fichas y los antes pueden cambiar el precio de defender. PokerStars publica una modalidad sin comisión
antes del flop. GGPoker documenta el cobro preflop desde una resubida o <i>3-bet</i>.</p>
<p class="source"><a href="https://www.holdemresources.net/docs/cashgame/">HoldemResources · chip EV y modalidades de rake</a>
 · <a href="https://www.pokerstars.com/poker/room/rake/">PokerStars · comisión</a>
 · <a href="https://help.ggpoker.com/sv/article/Cash-Games---Frequently-Asked-Questions">GGPoker · términos de cash</a>
 · <a href="https://ocw.mit.edu/courses/15-s50-how-to-win-at-texas-holdem-poker-january-iap-2016/resources/lecture-3-tournaments-vs/">MIT · torneos y cash</a></p></section>

<section id="rangos"><h2>¿Con qué manos abre?</h2>
<p>Elige posición y profundidad. Cada casilla muestra la probabilidad de que la política local suba cuando todos
los anteriores abandonaron. UTG actúa con cinco rivales detrás, HJ con cuatro y CO con tres. Al botón (BTN) le quedan las dos ciegas.
La ciega pequeña (SB) puede completar o subir frente a la grande. En su fila, una frecuencia baja de subida puede
corresponder a completar.</p>
<div class="controls"><label>Posición<select id="position">{''.join(f'<option{" selected" if p=="BTN" else ""}>{p}</option>' for p in POSITIONS)}</select></label>
<label>Stack efectivo<select id="depth">{''.join(f'<option value="{d}"{" selected" if d==20 else ""}>{d} BB</option>' for d in DEPTHS)}</select></label>
<div class="scale"><span>0 %</span><span class="swatch"></span><span>100 %</span></div></div>
<div class="range-box"><div class="grid" id="grid" role="group" aria-label="Matriz de 169 manos. Usa las flechas para recorrerla."></div>
<div class="readout" aria-live="polite"><small id="caption"></small><strong id="rate"></strong>
<p>Ponderada sobre 1.326 combinaciones posibles.</p><hr><b id="hand"></b><p id="detail"></p></div></div>
<noscript>Activa JavaScript para explorar las 169 clases. La tabla siguiente contiene las frecuencias totales.</noscript>
<p class="note">Arriba de la diagonal están las manos del mismo palo (s). Abajo aparecen las de palos distintos (o).
Cada pareja representa 6 combinaciones, cada clase s representa 4 y cada clase o representa 12.</p>
{opening_table}
<details><summary>Ejemplos que cambian con posición o profundidad</summary>{example_table}</details>
<h3>Cómo leer las mezclas</h3><p>La matriz usa las reglas escritas para este simulador a temperatura 0,35. Un valor de 45 %
significa que se sortea la apertura con esa probabilidad. La temperatura es un parámetro del muestreo local.
Al ponerla en cero se toma la opción de mayor peso. El agente usa una semilla reproducible para poder repetir un caso.</p>
<p>Como contraste, SolvePoker publica para su cálculo 6-max a 20 BB aperturas de 19,2 % UTG, 26,1 % CO y 32,7 % BTN.
A 30 BB publica 19,5 %, 29,0 % y 37,3 %. Esa referencia usa 5 % de comisión y tope de 2 BB. Algunos nodos agregan subida
pequeña y all-in en la misma frecuencia. La tabla interactiva procede de nuestras reglas. El contraste sirve para
detectar posiciones que merecen revisión. A 10 BB, la tabla de HoldemResources resuelve específicamente el duelo
SB contra BB bajo las opciones empujar/abandonar y pagar/abandonar. Aplicar directamente ese árbol eliminaría
las aperturas pequeñas y los limps que permite esta mesa.</p>
<p class="source"><a href="../../cash_strategy/ranges.py">Rangos definidos para el estudio</a> ·
<a href="../../cash_strategy/short_stack.py">Probabilidades y muestreo de la política</a> ·
<a href="https://solvepoker.app/nlhe-stack-depth">SolvePoker · resultados por posición y stack</a> ·
<a href="https://www.holdemresources.net/hune">HoldemResources · alcance de su equilibrio heads-up</a> ·
<a href="https://www.cardplayer.com/cardplayer-poker-magazines/65797-faraz-jaka-23-19/articles/19561-thinking-like-a-short-stacker">Ed Miller · cash 6-max a 20 BB</a></p></section>

<section id="precios"><h2>Cuánto arriesga y qué precio paga</h2>
<p>En el botón, con la mano sin abrir, la política apunta a una subida pequeña de 2 BB hasta 15 BB y de
2,3 BB a partir de 20 BB. Escoge el importe más cercano del menú de la mesa. Con 20 BB y AA, el objetivo teórico
de 23.000 COP se concreta en 22.500 COP. Con 10 BB y 77, la propia política prefiere empujar 100.000 COP
cuando le toca subir. Son objetivos totales en la calle.</p>{size_examples()}
<p class="note">¹ Tamaño elegido si la política sube. ² Para comparar profundidades, la última columna usa siempre
un ejemplo teórico BTN a 2,5 BB, BB paga, SB abandona. Ese tamaño difiere del menú de primera apertura de la mesa.
El bote bruto es 5,5 BB y el SPR es el stack efectivo que queda dividido por ese bote.</p>
<h3>Un call en pesos</h3><p>Ante una apertura del BTN a 25.000 COP y el abandono de la SB, la BB ya puso 10.000:
pagar cuesta 15.000. El bote bruto final sería 55.000. Si se llegara al showdown sin más apuestas,
el precio bruto sería 15.000 / 55.000 = 27,27 %. Con una comisión de 2.750 COP, el precio neto sube a
15.000 / 52.250 = <strong>28,71 %</strong>. Si además hubiera 10.000 COP de ante ya aportado, el
umbral bruto cambiaría a 15.000 / 65.000 = 23,08 %. La posición, las apuestas futuras y la fuerza de la
apertura influyen en cuánta equity se convierte en fichas.</p>
<h3>Una resubida cambia el rival probable</h3><p>Ante una apertura o resubida, el agente estima por simulación
la equity preflop contra rangos supuestos que dependen de la posición y la secuencia. Una mano que empuja gana el bote si los demás abandonan.
Una mano que paga un all-in depende de su participación en los botes elegibles. En manos con jugadores de distinto
stack se cuenta la parte que el héroe puede ganar. Después del flop el modelo todavía evalúa rivales con cartas
aleatorias compatibles con las visibles. Un rival que pagó o resubió preflop puede llegar con un rango mucho más fuerte.</p>
<p class="source"><a href="https://blog.gtowizard.com/stack-to-pot-ratio/">GTO Wizard · SPR y compromiso en el flop</a>
 · <a href="https://blog.gtowizard.com/how-to-respond-to-large-preflop-raises-in-poker/">GTO Wizard · tamaño de apertura, defensa y rake</a>
 · <a href="https://www.cardplayer.com/cardplayer-poker-magazines/65797-faraz-jaka-23-19/articles/19561-thinking-like-a-short-stacker">Ed Miller · abrir, empujar y pagar</a>
 · <a href="../../table/engine.py">Menú y liquidación de la mesa local</a></p></section>

<section id="resultados"><h2>Prueba de la política local</h2>{eval_section(evaluation)}
<p class="note">La matriz incluye 15 BB para estudiar manos intermedias. El ensayo comparativo cubre 10, 20 y 30.
Las fichas se reinician cada mano, por lo que el resultado expresa rendimiento medio por 100 manos contra estos perfiles.
Una sesión con recargas, stacks desiguales o rivales distintos requiere su propia medición.</p>{replay}</section>

<section id="jev"><h2>Qué aportó Jev en la muestra</h2>
<p>La política local propone las familias con peso positivo y un tamaño legal de subida. En estados mixtos, Jev
elige una de esas familias mediante una respuesta tipada. La ejecución combina 75 % de los pesos locales con 25 %
en la familia que Jev eligió y realiza un sorteo. Una sola familia o temperatura cero se resuelve localmente.
Ese diseño produce una política híbrida.</p>{jev_section(jev)}{shared_draw_section(audit)}
<p class="source"><a href="../../cash_strategy/studied_jev.py">Cálculo de la mezcla y consulta tipada</a> ·
<a href="../../experiments/studied_jev_bench.py">Protocolo de selección e inversión de opciones</a></p></section>
<div class="footer">Estudio reproducible de una mesa local de No-Limit Texas Hold’em · Fichas de práctica</div>
</main><script type="application/json" id="ranges">{json.dumps(matrix,separators=(',',':'))}</script><script>{SCRIPT}</script></body></html>"""
    output = folder / "informe.html"
    output.write_text(markup, encoding="utf-8")
    return output


if __name__ == "__main__":
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--folder", type=Path, default=DEFAULT)
    print(build(parser.parse_args().folder))
