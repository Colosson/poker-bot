# Comentarios de Mateo

Revisión de cómo decide Jev al jugar póker: qué falla y el paso a paso para corregirlo.

- **Fecha:** 30 de noviembre de 2026.
- **Código revisado:** rama `main`, commit `5899165`. Los números de línea enlazados corresponden a ese commit.
- **Historial:** la primera revisión se hizo sobre el commit `36d72aa`. Esta versión incorpora los siete commits siguientes: dos corrigieron los hallazgos B2 y B6, y los demás añadieron la directiva `call_verdict` y el revisor, que se analizan en B13 y B14.
- **Alcance:** la decisión de juego, es decir, qué acción tomar y de qué tamaño. No se revisaron el panel, el despliegue ni el ayudante que captura la pantalla.
- **Estado:** nada de lo propuesto está implementado todavía.

**Términos.** BB es la ciega grande. BB/100 son las ciegas grandes ganadas por cada 100 manos. Equity es la parte del bote que una mano gana en promedio. Pot odds es el precio de pagar: lo que hay que poner dividido entre el bote final.

## Cómo usar este documento

1. Leer el [resumen](#resumen).
2. Aplicar los [pasos](#pasos) en orden. Cada paso indica el archivo y la línea de cada cambio y trae un criterio para darlo por terminado.
3. Validar cada cambio como indica [Cómo validar cada cambio](#validar) antes de pasar al siguiente.
4. Marcar la casilla del paso en la [lista](#pasos) cuando cumpla su criterio.

Cada paso remite a los hallazgos que lo motivan, que están en [Lo que se encontró](#hallazgos). Las cifras se pueden rehacer con la configuración del [anexo](#anexo). Lo que quedó sin comprobar está en [Lo que no se pudo verificar](#limites).

## Resumen

1. **El fallo principal no está en el texto del prompt. Está en quién decide.** En PPPoker, Jev elige la jugada a partir de una captura y una lista de reglas escritas. Los datos archivados del proyecto muestran que Jev no calcula por su cuenta: aplica los números que recibe. Con los números que recibe hoy juega pasivo. En la sesión archivada de 500 manos no apostó ni subió una sola vez.
2. **El proyecto ya tiene un motor local que calcula rangos, precio y tamaños.** En esas mismas 500 manos, las reglas locales ganaron. En PPPoker ese motor casi no se usa.
3. **La corrección de fondo es invertir los papeles.** El motor local calcula la acción y el tamaño. Jev lee la mesa (posición, rivales, palos) y, como mucho, elige entre las acciones que el motor ya dio por válidas.
4. **El motor local también tiene fallos medidos.** No se adapta al rival, está calibrado solo para 10 y 20 BB, y estima la equity con poca precisión.
5. **Los commits más recientes no cambian el diagnóstico.** Añaden una directiva de precio que nunca llega a calcularse y un segundo modelo que revisa a Jev con más reglas escritas. Ninguno de los dos calcula.

Errores concretos para tener presentes desde el principio:

- **Jev sigue mecánicamente los números que recibe** (hallazgo A3). En la sesión archivada nunca se retiró cuando la equity que le dieron cubría el precio, y solo pagó 2 veces de 389 cuando no lo cubría. Por eso se retiró con AK 4 de 5 veces: en la mano 4, por ejemplo, recibió una equity de 0,27 contra un precio de 0,42. Lo atienden el [paso 2](#paso-2) y el [paso 5](#paso-5).
- **La directiva `call_verdict` no se calcula nunca y, si se calculara, daría órdenes equivocadas** (hallazgo B13). Con el orden de las líneas corregido mandaría retirarse con el 97 % de las manos cuando el bote está sin abrir, AK de distinto palo incluida, y con un full después del flop. La quita el [paso 1](#paso-1), punto 1.7.
- **Ya corregidos:** la guía del motor que no le llegaba a Jev en el 94 % de las manos (hallazgo B2, commit `2798899`) y la posibilidad de retirarse pudiendo pasar gratis (hallazgo B6, commit `3835c35`).

## Pasos

- [ ] [Paso 1](#paso-1). Corregir los errores puntuales del código de PPPoker.
- [ ] [Paso 2](#paso-2). Hacer que en PPPoker decida el motor local.
- [ ] [Paso 3](#paso-3). Completar y verificar los datos que se leen de la mesa.
- [ ] [Paso 4](#paso-4). Elegir el tamaño de apuesta según el stack y la situación.
- [ ] [Paso 5](#paso-5). Redefinir el papel de Jev y su prompt.
- [ ] [Paso 6](#paso-6). Motor: adaptarse a lo que hace cada rival.
- [ ] [Paso 7](#paso-7). Motor: calibrar el juego con más de 30 BB.
- [ ] [Paso 8](#paso-8). Motor: rangos de all-in o retirada con stack corto.
- [ ] [Paso 9](#paso-9). Motor: estimar la equity con más precisión.
- [ ] [Paso 10](#paso-10). Darle peso a la opinión de Jev solo si los datos lo respaldan.
- [ ] [Paso 11](#paso-11). Puesta en marcha en PPPoker, primero en modo consejo.

Los pasos 1 a 5 arreglan PPPoker. Los pasos 6 a 9 mejoran el motor local.

<a id="hallazgos"></a>
## Lo que se encontró

### A. Jev decidiendo solo

**A1. Sesión archivada de 500 manos** ([resultado.json](../runs/cash-cop-500-20261128/resultado.json), [informe](../runs/cash-cop-500-20261128/informe.html)). Mesa de 6 jugadores, ciegas 5.000/10.000 COP, rake del 5 %. Jev elegía entre las acciones legales.

| Quién decide | Resultado | BB/100 | Apuestas o subidas |
|---|---|---|---|
| Jev | −919.750 COP | −18,4 | 0 en 859 ocasiones |
| Reglas locales | +2.775.083 COP | +55,5 | 92 en 709 ocasiones |

Las reglas locales jugaron las mismas barajas, en el mismo asiento y contra los mismos rivales.

**A2. Qué hizo Jev antes del flop con manos fuertes** en esa sesión ([manos.csv](../runs/cash-cop-500-20261128/manos.csv)):

| Mano | Qué hizo |
|---|---|
| AK | Se retiró 4 de 5 veces |
| AQ | Se retiró 7 de 10 veces |
| 99 | Se retiró 3 de 5 veces |
| KK | La tuvo 5 veces: siempre pagó, nunca subió |

**A3. El patrón es mecánico** ([decisiones-comparadas.json](../runs/cash-cop-500-20261128/decisiones-comparadas.json)). En las 571 decisiones con precio, Jev comparó dos números que el programa le dio: la equity contra manos al azar y las pot odds.

| Situación | Casos | Qué hizo Jev |
|---|---|---|
| Equity mayor o igual que las pot odds | 182 | Nunca se retiró |
| Equity menor que las pot odds | 389 | Pagó solo 2 veces |

Ejemplo, mano 4: AK, primero en hablar. Recibió equity 0,27 (contra cinco manos al azar) y pot odds 0,42. Se retiró.

Conclusión: Jev juega tan bien como los números que recibe. Si ningún número justifica subir, no sube.

**A4. Estudio de apostar o pasar** ([calibracion-consejo.json](../runs/ajuste-cash-20261128/calibracion-consejo.json)). En las 216 decisiones donde el motor local apostaba el 82 % de las veces, apostar valía +1,30 BB más que pasar. Jev le dio a apostar un 34 % de probabilidad. El peso óptimo calculado para la opinión de Jev fue 0 % en los dos grupos estudiados. Un prompt con más contexto subió ese 34 % a 41 % en 44 decisiones nuevas, lejos del 94 % del motor ([sombra-desglose.json](../runs/ajuste-cash-20261128/sombra-desglose.json)).

### B. Cómo decide Jev hoy en PPPoker

Archivos: [pppoker/vision.py](../pppoker/vision.py), [pppoker/jev_vision.py](../pppoker/jev_vision.py) y [pppoker/reviewer.py](../pppoker/reviewer.py).

**B1.** Jev recibe la captura, un contexto leído por OCR y un prompt largo de reglas. Elige entre los botones visibles. El motor local solo aporta el campo `local`: clase de mano y equity contra manos al azar. Desde el commit `9232596`, un segundo modelo puede cambiar la acción que eligió Jev (hallazgo B14).

**B2. Corregido en el commit `2798899`.** La equity del campo `local` no llegaba para el 94 % de las manos: se buscaba con la clase (`"AKo"`) en una función que espera dos cartas, y el error quedaba oculto. Solo funcionaba con parejas. Ahora se lee de la tabla por clase ([local_strategy.py:37](../pppoker/local_strategy.py#L37)) y hay una prueba con 87o.

**B3. La posición no se usa.** Se le pregunta a Jev en la misma llamada en la que decide ([jev_vision.py:137](../pppoker/jev_vision.py#L137)), así que llega tarde. Por eso [vision.py:92](../pppoker/vision.py#L92) llama al motor sin posición y la frecuencia de apertura nunca se calcula.

**B4.** Las respuestas sobre proyecto de color, proyecto de escalera y mesa de un solo palo se guardan en el registro ([jev_vision.py:171](../pppoker/jev_vision.py#L171)). No cambian la decisión.

**B5. Tamaños fijos.** Toda apuesta es de 2/3 del bote y toda subida es 3x ([vision.py:150](../pppoker/vision.py#L150)). No dependen del stack ni de la mano. Con 10 BB, una subida 3x compromete entre un tercio y casi todo el stack.

**B6. Corregido en el commit `3835c35`.** Nada impedía retirarse cuando se podía pasar gratis: PPPoker muestra "Fold" junto a "Check" y el programa hacía clic en lo que eligiera el modelo. Ahora, si pasar es gratis, "Fold" no se ofrece ni a Jev ni al revisor ([vision.py:69-72](../pppoker/vision.py#L69-L72)), y hay una prueba que lo comprueba ([test_vision.py:95](../pppoker/test_vision.py#L95)).

**B7. Datos que el motor necesita y hoy no se leen:**

- cuántos jugadores recibieron cartas y cuántos rivales siguen en la mano;
- los stacks de los rivales ([vision.py:90](../pppoker/vision.py#L90) calcula la profundidad solo con el stack propio);
- quién subió y cuánto;
- el palo exacto de las cartas comunitarias ([board.py:41](../pppoker/board.py#L41) solo distingue rojo y negro; [suit.py](../pppoker/suit.py) clasifica el palo, pero nadie lo usa);
- qué hizo el héroe antes en la misma mano.

**B8. Reglas del prompt que chocan con el juego de stack corto** ([jev_vision.py:73-110](../pppoker/jev_vision.py#L73-L110)):

- "Do NOT fold ... any pocket pair (22+) ... even facing a normal-sized bet". Con 10 a 30 BB, pagar una subida con una pareja baja rara vez compensa: no quedan fichas detrás para cobrar cuando liga el trío. Esto es teoría conocida, no se midió aquí.
- No hay regla para ir all-in o retirarse con 10 BB.
- La única regla de precio es la directiva `call_verdict`, que no llega a Jev y usa un dato equivocado (hallazgo B13).
- Unas reglas piden no retirarse y otras piden cerrarse mucho con varios rivales. Jev no tiene cómo saber cuál pesa más.

**B9. Lectura de cartas:**

- [card_reader.py:25-29](../pppoker/card_reader.py#L25-L29). Un 10 leído como "1O" se convierte en una dama: "1Os" termina como "Qs". El cambio de O por Q se hace antes que el de "1O" por "10".
- [card_reader.py:70](../pppoker/card_reader.py#L70). `hand_summary` ordena por letra. AK sale "KA", KQ sale "QK" y AT sale "TA".
- [local_strategy.py:26](../pppoker/local_strategy.py#L26). Si no se lee el palo, la mano se trata como de distinto palo.

**B10.** [auto.py:239-252](../pppoker/auto.py#L239-L252). Con `--vision`, cuando el bucle de visión termina por el archivo de parada, el programa sigue y arranca también el bucle normal. Ese bucle falla porque el lector no está implementado ([reader.py:49](../pppoker/reader.py#L49)).

**B11.** Por lo mismo, la ruta que sí decide con el motor (`auto.py` sin `--vision`) no funciona: `read_pppoker` siempre responde `CalibrationRequired`.

**B12.** [requirements.txt](../requirements.txt) solo declara Pillow. [suit.py](../pppoker/suit.py) importa numpy.

**B13. La directiva `call_verdict` no se calcula nunca y, si se calculara, daría órdenes equivocadas.** Se añadió en el commit `6fc049f`. El revisor del commit `9232596` también tiene orden de seguirla.

- No se calcula. [vision.py:95-107](../pppoker/vision.py#L95-L107) lee `call_pot_odds`, pero ese dato se calcula después, en [vision.py:108-110](../pppoker/vision.py#L108-L110). La condición nunca se cumple. Se comprobó ejecutando `vision_turn` con una mesa de prueba: el contexto que recibe Jev trae `call_pot_odds` y `local`, pero no `call_verdict`.
- Si se corrige el orden, compara las pot odds con la equity de antes del flop contra manos al azar. Es la misma comparación que produjo la sesión pasiva del hallazgo A3. Con el bote sin abrir (pagar 1 BB con 1,5 BB en el bote, precio 0,40) ordenaría FOLD con el 97 % de las manos, incluidas AKo, AQ y KQs. Solo se salvan AA, KK, QQ, JJ, TT, 99 y AKs.
- Después del flop usa esa misma equity de antes del flop, sin mirar la mesa. Con 72o y full en una mesa 7-7-2 ordenaría FOLD ante una apuesta de medio bote. Con una pareja de doses que ligó trío ordenaría FOLD ante una apuesta del bote.
- El prompt le pide a Jev seguirla "strictly" ([jev_vision.py:106-109](../pppoker/jev_vision.py#L106-L109)).

**B14. El revisor añade un segundo modelo con más reglas escritas.** Desde el commit `9232596`, después de que Jev elige, [reviewer.py](../pppoker/reviewer.py) envía el contexto en texto a un modelo de OpenAI (`gpt-6.2-astra`), que responde "OK" o cambia la acción ([vision.py:118-132](../pppoker/vision.py#L118-L132)).

- Ve los mismos datos incompletos que Jev (B7) y no ve la captura. Tampoco calcula.
- Sus reglas chocan entre sí igual que las del prompt: "call only when the hand's equity exceeds the pot odds" y "do not fold pairs, big aces ... to normal-sized bets" ([reviewer.py:18-29](../pppoker/reviewer.py#L18-L29)). La equity que recibe es contra manos al azar.
- Su cambio se aplica con una sola comprobación: que la acción esté entre las ofrecidas.
- Añade una segunda llamada en serie por decisión, con espera de hasta 15 segundos, además de la de Jev, de hasta 25.
- Está activo por defecto. Se apaga con `PPOKER_REVIEW=0`. Sin clave de OpenAI se omite y solo queda anotado en el registro.
- El estado de cada mano sale a un segundo servicio externo.
- En el repositorio no hay ninguna medición de si mejora o empeora el resultado.

### C. El motor local

Archivos: [tuned_policy.py](../tuned_policy.py), [cash_strategy/short_stack.py](../cash_strategy/short_stack.py), [cash_strategy/ranges.py](../cash_strategy/ranges.py) y [strategy/policy.py](../strategy/policy.py).

**C1. No se adapta al rival.** Prueba mano a mano contra rivales extremos: 4.000 manos por caso, rake del 5 % con tope de 3 BB, stacks reiniciados en cada mano. Resultado del motor en BB/100:

| Rival de prueba | 10 BB | 20 BB | 30 BB |
|---|---|---|---|
| Va all-in siempre | −80,4 | −52,2 | −49,6 |
| Apuesta el bote siempre | −64,9 | −57,0 | −85,0 |
| Juega al azar | −20,0 | +6,5 | +12,8 |
| Paga todo y nunca sube | +104,4 | +186,3 | +138,3 |

El margen de error va de ±4 a ±11. Retirarse en todas las manos costaría −75. Contra el rival que va all-in siempre, el motor rinde igual que no jugar.

Causa: el motor supone un rango fijo y fuerte para quien sube o apuesta ([ranges.py:45-52](../cash_strategy/ranges.py#L45-L52), [tuned_policy.py:80](../tuned_policy.py#L80)) y nunca lo corrige con lo que el rival hace. Las lecturas de rivales existen ([opponent_reads.py](../cash_strategy/opponent_reads.py)), pero `decide_tuned` solo las adjunta como dato informativo ([tuned_policy.py:152](../tuned_policy.py#L152)).

Ejemplo medido. Héroe en la ciega grande con 10 BB, all-in de la ciega pequeña, rake incluido:

| Si el rival va all-in con... | es rentable pagar con... |
|---|---|
| el 15 % de sus manos | el 7,5 % de las manos |
| el 30 % | el 14,6 % |
| el 50 % | el 29,3 % |
| el 70 % | el 40,9 % |
| el 100 % | el 59,3 % |

El motor paga siempre con el 7,4 %. Acierta solo si el rival va all-in con cerca del 15 % de sus manos.

**C2. Está calibrado para 10 y 20 BB, pero la partida se juega casi siempre a otra profundidad.** Sesión simulada de 3.000 manos, entrada de 10 BB y recompra al quedarse sin fichas:

- el héroe empezó el 57 % de las manos con más de 30 BB;
- el 49 % de sus decisiones pasó por las ramas "deep" y "legacy", las menos estudiadas ([short_stack.py:203](../cash_strategy/short_stack.py#L203));
- el tamaño de apuesta validado se aplicó 0 veces en 1.575 decisiones después del flop. Solo se activa si la profundidad inicial es exactamente 10 o 20 BB ([value_sizing.py:75](../value_sizing.py#L75)), y solo 1 de sus 16 casillas tiene un tamaño elegido ([value_sizing_parameters.json](../value_sizing_parameters.json)).

**C3. La equity se estima con pocas simulaciones.**

- Después del flop usa 72 ([practice.py:465](../practice.py#L465), [pppoker/auto.py:104](../pppoker/auto.py#L104)). Frente a una referencia de 6.000, en 150 situaciones contra un rival: error medio de 4,4 puntos, 9 puntos o más en uno de cada diez casos, máximo de 16,1.
- Antes del flop, contra un rango supuesto, usa 192 ([short_stack.py:133](../cash_strategy/short_stack.py#L133)). Ejemplo: a A8s le calcula 47,7 % cuando tiene 38,8 %, y a ATs le calcula 40,6 % cuando tiene 44,2 %. Resultado: paga un all-in con A8s y se retira con ATs.

Varios umbrales del motor son de 3 a 6 puntos (por ejemplo [tuned_policy.py:140](../tuned_policy.py#L140)). El error es del mismo tamaño que el umbral.

**C4.** La apuesta por valor se decide con la equity contra manos al azar ([strategy/policy.py:115-116](../strategy/policy.py#L115-L116)), no contra las manos que de verdad pagan. No se midió cuánto cuesta. Un indicio: contra un rival que paga todo, mano a mano con 100 BB, el motor gana +143,7 BB/100 y pasa en 2 de cada 3 turnos después del flop.

**C5.** Con 10 BB el motor abre subiendo a 2 BB con casi todo su rango. Solo va all-in con 8 BB o menos, o hasta 11 BB con 66 a TT, AQo y AKo, o si alguien entró pagando ([short_stack.py:95-96](../cash_strategy/short_stack.py#L95-L96)). No se comparó con los rangos de equilibrio de all-in o retirada. Queda para el [paso 8](#paso-8).

**C6. Lo que funciona.** Contra rivales pasivos el motor ganó en todas las pruebas. En 1.000 sesiones simuladas de 1.000 manos contra la mesa de práctica ganó +50,6 BB/100 de media, sin rake y con margen de ±1,8. Las 230 pruebas automáticas del proyecto pasan.

## Paso a paso

<a id="paso-1"></a>
### Paso 1. Corregir los errores puntuales

Motivo: hallazgos B2, B6, B9, B10, B12 y B13.

- **1.1 Hecho** en el commit `2798899`: la equity por clase de mano ya se lee de la tabla ([local_strategy.py:37](../pppoker/local_strategy.py#L37)). Queda ampliar la prueba a una mano del mismo palo, por ejemplo AKs.
- **1.2** [pppoker/card_reader.py:25-29](../pppoker/card_reader.py#L25-L29). Cambiar primero "1O" y "lO" por "10" y tratar después la O suelta. Añadir pruebas con "1Os", "lOh" y "Qs".
- **1.3** [pppoker/card_reader.py:70](../pppoker/card_reader.py#L70). Ordenar por rango con `table.engine.RANKS`. Mejor aún: enviar la clase de mano ("AKo") y quitar `hand_summary`.
- **1.4** [pppoker/auto.py:239](../pppoker/auto.py#L239). Salir después de `run_vision`, o poner el resto en un `else`.
- **1.5 Hecho** en el commit `3835c35`: cuando pasar es gratis, "Fold" ya no se ofrece ([vision.py:69-72](../pppoker/vision.py#L69-L72)).
- **1.6** [requirements.txt](../requirements.txt). Añadir numpy si se va a usar `suit.py` (paso 3.2).
- **1.7** Directiva `call_verdict` ([vision.py:95-107](../pppoker/vision.py#L95-L107), [jev_vision.py:106-109](../pppoker/jev_vision.py#L106-L109)). Quitarla del contexto y del prompt hasta que el veredicto lo calcule el motor (paso 2). No basta con corregir el orden de las líneas: ver B13.

**Criterio:** las pruebas nuevas pasan y las 230 actuales siguen pasando.

<a id="paso-2"></a>
### Paso 2. Hacer que en PPPoker decida el motor local

Motivo: hallazgos A1 a A4, B1, B11, B13 y B14.

```
Hoy:    captura → OCR → Jev decide → clic
Nuevo:  captura → lectura de la mesa → el motor decide acción y tamaño → comprobaciones → clic
```

- **2.1 Implementar `read_pppoker`** ([pppoker/reader.py](../pppoker/reader.py)). El contrato de la vista ya está escrito en ese archivo. De dónde sale cada dato:

  | Dato | Origen |
  |---|---|
  | Ciegas, ante, bote, importe a pagar | OCR, ya existe ([parse.py](../pppoker/parse.py)) |
  | Cartas del héroe con palo | OCR ampliado, ya existe ([card_reader.py](../pppoker/card_reader.py)) |
  | Cartas comunitarias con palo | OCR más clasificador de palo (paso 3.2) |
  | Stack del héroe | OCR, ya existe (`parse.hero_stack`) |
  | Botón y posición | Marcador "D" (`parse.dealer_button`) y geometría de los asientos |
  | Rivales en la mano, stacks y apuestas | OCR por zona de asiento |
  | Quién subió | Apuestas por asiento |
  | Acciones previas del héroe | Memoria del propio programa (paso 3.5) |

  Si un dato no se puede leer por OCR, pedírselo a Jev como pregunta cerrada, igual que hoy se pregunta la posición, pero en una llamada de lectura anterior a la decisión. Una llamada tarda hasta unos 5 segundos ([jev-comparison.json](../runs/jev-comparison.json)). Cabe una por turno; dos es arriesgado. Hoy ya son dos en serie: Jev y el revisor (B14).

- **2.2 Lectura mínima**, mientras no haya lectura por asiento. Con la posición, el número de jugadores, el número de rivales en la mano, el bote, el importe a pagar y el stack propio se puede armar una vista válida con estos supuestos:
  - los rivales tienen al menos el stack del héroe;
  - quien subió ocupa una posición media, si no se sabe cuál;
  - la apuesta que se enfrenta es el importe a pagar más lo que el héroe ya puso en esa calle;
  - el menú de subidas se arma como en [table/engine.py](../table/engine.py): mínima, medio bote, bote y all-in.

  Guardar en el registro qué datos fueron supuestos.

- **2.3 Decidir con `decide_tuned`** ([tuned_policy.py:146](../tuned_policy.py#L146)), como ya hace [pppoker/auto.py:104](../pppoker/auto.py#L104). Devuelve la acción, el peso de cada acción y el tamaño propuesto.

- **2.4 Medir cuánto se pierde con la lectura mínima** antes de usarla en PPPoker. En el simulador: tomar la vista completa, reducirla a lo que lee PPPoker, reconstruirla con 2.2 y comparar la decisión con la de la vista completa.

- **2.5 Comprobaciones antes del clic.** Si alguna falla, no hacer clic y dejar solo la recomendación:
  - falta una carta del héroe o alguna no tiene palo;
  - hay cartas repetidas, o el número de comunitarias no es 0, 3, 4 o 5;
  - el importe a pagar supera el stack, o el bote es menor que las ciegas;
  - la segunda lectura no coincide con la primera (esta ya existe).

**Criterio propuesto para 2.4:** la misma familia de acción (retirarse, pasar, pagar o subir) en al menos el 95 % de los turnos, y una diferencia de resultado dentro del margen de error en 200.000 manos con repartos duplicados.

<a id="paso-3"></a>
### Paso 3. Completar y verificar los datos de entrada

Motivo: hallazgos B3, B4 y B7.

- **3.1** Posición y rivales antes de decidir (paso 2.1). Regla local de control: si antes del flop aparece "Check", el héroe está en la ciega grande.
- **3.2** Palos de las comunitarias. Conectar [suit.py](../pppoker/suit.py) a [board.py](../pppoker/board.py), o usar la baraja de cuatro colores si el cliente la ofrece. Validar con capturas reales etiquetadas a mano. Sin palos, el motor no ve colores ni proyectos.
- **3.3** Profundidad efectiva: el menor entre el stack del héroe y el mayor stack de los rivales que siguen en la mano. Hoy solo cuenta el stack propio.
- **3.4** Ante. El lector ya lo extrae ([parse.py](../pppoker/parse.py)). El motor no maneja ante. Sumarlo al bote de la vista para que el precio sea correcto.
- **3.5** Memoria de la mano. Detectar mano nueva cuando cambian las cartas del héroe. Guardar las acciones del héroe y las de los rivales vistas en cada turno. Pasarlas como `preflop_history` y `pressure_history`. El motor ya las usa ([short_stack.py:67](../cash_strategy/short_stack.py#L67), [tuned_policy.py:114](../tuned_policy.py#L114)).
- **3.6** Confirmar con capturas si "Pot:" incluye las apuestas de la calle en curso. La fórmula de pot odds de [vision.py:109](../pppoker/vision.py#L109) lo da por hecho.

**Criterio propuesto para 3.2:** 99,5 % de cartas correctas en las capturas etiquetadas.

<a id="paso-4"></a>
### Paso 4. Elegir el tamaño según el stack y la situación

Motivo: hallazgo B5.

Sustituir los tamaños fijos de [vision.py:150](../pppoker/vision.py#L150) por el que da el motor (`raise_target`).

- **4.1** Traducir el tamaño a un botón: elegir el preajuste más cercano al importe del motor entre los que muestre PPPoker ("1/3", "1/2", "2/3", "Pot", "2x", "2.5x", "3x", "4x"). Guardar en el registro el importe pedido y el pulsado.
- **4.2** Si el importe del motor es el stack completo, o más del 90 % del stack, pulsar All-in. El 90 % es un valor inicial; ajustarlo en la validación.
- **4.3** No depender del primer preajuste disponible ([vision.py:194](../pppoker/vision.py#L194)). Si no aparece el elegido, usar el siguiente más cercano por importe.

<a id="paso-5"></a>
### Paso 5. Redefinir el papel de Jev y su prompt

Motivo: hallazgos A3, A4, B8, B13 y B14.

- **5.1** Mientras no haya evidencia nueva, Jev no cambia la acción del motor. Es lo que ya hace el simulador: el peso de Jev está en 0 ([tuned_advice.py:145](../tuned_advice.py#L145)).
- **5.2** Jev sigue siendo útil para leer la captura. Sus preguntas deben ser cerradas y de lectura: posición, número de rivales en la mano, quién subió, palo de cada carta comunitaria.
- **5.3** Si se quiere que Jev opine sobre la acción, darle números listos para decidir y pocas opciones:
  - estado: calle, posición, BB efectivas, bote y precio en BB, clase de mano, mano hecha o proyecto, equity contra el rango supuesto del rival, pot odds, número de rivales, y la acción y el tamaño que propone el motor con sus pesos;
  - opciones: solo las acciones a las que el motor da peso;
  - instrucciones: una frase por número que explique qué mide. Sin reglas generales de póker.

  Motivo: Jev sigue los números (A3). Las reglas escritas compiten entre sí y su efecto no se puede medir una por una.
- **5.4** Quitar del prompt las reglas de B8 y la frase de `call_verdict`. El motor ya las cubre con números.
- **5.5** Guardar siempre la respuesta de Jev junto a la del motor, aunque no se use. Con eso se calibra su peso después ([paso 10](#paso-10)).
- **5.6** Tratar al revisor (B14) igual que a Jev. Mientras no haya una medición, dejarlo apagado para el clic (`PPOKER_REVIEW=0`) o registrar su respuesta sin aplicarla. Su efecto se mide en el [paso 10](#paso-10).

<a id="paso-6"></a>
### Paso 6. Motor: adaptarse a lo que hace cada rival

Motivo: hallazgo C1.

- **6.1** Contar por rival. [opponent_reads.py:9](../cash_strategy/opponent_reads.py#L9) ya cuenta ocho frecuencias. Añadir los all-in antes del flop y las subidas sobre otra subida, cada uno con sus oportunidades.
- **6.2** Estimar cada frecuencia con prudencia:

  ```
  frecuencia = (veces + 20 × frecuencia típica) / (oportunidades + 20)
  ```

  Con pocas manos manda la frecuencia típica. Con muchas, lo observado. La frecuencia típica inicial es la del rango fijo actual: 12,4 % de las manos para un all-in desde posición final y 6,2 % desde posición inicial. El 20 es un valor inicial; ajustarlo en la validación.
- **6.3** Antes del flop. Sustituir los rangos fijos ([ranges.py:45-52](../cash_strategy/ranges.py#L45-L52)) por "el X % mejor de las manos", donde X es la frecuencia estimada de esa acción para ese rival. La función `call_equities` ya calcula la equity contra un conjunto de manos.
- **6.4** Después del flop. En [tuned_policy.py:80](../tuned_policy.py#L80) el ancho del rango de quien apuesta es fijo (0,32, o 0,15 ante una subida). Escalarlo con la frecuencia de apuesta observada del rival.
- **6.5** En PPPoker, identificar al rival por su nombre en pantalla, no por el asiento.

**Criterio:** repetir la prueba de C1. Contra "va all-in siempre" y "apuesta el bote siempre", el resultado debe ser positivo después de las primeras 50 manos. Contra la mesa de práctica no debe empeorar ([validación](#validar)).

<a id="paso-7"></a>
### Paso 7. Motor: calibrar el juego con más de 30 BB

Motivo: hallazgos C2 y C4.

- **7.1** Repetir la calibración de tamaños y frecuencias a 40, 60 y 100 BB con el mismo método usado a 10 y 20 ([train_value_sizing.py](../experiments/train_value_sizing.py), [fit_local_frequency.py](../experiments/fit_local_frequency.py)).
- **7.2** [value_sizing.py:75](../value_sizing.py#L75). Aceptar tramos de profundidad en vez de los valores exactos 10 y 20. Por ejemplo, hasta 15 BB usa la casilla de 10 y de 15 a 30 BB usa la de 20. Validarlo antes de activarlo: las casillas se entrenaron solo en 10 y 20.
- **7.3** Revisar el valor contra rivales que pagan todo con stacks profundos: más apuestas por valor con manos medias y tamaños mayores.

**Criterio:** en la prueba "paga todo y nunca sube" a 100 BB, superar con claridad el +143,7 actual sin empeorar contra los otros rivales de prueba.

<a id="paso-8"></a>
### Paso 8. Motor: rangos de all-in o retirada con stack corto

Motivo: hallazgo C5.

- **8.1** Calcular los rangos de equilibrio de all-in o retirada para 2 a 6 jugadores, a 6, 8, 10, 12 y 15 BB, con el rake de la mesa. Método: mejor respuesta iterada o CFR sobre las 169 clases de mano. Antes de usarlos, comprobar que sin rake coinciden con una tabla pública de equilibrio de Nash.
- **8.2** Compararlos con la regla actual en repartos duplicados.
- **8.3** Adoptarlos solo en las profundidades donde ganen.

<a id="paso-9"></a>
### Paso 9. Motor: estimar la equity con más precisión

Motivo: hallazgo C3.

- **9.1** En juego real, usar al menos 3.000 simulaciones por estimación. Tarda décimas de segundo. En el river contra un solo rival, recorrer las 990 manos posibles: el resultado es exacto.
- **9.2** Antes del flop, calcular una sola vez la equity de las 169 clases contra cada rango y guardarla en una tabla, como ya se hace contra manos al azar ([preflop_equity.csv](../strategy/data/preflop_equity.csv)). Con el paso 6.3, los rangos son porcentajes: basta una tabla por cada 5 % de ancho.
- **9.3** En simulaciones masivas se puede mantener 72 por velocidad. La validación final de cada cambio debe hacerse con la precisión del juego real.

**Criterio:** error medio menor de 1 punto frente a la referencia de 6.000.

<a id="paso-10"></a>
### Paso 10. Darle peso a la opinión de Jev solo con datos

Requiere la clave de TypeSafe.

- **10.1** Repetir el estudio "sombra" que ya existe ([tuned_advice.py](../tuned_advice.py)): el motor juega, Jev responde con el prompt nuevo (paso 5.3) y se compara el valor de su respuesta con el del motor.
- **10.2** Darle peso a Jev solo en los grupos de decisiones donde el límite inferior de la ganancia sea mayor que cero. Es la regla que el proyecto ya usa.
- **10.3** Coste de referencia: 893 llamadas costaron 0,036 USD en la sesión archivada.
- **10.4** Medir al revisor con la misma regla: registrar qué habría cambiado y cuánto vale ese cambio frente a la acción del motor. Requiere además la clave de OpenAI.

<a id="paso-11"></a>
### Paso 11. Puesta en marcha en PPPoker

- **11.1** Empezar en modo consejo (`--mode advise`): el programa recomienda y una persona hace clic.
- **11.2** Revisar cada 500 manos:
  - VPIP y PFR (referencia del motor en el simulador: 22 % y 16 %);
  - apuestas y subidas sobre el total de ocasiones (hoy el riesgo es que sea 0);
  - veces que se retiró pudiendo pasar (debe ser 0);
  - all-in pagados y su resultado;
  - turnos sin clic por datos incompletos.
- **11.3** Pasar a clic automático solo con el perfil de club y el consentimiento que ya exige [pppoker/auto.py](../pppoker/auto.py).

<a id="validar"></a>
## Cómo validar cada cambio

- **V1.** Usar la misma partida que la real: 6 jugadores, ciegas 5.000/10.000, entrada de 100.000, tope de 300.000 y el rake del club.
- **V2.** Repartos duplicados. La versión anterior y la nueva juegan las mismas barajas, en los mismos asientos y contra los mismos rivales. Se compara mano a mano.
- **V3.** Tres tipos de rival:
  - a) la mesa de práctica del proyecto ([new_opponents.py](../experiments/new_opponents.py));
  - b) cinco copias de la versión anterior del motor;
  - c) los rivales extremos de C1, como suelo: ningún cambio puede empeorar esos resultados.
- **V4.** Tamaño: al menos 200.000 manos por comparación. Calcular el margen de error en cada corrida y no aceptar diferencias menores que dos veces ese margen.
- **V5.** Reservar semillas que no se usen para ajustar. La confirmación final se hace con ellas.
- **V6.** Un cambio se adopta si mejora con margen contra (a) o (b), no empeora contra el otro y respeta (c).
- **V7.** Los rivales simulados no son personas. Lo que se valide en el simulador hay que confirmarlo con los registros del modo consejo.

<a id="limites"></a>
## Lo que no se pudo verificar

- Cómo responden Jev y el revisor en PPPoker, ni con el prompt actual ni con uno nuevo. En el equipo donde se hizo la revisión no hay clave de TypeSafe ni de OpenAI, y el repositorio no incluye registros de sesiones de PPPoker.
- La lectura de pantalla con capturas reales. No hay capturas en el repositorio.
- Los rangos de equilibrio del paso 8. No se calcularon.
- El coste real de C4 y C5. Son sospechas razonadas, no fugas medidas.
- Los umbrales propuestos (95 %, 90 %, 99,5 %, el 20 del paso 6.2, las 50 manos del paso 6). Son puntos de partida, no valores calibrados.

<a id="anexo"></a>
## Anexo: cómo se hicieron las mediciones

Todas se hicieron en el simulador del proyecto ([table/engine.py](../table/engine.py)), con fichas de práctica. Los guiones no están en el repositorio. Si hacen falta, se pueden añadir a `experiments/`.

**Rivales extremos (C1).** Héroe con `decide_tuned`, temperatura 0,35 y 72 simulaciones. Ciegas 50/100, rake del 5 % con tope de 3 BB, todos los stacks reiniciados a la profundidad indicada en cada mano, 4.000 manos por caso.

- Va all-in siempre: sube al máximo en cada turno. Si no puede subir, paga o pasa.
- Apuesta el bote siempre: apuesta o sube el tamaño del bote en cada turno. Nunca se retira.
- Juega al azar: elige con igual probabilidad entre las acciones del menú.
- Paga todo y nunca sube: paga o pasa siempre.

En mesa de 6 contra cinco rivales iguales el motor quedó en positivo en todos los casos. Contra cinco jugadores que van all-in siempre ganó +14,7 ± 10,3 BB/100 con 10 BB.

**Pagar un all-in (C1).** Para cada una de las 169 clases de mano se estimó la equity con 3.000 simulaciones contra el X % mejor de las manos, ordenadas por equity contra una mano al azar. Precio a 10 BB con rake: 0,474.

**Sesión de profundidades (C2).** 3.000 manos, héroe con `decide_tuned` contra la mesa de práctica (`experiments.new_opponents.session_roster`), ciegas 5.000/10.000, entrada de 100.000, recompra de 100.000 al bajar de una ciega grande, rake del 5 % con tope de 3 BB.

**Precisión de la equity (C3).** 150 situaciones al azar después del flop, estimación con 72 simulaciones frente a 6.000, con la función `_showdown_shares` de [strategy/policy.py](../strategy/policy.py). Antes del flop: `call_equities` de [cash_strategy/ranges.py](../cash_strategy/ranges.py) con 192 frente a 30.000 simulaciones, contra el rango "wide_jam".

**Resultado general (C6).** 1.000 sesiones de 1.000 manos con semillas distintas, héroe con `decide_tuned` contra la mesa de práctica, entrada de 100.000 con ciegas 5.000/10.000, sin rake y sin tope de stack.

**Directiva `call_verdict` (B13).** Se ejecutó `vision_turn` con una mesa de prueba (ciegas 5.000/10.000, bote de 15.000, 10.000 para pagar, héroe con AK) y con funciones simuladas en lugar de Jev y del revisor, y se miró el contexto que recibe Jev. Los veredictos hipotéticos se calcularon con la misma regla de [vision.py:95-107](../pppoker/vision.py#L95-L107) sobre la tabla de equity de las 169 clases.

**Pruebas automáticas.** Las 230 pasan con Pillow y numpy instalados. Con el Python del sistema, sin Pillow, dos módulos de prueba no cargan y una prueba del panel falla.
