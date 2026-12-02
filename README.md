# poker-bot — Bot de PPPoker para macOS (club consentido)

Bot que juega en **PPPoker** (macOS) usando un **motor local** de decisiones y un
modelo de visión (**Jev**, TypeSafe) que **solo lee la mesa**. Nadie más decide:
ni Jev, ni la LLM de texto del entrenador. Todo queda registrado y medido.

> **Consentimiento**: el modo auto solo se activa con un perfil de club
> consentido (`perfil-mi-club.json`). Nunca juegues contra desconocidos sin
> consentimiento.

---

## 1. Arquitectura (la idea central, no la rompas)

```
┌─ CAPA 1 · BUCLE EN VIVO (crítico, barato) ─────────────────────────────┐
│  captura (ScreenCaptureKit) → OCR (Vision de macOS)                    │
│  → JEV LEE la mesa (preguntas cerradas): posición, cartas del héroe,   │
│    board (rango + palo), con votos múltiples por dato                   │
│  → MOTOR LOCAL decide (tuned_policy → cash_strategy/short_stack):      │
│    0 tokens, rangos/tamaños calibrados, perillas en parameters.json    │
│  → clic (botones por OCR; subidas por presets del cliente + lectura    │
│    del monto real)                                                      │
└─────────────────────────────────────────────────────────────────────────┘
        │ escribe TODO al journal (SQLite) + perfiles de rivales
        ▼
┌─ CAPA 2 · ENTRENADOR (batch, fuera del camino crítico) ─────────────────┐
│  digest (SQL) → LLM de texto (gpt-4o-mini) analiza y PROPONE cambios   │
│  SOLO a perillas existentes, dentro de rangos (la "correa")             │
└─────────────────────────────────────────────────────────────────────────┘
        │ propuestas estructuradas (nunca juegan)
        ▼
┌─ CAPA 3 · VALIDADOR (simulador local, 0 tokens) ────────────────────────┐
│  repartos duplicados: política actual vs propuesta, contra los 5       │
│  rivales de prueba. Se adopta solo si el CI 95% del delta > 0.         │
└─────────────────────────────────────────────────────────────────────────┘
```

**Reglas de oro** (de la revisión de Mateo, `comentarios de Mateo/README.md`):
1. Jev **lee**, el motor **decide**. Ningún modelo en el camino del clic.
2. Cualquier cambio de estrategia se **valida con evidencia** antes de soltarlo.
3. Todo cambio queda versionado y reversible (tags de git + historial de perillas).

---

## 2. Cómo se usa (orden práctico)

### El panel de control (lo más fácil)
```bash
python3 -m pppoker.control --port 8765
# abrir http://127.0.0.1:8765
```
Botones: **▶ Iniciar bot** · **⏸ Pausar** · **🧠 Coach** · **⚖ Validar propuestas** ·
**✅ Aplicar aprobadas** · **Resetear rivales**. Tarjetas: última lectura en vivo,
sesión (BB/100), sesiones históricas, rivales (VPIP/PFR acumulados), salud de
lectura, log del lanzador, informe del coach, veredictos del validador y cambios
aplicados.

*Nota del panel*: la página trae los datos renderizados del servidor y los
botones son formularios HTML (funcionan sin JavaScript). Si un navegador muestra
una versión vieja, recarga dura (`Cmd+Shift+R`).

### El bot por consola
```bash
python3 -m pppoker.auto --profile perfil-mi-club.json --mode auto --overlay \
  --stop-file /tmp/stop --interval 1.2
```
- `--mode advise`: solo recomienda (no clica).
- `--overlay`: panel flotante sobre PPPoker con la lectura en vivo y las últimas manos.
- Se detiene con `touch /tmp/stop`.
- Un solo bot a la vez (candado flock). Un solo `PPPokerScout` a la vez
  (ScreenCaptureKit no permite dos capturas simultáneas: para depurar con
  capturas, pausa el bot primero).

### El ciclo de mejora
```bash
python3 -m pppoker.coach            # LLM analiza el journal y propone (o --offline)
python3 -m experiments.validate_knob --blocks 1024 --workers 3   # A/B cada propuesta
# veredictos en runs/validaciones/veredictos.json → el botón "Aplicar" despliega
python3 -m pppoker.winrate          # BB/100 reales del motor
python3 -m pppoker.digest           # resumen agregado del journal (para el coach)
python3 -m pppoker.watchdog         # vigía: arranques/pausas/errores a runs/watch.log
```

