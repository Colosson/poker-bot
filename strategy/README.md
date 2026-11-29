# Evaluación de las políticas de la mesa local

`python3 -m strategy.benchmark --match --seeds 1000` juega la política local con fichas simuladas en mesas de dos a seis jugadores. Registra bb/100 (ciegas grandes ganadas por cada cien manos), manos completas y cuántas decisiones tomó el héroe. La cantidad de decisiones sirve para presupuestar las llamadas a Jev. Las jugadas que elija Jev pueden cambiar esa cantidad. Para medir una sola ocupación, agrega `--seats 6`.

## Comparación de rendimiento

Con una clave `TYPESAFE_API_KEY` disponible en el entorno o en el almacén local de credenciales del proyecto, `--live-jev` activa llamadas facturables. Por ejemplo, para una prueba pequeña en heads-up se puede ejecutar lo siguiente.

```sh
python3 -m strategy.benchmark --match --seeds 4 --seats 2 --live-jev --max-calls 100
```

La prueba completa usa `--seeds 1000`. Reserva un presupuesto con `--max-calls`, que limita los intentos totales de todas las ocupaciones. El informe conserva el consumo comunicado incluso si una respuesta es inválida e indica cuántas llamadas quedaron sin medición.

Cada semilla identifica un reparto reservado desde 1.000.000. Cada política juega ese reparto completo una vez desde cada asiento con el mismo botón y contra los mismos rivales de referencia. Las decisiones de esos rivales son reproducibles a partir de semilla, asiento, calle y número de acción. `--seed` desplaza el inicio de la muestra reservada para una nueva evaluación. Las pruebas de desarrollo y el diagnóstico por decisión deben usar semillas diferentes.

Para cada reparto se promedian las ganancias de los asientos y se calcula la diferencia Jev menos reglas. Los intervalos usan 1.000 remuestreos de repartos completos. Se publican el intervalo del 95 % y el del 99 % por ocupación para ajustar por las cinco comparaciones. La adopción de Jev por ocupación requiere al menos 1.000 repartos completos y un límite inferior ajustado positivo. Si se agota el presupuesto, el checkpoint conserva el avance y la ocupación incompleta queda sin recomendación. Los resultados caracterizan estos rivales simulados.

El [piloto de 800 manos](../runs/piloto-800-20261128/informe.html) se jugó con el perfil `study` y ciegas de 50/100 fichas, stack de 100 BB y rake del 5 % limitado a 3 BB. El [presupuesto previo](MATCH_BUDGET.md) muestra cómo se estimó su costo. El dinero se limita con `--max-usd` y los intentos con `--max-calls`.

## Diagnóstico de tokens y decisiones

`python3 -m strategy.benchmark --hands 32 --seats 6 --seed 42` selecciona hasta una decisión por reparto y mide los bytes de dos representaciones equivalentes. La versión compacta declara una sola vez los nombres de las columnas de cada asiento. En ambos casos se envían las mismas cartas visibles, posición, tamaño de bote, apuestas, equity estimada, pot odds y opciones legales.

Agrega `--live-jev --max-calls 64` a ese ejemplo para medir tokens reales de los dos formatos y el acuerdo con reglas en exactamente los mismos estados. La variante se alterna en primer y segundo lugar según el reparto. Cada alternativa recibe su propia continuación simulada con reglas idénticas. Este diagnóstico entrega diferencia por decisión. El modo `--match` mide la estrategia a lo largo de manos completas. Fija el formato con `--state-format compact` o `expanded` en la prueba completa.

## Modelo y política local

Preflop, ambas políticas consultan la matriz de las 169 clases de mano contra uno a cinco rivales con cartas uniformes. Posflop comparten una simulación conjunta de cartas que incluye empates. La política pondera cada bote secundario por las fichas elegibles después de la comisión y por los rivales que pueden ganarlo. El valor esperado del call supone que todos pasan después de igualar. También se registran profundidad efectiva y SPR por rival, posición y outs de proyectos directos. Las decisiones se construyen desde `game.view(observer=game.actor)` o desde esos mismos campos leídos en la pantalla del simulador.

El adaptador usa `jev-1.14.0` en `POST /v1/systemone`. Una pregunta `choice` incluye los identificadores de acción que ofrece la mesa. El servidor aplica las reglas ante una respuesta ilegal, un tiempo de espera o confianza inferior al mínimo configurado. Para una respuesta medible, el coste estimado en dólares equivale a `usage.input_tokens × 0.042 / 1_000_000`. La comparación del coste entre formatos se hace con los tokens declarados por la API. [Modelos y precios](https://docs.typesafe.ai/models) · [Referencia de la API](https://docs.typesafe.ai/api/system-one)
