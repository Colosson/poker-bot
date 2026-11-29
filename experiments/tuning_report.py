"""Build the stand-alone Spanish report from the completed cash-policy experiments."""
import json
from pathlib import Path

from experiments.cash_report import STYLE, number, table


FOLDER = Path(__file__).resolve().parents[1] / "runs/ajuste-cash-20261128"
SIZES = {"check": "Pasar", "minimum": "Mínimo", "half_pot": "Medio bote", "pot": "Bote", "all_in": "All-in"}


def read(name):
    return json.loads((FOLDER / name).read_text())


def bb(value):
    return number(value, 2, signed=True)


def interval(bounds):
    return " a ".join(bb(x) for x in bounds)


def pct(value):
    return "—" if value is None else number(value * 100, 1) + " %"


def cards(values):
    return " ".join(c[0] + {"c":"♣","s":"♠","h":"♥","d":"♦"}[c[1]] for c in values)


def opening_explorer(chart):
    short = {depth:{pos:{hand:r["actions"] for hand,r in spot["by_class"].items()}
                      for pos,spot in positions.items()} for depth,positions in chart["by_depth"].items()}
    data = json.dumps(short, separators=(",", ":")).replace("<", "\\u003c")
    positions = table(("Posición", "Abre a 10 BB", "Abre a 20 BB"),
                      ((pos, *(pct(chart["by_depth"][d][pos]["weighted_action_probabilities"]["raise"])
                               for d in ("10", "20"))) for pos in short["10"]))
    return ("""<p>Mesa nueva de seis, stacks iguales y todos los jugadores anteriores se retiraron.
    «s» indica cartas del mismo palo y «o», de distinto palo. La BB recoge las ciegas si todos foldean.
    El tamaño es el total de la apuesta en la calle. Las frecuencias describen el código actual.</p>
    <div class="filters"><label>Stack efectivo<select id="dep"><option>10</option><option>20</option></select></label>
    <label>Posición<select id="pos"><option>UTG</option><option>HJ</option><option>CO</option><option selected>BTN</option><option>SB</option></select></label>
    <label>Mano<select id="hand"></select></label></div><output id="choice" aria-live="polite"></output>"""
    + positions + '<script type="application/json" id="chart-data">'+data+'</script>'+ """
    <script>
    const charts=JSON.parse(document.getElementById('chart-data').textContent);
    const ranks='AKQJT98765432';
    const dep=document.getElementById('dep'), pos=document.getElementById('pos'), hand=document.getElementById('hand');
    for(const [i,a] of [...ranks].entries()){
      for(const [j,b] of [...ranks].entries()){
        const name=i===j ? a+b : (i<j ? a+b+'s' : b+a+'o');
        hand.add(new Option(name,name));
      }
    }
    hand.value='76s';
    function render(){
      const fmt=new Intl.NumberFormat('es-CO',{maximumFractionDigits:2});
      const names={fold:'Retirarse',call:'Completar',check:'Pasar'};
      const actions=Object.entries(charts[dep.value][pos.value][hand.value]).map(([k,v])=>{
        const total=Number(k.slice(9));
        const label=names[k] || ('Subir a '+fmt.format(total/10000)+' BB ('+fmt.format(total)+' COP)');
        return label+' · '+fmt.format(v*100)+' %';
      });
      document.getElementById('choice').textContent=actions.join('   /   ');
    }
    [dep,pos,hand].forEach(el=>el.addEventListener('change',render));
    render();
    </script>""")


def validation_section(test):
    rows = []
    for label, v in (("Caja continua",test["cash"]),("10 y 20 BB fijas",test["fixed"]),
                     ("Solo 10 BB",test["fixed_by_depth"]["10"]),("Solo 20 BB",test["fixed_by_depth"]["20"])):
        a,b = [v[k]["overall"] for k in ("control","candidate")]
        rows.append((label,number(a["hands"],0),bb(a["bb100"]),bb(b["bb100"]),bb(v["delta_bb100"]),
                     interval(v["ci97_5_bb100"])))
    return table(("Escenario", "Manos por versión", "Regla anterior", "Ajustada", "Diferencia", "Intervalo 97,5 %"),rows)