### Perillas del motor (`cash_strategy/parameters.json`)
| sección.perilla | rango | qué hace |
|---|---|---|
| `deep_patches.sb_complete_min_depth_bb` | 10–80 | profundidad mínima para completar la SB |
| `deep_patches.set_mining_min_depth_bb` / `set_mining_cost_divisor` | 20–100 / 5–40 | set-mining profundo (regla N-a-1) |
| `deep_patches.suited_connector_min_depth_bb` / `max_cost_bb` | 20–100 / 1–10 | conectores suited profundos (implied odds) |
| `deep_patches.reads_max_depth_bb` | 10–200 | hasta qué profundidad aplican los ajustes por rival |
| `deep_patches.postflop_realization_cap` | 0.02–0.3 | tope del descuento de realización postflop |
| `deep_patches.postflop_value_margin` | 0–0.25 | margen sobre la parte justa para apostar por valor |
| `postflop_pressure_priors.width_raise` / `width_bet` | 0.05–0.4 / 0.1–0.6 | anchura del rango del rival en el modelo de presión |
| `postflop_pressure_priors.bluff_raise` / `bluff_bet` | 0.01–0.15 / 0.02–0.2 | fracción de farol del rango (hoy 12 %) |
| `sampling.temperature` | 0–0.5 | 0 = determinista (hoy 0 para stakes fuertes) |
| `sampling.trials` | 16–1000 | simulaciones de equity por decisión (hoy 240) |

Cambios con `python3 -c "from cash_strategy.knobs import apply; apply('sampling','temperature',0)"`.

---

## 3. Mapa del código

| Archivo | Qué es |
|---|---|
| `pppoker/auto.py` | Bucle vivo: captura→lectura→decisión→re-verificación→clic. `PositionReader` (rotación del botón + voto mayoritario), rastreo del dinero del héroe en el bote, journal, perfiles de rivales por mano, `same_turn`. |
| `pppoker/reader.py` | `read_pppoker`: OCR → vista del motor (asientos, bote, legales con los **presets reales del cliente**, supuestos en `assumed`, anillo de rivales, stacks reales, n_players real). |
| `pppoker/board.py` | Detector visual de cartas (canal rojo, rectángulos blancos, banda Pot/ID) — layout-independiente. |
| `pppoker/card_reader.py` | Cartas del héroe por OCR ampliado (respaldo; Jev es autoritativo). |
| `pppoker/jev_vision.py` | Los lectores Jev: `read_position_majority` (3 votos), `read_board` (2 votos por carta), `read_hero_cards_jev`. |
| `pppoker/ring.py` | Anillo de la mesa: nombres, stacks y acciones por asiento (SLOTS por fracciones del ancho/alto). |
| `pppoker/profiles.py` | Memoria persistente de rivales (VPIP/PFR por nombre, minúsculas) + clasificación a estilos (`calling_station`, `loose_passive`, `erratic_aggressive`, `tight_passive`, `selective_aggressive`). |
| `pppoker/digest.py` | Agregados del journal para el coach (`build`, `session_list`). |
| `pppoker/coach.py` | El entrenador: llama a la LLM de texto con la "correa" de perillas; `--offline` sin LLM. |
| `pppoker/control.py` | Panel web (HTTP en 8765, CORS, página renderizada en servidor, botones por formulario). |
| `pppoker/parse.py` | OCR → botones/legales/presets/stack/ciegas/timer. |
| `pppoker/vision.py` | Ejecutor de subidas: abre el panel de apuesta, elige el preset más cercano, **lee el monto real y corrige una vez**. |
| `pppoker/scout.py` + `native/PPPokerScout.swift` | Puente macOS: captura/OCR/clic con permisos de Screen Recording y Accesibilidad; timeout en cada petición. |
| `tuned_policy.py` | `decide_tuned`: el motor (decide_study + capa de reads + pressure_equities + value_sizing). |
| `cash_strategy/short_stack.py` | Preflop calibrado 10/20 BB + parches profundos + `tempered` (temperatura). |
| `cash_strategy/read_policy.py` | Ajustes por el estilo del rival (conectado a `decide_tuned`). |
| `cash_strategy/knobs.py` | Perillas + registro de rangos + `apply`/historial (la correa). |
| `strategy/policy.py` | `_facts`, `_rule_choice` (postflop >30 BB), equity vs rangos. |
| `strategy/preflop.py`, `strategy/cash_math.py` | Ranges, lookup de 169 manos, capas del bote con rake. |
| `value_sizing.py` + `value_sizing_parameters.json` | Atlas de tamaños de primera apuesta (10/20 calibrado + 40/60/100 confirmado celda por celda). |
| `experiments/` | `train_value_sizing`, `confirm_value_sizing`, `confirm_deep_sizing`, `validate_knob` (el validador), `new_opponents` (los 5 rivales de prueba), `short_stack_ab`. |
| `table/engine.py` | El motor del juego (simulador y esquema de la vista). |

