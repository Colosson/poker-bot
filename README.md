# Mesa de práctica de Hold’em

Agente local para macOS que lee su propia mesa de Texas Hold’em sin límite, selecciona una acción con Jev o reglas locales y hace clic en la ventana. Juega con fichas ficticias y admite de 2 a 6 jugadores. Cada decisión se registra en SQLite y se puede enviar a PostgreSQL en Dokploy.

## Jugar una sesión

En este Mac, abre **Panel de poker.app** en la carpeta del proyecto. **Jugar con Jev.command** recompila el panel si hace falta y lo abre. El panel espera a que elijas un modo y pulses **Start**.

En una copia nueva del repositorio, ejecuta **Jugar con Jev.command** desde Finder. En Mac con Apple Silicon también puedes descomprimir el [panel precompilado](dist/Panel-de-poker-macOS-arm64.zip) en la raíz del proyecto, junto a `panel.py`. Ambos recorridos usan el código Python de esta carpeta y las dependencias indicadas abajo.

- **Mesa de práctica** abre la mesa local de seis jugadores y juega con la política ajustada hasta pulsar **Stop** o completar 500 manos. Usa ciegas 5.000/10.000, entradas de 100.000 fichas y rake del 5 % con tope de 3 BB al llegar al flop. Mantén la ventana de la mesa al frente mientras juega. Stop conserva las manos liquidadas y el informe de la sesión. La política vigente juega en local.
- **PPPoker · registro manual** te permite llevar las estadísticas mientras tú juegas. Confirma tu entrada y ciega grande al iniciar, registra el preflop de cada mano terminada y actualiza el stack cuando quieras ver el neto. Las recompras se anotan como aportes. Al detenerte puedes indicar tu saldo final. El registro permanece en este Mac en `runs/panel/manual.sqlite3`. El modo automático utiliza exclusivamente la ventana de práctica. [Reglas de PPPoker, sección 6](https://www.pppoker.net/official_mobile/legal-affairs/Community).

**VPIP** mide el porcentaje de manos clasificadas en las que aportaste fichas voluntariamente antes del flop. **PFR** mide el porcentaje en el que subiste antes del flop. Una subida cuenta para las dos métricas. Pasar desde la BB cuenta como mano sin aporte voluntario. **BB/100** expresa el resultado neto por 100 manos en unidades de ciega grande. La caja es el último stack confirmado menos la entrada y todas las recompras.

Las sesiones del panel se guardan en `runs/panel/`. También puedes ejecutar la práctica desde la carpeta del proyecto con el número de manos que prefieras.

```sh
python3 practice.py --surface mac --policy tuned-jev --seats 6 --hands 80 --max-calls 10 \
  --small-blind 5000 --big-blind 10000 --buy-in-bb 10 --temperature 0.35 --rake-percent 5 --rake-cap-bb 3
```

`--seats` acepta una secuencia de ocupaciones que se repite entre manos. Los jugadores que continúan conservan sus fichas. Los nuevos y quienes pierden su stack entran con las ciegas indicadas en `--buy-in-bb`. El comando básico sin parámetros usa los valores históricos de 1/2 y comisión cero.

Con `--policy study` la estrategia se ejecuta íntegramente en local. `--policy studied-jev` consulta al modelo cuando hay varias familias de acción admisibles. Cada familia recibe el 75 % de su probabilidad local y el 25 % de la probabilidad que Jev le asignó. El tamaño de la subida se fija en local. La temperatura predeterminada de 0,35 conserva las frecuencias de la tabla antes de incorporar las lecturas y el modelo. El valor 0 elige la acción local de mayor peso, y 1 reparte más probabilidad entre las alternativas admitidas. Una semilla fija reproduce la mezcla local. La política usa el rango de stack corto hasta 30 BB efectivas al comienzo de la mano frente a los rivales que siguen en juego. Para una profundidad mayor mantiene la referencia local. Las políticas anteriores siguen disponibles con `rules` y `jev`.

Con seis jugadores, la mesa de entrenamiento sienta a cuatro recreacionales simulados de estilos distintos y un regular selectivo. El agente registra las entradas voluntarias y las subidas preflop, y las respuestas postflop ante una apuesta o al poder pasar. Tras al menos 30 manos completas por asiento, estima el estilo. Jev recibe la lectura pública cuando se le consulta. La regla que altera automáticamente las frecuencias locales hasta 20 BB queda como experimento con `--apply-read-adjustments`. En la prueba independiente cambió nueve jugadas y redujo el rendimiento local en 1,21 BB/100. Al cambiar la ocupación arranca una nueva lectura. El informe de sesión incluye las frecuencias y el estilo estimado de los rivales de la última mesa.

En la mano se distinguen jugadores retirados, activos y all-in. Las reglas y Jev disponen de equity sobre el bote elegible, posición, stack efectivo por rival y estimaciones de proyectos. Preflop comparten [la tabla propia de 169 clases contra uno a cinco rivales](strategy/data/preflop_equity.csv). Para jugar sin llamadas remotas, elige `--policy rules`. El informe identifica los turnos que debieron usar respaldo.

En otra instalación se requiere macOS 14 o posterior, las herramientas de compilación de Xcode y Python con Pillow. La primera ejecución compila la ventana de AppKit. Para instalar Pillow en un entorno virtual del proyecto, ejecuta:

```sh
python3 -m venv .venv
.venv/bin/python -m pip install -r requirements.txt
.venv/bin/python practice.py --surface mac --policy rules
```

## Funcionamiento

La mesa muestra un tablero de 1.000 × 640. ScreenCaptureKit captura la ventana del simulador. El lector reconoce localmente los glifos, cartas, botones e importes visibles. La política recibe el estado reconstruido de esos píxeles. Antes de cada clic el agente vuelve a leer el tablero y verifica la mano, el turno y el botón. La ventana confirma qué clic recibió, y el motor valida la jugada. Un cambio de foco o una lectura ambigua detiene la sesión y conserva su registro.

El modo `--surface pixels` ejecuta ese mismo recorrido en memoria. Sirve para pruebas automatizadas en equipos sin escritorio. Las reglas de Hold’em y el evaluador están implementados en Python en `table/`. El reconocimiento se ajusta al diseño de esta mesa.

## Credenciales y datos

El cliente de Jev lee `TYPESAFE_API_KEY` o el archivo privado `~/.config/poker-practica/typesafe.key`. Solo el proceso que selecciona Jev utiliza esta credencial. El modelo recibe estados simulados con las cartas propias y la información pública del turno. El informe conserva consumo, latencia, modelo y acción elegida.

La bitácora vive en `runs/poker.sqlite3`. El envío se intenta entre manos en sesiones largas y al cerrar; con `--offline` se conserva solo la cola. La API confirma después de la transacción de PostgreSQL y se pueden reenviar lotes sin duplicarlos. Para usar otro servidor define `POKER_INGEST_URL` y `POKER_INGEST_TOKEN`. En este Mac también se aceptan los archivos privados de instalación `deploy/.local/ingest-url` y `deploy/.local/ingest-token`. Para enviar una cola pendiente, configura la URL y usa:

```sh
python3 -m storage.sync --db runs/poker.sqlite3 --url "$POKER_INGEST_URL" --token-file deploy/.local/ingest-token
```

## Pruebas y evaluación

La [última prueba de 100 manos](runs/cash-100-20261128-1015703035897530521/informe.html) compara las reglas anteriores y la política ajustada sobre los mismos repartos. El [registro por mano](runs/cash-100-20261128-1015703035897530521/resultados.json) incluye los aportes, los stacks, las acciones y el resultado neto.

El [informe de apuestas por valor](runs/ajuste-cash-20261128/informe.html) permite consultar las aperturas por mano y posición a 10 y 20 BB. Incluye cinco tamaños o acciones postflop, el diagnóstico de la sesión de 500 manos, la validación en 105.216 manos de práctica y las 96 respuestas de Jev evaluadas sobre decisiones nuevas. La política `tuned` incorpora los tamaños validados y estima la fuerza de la mano frente a los rangos de apuesta y continuación. `tuned-jev` aplica además el peso del modelo seleccionado en la calibración, actualmente cero. Para regenerar el informe desde los resultados guardados ejecuta `python3 -m experiments.tuning_report`.

La [prueba de Jev solo postflop con rivales nuevos](runs/postflop-nuevos-20261128/informe.html) compara las reglas locales con el asesor a 10 y 20 BB y por perfil de rival. Incluye la sesión continua de 500 manos con entradas de 100.000 COP ficticios, el detalle de recompras y el costo real de API. Para reconstruir el informe desde los resultados guardados, ejecuta `python3 -m experiments.postflop_report`.

El [informe de Jev y la lectura de rivales a 10 y 20 BB](runs/mejoras-jev-20261128/informe.html) reúne la comparación de manos completas, las continuaciones de decisiones mixtas y la validación en mesas independientes con mayoría recreacional. Los archivos JSON enlazados contienen los resultados y los intervalos para su análisis.

El [estudio de cash con stack corto](runs/estudio-short-stack-20261128/informe.html) documenta las fuentes, las 169 manos por posición y profundidad, la comparación de 9.216 manos locales y la prueba controlada de Jev. Para repetir la evaluación de manos completas sin costo de API usa `python3 -m experiments.short_stack_study --output /tmp/evaluacion-stack-corto.json`.

El [informe del piloto de 800 manos](runs/piloto-800-20261128/informe.html) reúne resultados por ocupación, costo, ejemplos de decisiones, matriz de equity y sensibilidad a la profundidad y la comisión. Los [resultados por reparto](runs/piloto-800-20261128/repartos.csv) permiten analizar la comparación por separado.

La [sesión de 500 manos en pesos simulados](runs/cash-cop-500-20261128/informe.html) muestra qué ocurre al conservar fichas entre manos y jugar contra rivales que consideran sus cartas. Jev entra con 100.000 COP y repone ese importe al quedarse sin fichas. El máximo por entrada es de 300.000 COP y las ciegas son de 5.000/10.000 COP. El [CSV por mano](runs/cash-cop-500-20261128/manos.csv) separa el saldo acumulado de los aportes.

```sh
python3 -m unittest discover -v
python3 -m display.validate
python3 -m strategy.benchmark --match --seeds 1000
```

El último comando mide la referencia local de reglas. El modo de pago requiere `--live-jev` y un límite explícito de llamadas. El diagnóstico por turnos y la comparación por repartos con rotación de asientos están documentados en [la guía de evaluación](strategy/README.md). Los resultados de juego caracterizan exclusivamente los rivales y configuraciones ensayados.