def build():
    audit=read("diagnostico-caja.json")
    atlas=read("atlas-tamanos.json")
    test=read("validacion.json")
    shadow=read("sombra-jev.json")
    chart=read("preflop.json")
    confirm=read("confirmacion-tamano.json")
    confirmed=confirm["overall"]
    profiles={"calling_station":"Paga con mucha frecuencia","loose_passive":"Amplio y pasivo",
              "tight_passive":"Selectivo y pasivo","erratic_aggressive":"Agresivo irregular",
              "selective_aggressive":"Selectivo y agresivo"}
    profile_table=table(("Rival único al apostar","Manos","BB adicionales por apuesta","Intervalo 95 %"),
                        ((label,r["deals"],bb(r["delta_bb"]),interval(r["paired_ci95_bb"]))
                         for tag,label in profiles.items() for r in [confirm["descriptive_by_actual_rival_family"][tag]]))
    example_cell=atlas["cells"]["20|OOP|two_pair_plus|HU"]
    comparison=example_cell["action_comparison"]
    sizing=table(("Tamaño","Continúa el rival","Continúa con peor mano","Valor desde la decisión (BB)",
                  "Diferencia frente al tamaño anterior (BB)"),
                 ((label,pct(r["contested_rate"]),pct(r["worse_continuation_rate"]),
                   number(r["from_decision_ev_bb"],2),bb(r["mean_bb"]))
                  for tag,label in SIZES.items() for r in [comparison[tag]]))
    cell_rows=[]
    for key,c in atlas["cells"].items():
        depth,pos,strength,field=key.split("|")
        cell_rows.append((depth, "En posición" if pos=="IP" else "Fuera de posición",
                          "Pareja alta / superior" if strength=="top_pair_overpair" else "Dos pares propios o mejor",
                          "1" if field=="HU" else "2 o más",c["spots"],SIZES.get(c["selected"],"Tamaño anterior")))
    atlas_table=table(("BB","Posición","Fuerza","Rivales","Situaciones","Tamaño adoptado"),cell_rows)
    new={53:"Retirarse",94:"Pagar",203:"Subir a 360.000",461:"Retirarse"}
    old={"call":"Pagar","raise_to_360000":"Subir a 360.000","raise_to_630000":"Resubir a 630.000"}
    hand_table=table(("Mano","Cartas","Mesa","Equity vs. aleatorias","Equity vs. la línea rival",
                      "Precio de pagar","Antes","Ahora"),
                     ((r["hand"],cards(r["hero_cards"]),cards(r["board"]),pct(r["historical_uniform_equity"]),
                       pct(r["range_conditioned_showdown_share"]),pct(r["historical_net_pot_odds"]),
                       old[r["recorded_action"]],new[r["hand"]]) for r in audit["decision_replays"]))
    shadow_table=table(("Comparación al dar a Jev un 25 %","BB por decisión elegible","Intervalo simultáneo"),
                       ((label,bb(shadow[key]["mean_bb"]),interval(shadow[key]["simultaneous_interval_bb"]))
                        for label,key in (("Instrucción nueva frente a local","context_vs_local"),
                                          ("Instrucción nueva frente a anterior","context_vs_historic"))))
    usage=shadow["usage"]
    gross=audit["hero"]
    body=f"""<header><h1>Cuánto apostar por valor</h1>
    <p class="intro">Cash simulado de seis jugadores. Ciegas de 5.000/10.000 COP, sin ante.
    Cuatro rivales recreacionales y un regular por mesa. Rake del 5 % con tope de 3 BB cuando hay flop.
    Noviembre de 2026.</p></header>
    <section><h2>Qué ocurrió al probar el ajuste</h2>
    {validation_section(test)}
    <p>Rendimiento neto de rake en ciegas grandes por 100 manos. La caja continua utiliza 96 mesas nuevas de 500 manos.
    Cada jugador entra con 100.000 COP y repone esa cantidad únicamente al perder el stack. El máximo por entrada es
    300.000 COP. Las ganancias pueden llevar el stack por encima de ese importe. En el segundo experimento los stacks
    vuelven a 10 o 20 BB con cada reparto. Se rotan los seis asientos dentro de cada bloque.</p>
    <p>La versión ajustada terminó por delante en 70 de las 96 sesiones y necesitó 602 recompras en total, frente a
    894 con las reglas anteriores. Las dos comparaciones principales se fijaron antes de la evaluación. Cada intervalo usa remuestreo pareado de
    mesas completas o repartos con sus rotaciones y un nivel del 97,5 % para las dos comparaciones principales.
    Los resultados separados por profundidad son descriptivos. El cambio medido incluye los ajustes de
    frecuencia, precio ante agresión, tamaño de apuesta y juego preflop con más de 30 BB. Los rivales son sintéticos.</p></section>
    <section><h2>Cuándo extraer más con una mano fuerte</h2>
    <p>Repartimos {number(atlas['generated_hands'],0)} manos y comparamos cinco acciones en {number(atlas['distinct_deals_with_spot'],0)}
    decisiones independientes. Dentro de cada decisión las alternativas se enfrentaron al mismo reparto y a las mismas cartas futuras.
    La comparación requirió {number(atlas['simulated_action_branches'],0)} continuaciones. Una de las 16 situaciones justificó cambiar el tamaño.</p>
    <h3>20 BB · fuera de posición · un rival · dos pares propios o mejor</h3>
    <p>El bote completo gana {number(comparison['pot']['mean_bb'],2)} BB más por oportunidad que el tamaño anterior
    en los 204 ejemplos de entrenamiento. El límite inferior conservador, ajustado por las múltiples comparaciones,
    es +0,14 BB. Con medio bote se obtiene una continuación de una mano peor el 75,7 % de las veces.
    Al subir al bote esa tasa baja al 68,5 %, pero los pagos más grandes elevan el valor esperado.</p>{sizing}
    <p>En una de esas manos, la ciega pequeña llega al river con 6♦ 9♦ sobre 9♣ A♠ T♥ 9♠ K♥. Con 60.000 en
    el centro y un solo rival, el ajuste apuesta 60.000 cuando toca apostar. La versión anterior elegía 30.000.
    El all-in tiene la media más alta en el grupo y también mayor incertidumbre. Solo el tamaño de bote superó
    el criterio predefinido. Cuando queda menos de un bote detrás, el tamaño se limita a una apuesta legal.</p>
    <p class="note">«Continúa» incluye pagar y resubir. «Peor» compara las manos hechas cuando se apuesta. En flop
    y turn, algunos proyectos pueden acabar por delante. En estos 204 casos hay 25 flops, 73 turns y 106 rivers.
    Se agrupan texturas y perfiles.</p>
    <h3>¿Se repitió la ventaja en cartas nuevas?</h3>
    <p>Generamos otros {number(confirm['generated_hands'],0)} repartos y encontramos {confirmed['deals']} situaciones
    que cumplían los criterios de esta única regla. Cambiar solo el tamaño ganó
    <strong>{bb(confirmed['delta_bb'])} BB por apuesta</strong> (IC 95 % de {interval(confirmed['paired_ci95_bb'])}).
    En pesos simulados son {number(confirmed['delta_cop'],0)} COP más en promedio en esa decisión. Una mano
    peor continuó el {pct(confirmed['arms']['pot']['worse_continuation_rate'])} de las veces con el bote y el
    {pct(confirmed['arms']['standard']['worse_continuation_rate'])} con el tamaño anterior.
    <a href="confirmacion-tamano.json">Confirmación en repartos independientes</a>.</p>
    {profile_table}
    <p class="note">El rival que paga muy a menudo alcanzó estos botes en 141 de los 249 repartos.
    Los grupos reflejan los rivales que llegan a la situación. Los intervalos por perfil son descriptivos, sin
    corrección por las cinco comparaciones. Para distinguir de forma fiable los otros estilos y las calles se
    necesitan más ejemplos. El perfil real de cada rival solo se empleó para analizar los resultados.</p>
    <details><summary>Ver las 16 combinaciones de profundidad, mano y posición</summary>{atlas_table}</details></section>
    <section><h2>Qué manos abre y por cuánto</h2>{opening_explorer(chart)}
    <p>Por ejemplo, 7♠ 6♠ se foldea desde UTG a 10 y 20 BB. Si llega foldeada al botón, abre a 2 BB
    el 45 % de las veces a 10 BB, y a 2,25 BB el 100 % a 20 BB. Un limp, una subida previa o stacks desiguales
    crean otra decisión y requieren sus propios rangos.</p></section>
    <section><h2>Por qué perdió las 500 manos originales</h2>
    <p>El jugador terminó con {number(gross['ending_cop'],0)} COP después de aportar {number(gross['initial_and_reloads_cop'],0)}
    COP. Tres manos perdieron 1.363.451 COP en total y las otras 497 ganaron 567.867. La comisión redujo los premios
    de los botes que cobró el jugador en 297.519 COP, manteniendo las acciones fijas. En 32 all-ins cerrados antes
    del river recibió alrededor de 248.235 COP menos de lo esperable frente a las cartas efectivas. Esa cifra mide
    una parte de la varianza y utiliza las cartas reveladas únicamente para la revisión posterior.</p>
    {hand_table}
    <p>En la mano 461, A♦ Q♣ quedaba por delante de muchas cartas que nunca habrían subido. El rival había apostado
    flop y turn y subió en river cuando se completó el color. Para pagar hacía falta un 26,1 % y el replay estimó
    un 21,6 % contra esa secuencia. Foldear supera la resubida a 630.000 por unos 515.530 COP de valor esperado
    en esta revisión. En la 203, la subida con A♦ K♠ conserva unos 6.131 COP más que pagar contra la distribución
    simulada, aunque en el reparto original el rival mostró un set.</p>
    <p class="note">Cuatro manos elegidas para diagnóstico, con 2.048 muestras de cartas privadas por mano.
    El estimador de revisión reconstruye toda la secuencia; la política desplegada usa una aproximación más sencilla
    y solo la información visible. En 44 de 132 agresiones preflop distintas, la mano real del rival simulado quedaba
    fuera del rango supuesto. Es un punto concreto que falta calibrar.</p>
    <div id="replay"></div></section>
    <section><h2>Cuándo escuchar a Jev</h2>
    <p>En la comparación anterior hubo 246 consultas elegibles. En 216 ocasiones de apuesta frecuente, apostar
    superaba pasar en 1,30 BB de media, pero Jev propuso apostar solo un 34 % frente al 82 % local.
    El ajuste local eleva esa frecuencia al 94 % en los escenarios de valor mixtos estudiados. La frecuencia
    de los semibluffs estudiados sigue en el 28 %.</p>
    <p>Probamos dos instrucciones de Jev con temperatura 0,35 en 48 decisiones nuevas, 34 flops y 14 turns.
    Para la segunda incluimos textura, relación stack/bote y precio de la apuesta.
    A cada respuesta le dimos un peso hipotético del 25 % y comparamos contra las mismas continuaciones locales.
    En los 44 casos de valor, la probabilidad de apostar que propuso Jev pasó del 34,4 % al 40,5 % con las nuevas
    instrucciones, frente al 94 % local. Los otros cuatro casos eran semibluffs.</p>
    {shadow_table}
    <p>Se completaron {shadow['paired_responses']} respuestas. Costo calculado con el consumo registrado,
    US${number(usage['known_usd'],6)}. La calibración de la versión disponible asigna peso cero al modelo en estas
    decisiones y juega en local. El ajuste corresponde a la política de juego, los tamaños y el uso de las respuestas.
    TypeSafe documenta que los pesos del modelo Jev son los mismos para todos los clientes.
    <a href="https://docs.typesafe.ai/models#customizing-jev">Documentación de TypeSafe</a>.</p></section>
    <section><h2>Qué datos adquiriría</h2>
    <p>La oferta publicada de Zeros Poker cubre cash de 40 a 200 BB. Las profundidades cortas que anuncia en spins y
    torneos corresponden a otros formatos. Para estas mesas de 10 y 20 BB buscaría soluciones de cash seis-max sin
    ante que admitan nuestro rake, el tope, los limps y los tamaños de subida. Pediría una muestra exportable con
    licencias de uso, frecuencias y valor esperado por acción. Serviría de referencia independiente para aperturas,
    aislamientos, defensas y resubidas.
    <a href="https://zerospoker.com/">Cobertura de Zeros Poker</a> ·
    <a href="https://help.gtowizard.com/how-to-build-custom-solutions/">Configuración de soluciones en GTO Wizard</a>.</p>
    <p>Después del flop entrenaría una curva de respuesta al tamaño para cada perfil y calle. Separaría manos hechas
    de proyectos y distinguiría quién tiene posición, textura, número de rivales y stack efectivo restante en relación
    al bote. Un rival que paga mucho puede justificar tamaños grandes con manos fuertes. Frente a uno que
    abandona al crecer el precio hay que medir cuánto valor conserva una apuesta menor. La métrica a validar es el
    cambio de fichas esperado después de la comisión en mesas nuevas.
    <a href="https://blog.gtowizard.com/principles-of-river-play/">Valor en el river</a> ·
    <a href="https://blog.gtowizard.com/stack-to-pot-ratio/">Relación stack/bote</a>.</p></section>"""
    replay=read("revancha500.json")
    new_cash=replay["candidate"]
    body=body.replace('<div id="replay"></div>', f'<h3>Al repetir los mismos 500 repartos</h3><p>La versión anterior volvió a perder 795.584 COP. La ajustada ganó {number(new_cash["net_cop"],0)} COP netos y necesitó {new_cash["rebuys"]} recompras. Las decisiones divergieron desde la mano 30. Esta sesión se usó para diseñar el ajuste. Las 96 mesas independientes del principio del informe miden su rendimiento fuera de esa muestra. <a href="revancha500.json">Evolución mano a mano</a>.</p>')
    files={"validacion.json":"Mesas nuevas","diagnostico-caja.json":"Manos auditadas","atlas-tamanos.json":"Tamaños",
           "preflop.json":"Rangos y frecuencias","sombra-jev.json":"Comparación de instrucciones","prerregistro-validacion.json":"Diseño predefinido"}
    links=" · ".join(f'<a href="{name}">{label}</a>' for name,label in files.items())
    style=STYLE+"""
    label{display:grid;gap:.25em;font-weight:600}.filters{display:flex;gap:1em;flex-wrap:wrap}
    select{font:inherit;color:inherit;background:white;padding:6px 24px 6px 10px;border:1px solid #809b8a;border-radius:5px}
    output{display:block;margin:14px 0;font-weight:650;background:#e3f0e6;padding:12px 16px;border-left:4px solid #096753}
    h3{margin-top:1.4rem} a{overflow-wrap:anywhere}
    """
    (FOLDER/"informe.html").write_text('<!doctype html><html lang="es"><head><meta charset="utf-8"><meta name="viewport" content="width=device-width,initial-scale=1"><title>Apuestas por valor | Cash de práctica</title><style>'+style+'</style></head><body><main>'+body+'<section><h2>Resultados descargables</h2><p>'+links+'</p></section></main></body></html>')


if __name__ == "__main__":
    build()