**Datos en `runs/`**: `pppoker.sqlite3` (journal: `decision`, `hand_result`, `session_end`),
`rival-profiles.json` (memoria v2: acciones por mano), `live-status.json` (estado en vivo),
`coach-proposals.json`, `validaciones/veredictos.json`, `knob-history.json`,
`auto-launcher.log`, `coach.log`, `validate.log`, `watch.log`, `panel-access.log`.

---

## 4. Estado honesto (dónde está la debilidad — "las malas decisiones")

**Lo sólido** (calibrado y verificado):
- Preflop 10/20 BB (frecuencias + tamaños calibrados; `preflop_equity.csv`).
- Tamaños de primera apuesta postflop 10/20 BB y 40/60/100 BB (atlas con
  confirmación independiente por celda: CI 95 % positivos, ver
  `runs/ajuste-cash-deep-20261130/confirmacion-resumen.json`).
- La lectura (Jev con votos + OCR ampliado para números).

**Lo débil** (por esto se ven malas decisiones — es la siguiente frontera):
1. **Postflop >30 BB sin apostar**: la decisión la toma `_rule_choice`
   (`strategy/policy.py`), una heurística a mano (parte justa + margen +
   descuento de realización). Es LA causa de la pasividad y de decisiones raras.
   → **Paso 7 de Mateo pendiente**: calibrar frecuencias postflop a 40/60/100 BB
   con `experiments/fit_local_frequency.py` + el validador.
2. **La identidad del agresor es asumida** (HJ/CO): el rango del rival y el
   `preflop_history` no se leen de verdad. Afecta todo el preflop enfrentado.
3. **Rake del club = 0** en la vista: las odds de pago son mejores que la realidad.
4. **El arranque en frío de la posición** (la primera mano sin rotación de
   referencia) confía en Jev; el resto de la posición está anclado por la rotación.
5. Equity Monte Carlo con 240 trials: ruido de ~2 puntos (Paso 9: ≥3000 o
   tabla exacta en el river).

**Los rivales de prueba** (`experiments/new_opponents.py`): `loose_passive`,
`calling_station`, `tight_passive`, `erratic_aggressive`, `selective_aggressive`.

---

## 5. Puntos de retorno (tags de git)

```
estable-lectura-20261201        lectura validada antes de la limpieza
fase1-limpieza-20261201         basura eliminada (flujo --vision, Astra, duplicados)
fase2-bugs-20261201             bugs del juego arreglados (Jev autoritativo, sizing honesto…)
fase3-lecturas-20261201         anillo, posición estable, bomb pot, resultados por mano
fase7-calibracion-profunda-20261201  atlas 40/60/100 confirmado y desplegado
coach-validador-20261201        entrenador + validador + panel
```
Volver: `git checkout <tag>`.

---

## 6. Para la próxima IA (por dónde seguir)

1. **Calibrar las frecuencias postflop profundas** (Paso 7): es el mayor salto de
   calidad pendiente. Reusar `fit_local_frequency.py` + `train_value_sizing.py`
   (el patrón ya funciona) y validar con `validate_knob`.
2. **El agresor real**: leer quién subió (etiquetas de acción por asiento ya se
   capturan en el anillo) y construir `preflop_history` para el motor.
3. **Rake real del club** en la vista.
4. **Posición en frío**: anclar la primera mano con el blind posteado del héroe
   (la ciega visible) en vez de confiar solo en Jev.
5. **Juego en vivo**: medir `pppoker.winrate` cada sesión; dejar que el coach
   proponga y el validador decida — nunca a mano y sin evidencia.

**Costes por decisión (referencia)**: Jev posición ~$0.0006 (3 votos, 1×/mano),
board ~$0.0005 (2 votos, por calle), héroe ~$0.0002. El coach ~$0.01–0.03 por
revisión. El motor y el validador: $0.

**Tests**: `python3 -m unittest discover` (252). Requiere macOS para el puente
nativo; `requirements.txt` declara Pillow (numpy es necesario solo para
herramientas no usadas en el camino vivo).
