# Ciegas, entrada y comisión del simulador

`Game(6, seed=42, small_blind=50, big_blind=100, buy_in_bb=100, rake_bps=500, rake_cap_bb=3)` crea una mesa de seis jugadores, cada uno con 10.000 fichas iniciales. En este ejemplo, la comisión es del 5 % con tope de 300 fichas por mano. Las fichas enteras permiten expresar importes pequeños usando una ciega grande de 100 fichas. `Game(6, seed=42)` conserva los valores de práctica de 1/2 y 200 fichas con comisión cero.

El parámetro opcional `stacks` permite especificar las fichas de cada asiento para simular profundidades distintas. En `next_hand()`, los jugadores que continúan conservan su saldo y los nuevos o quebrados reciben la entrada configurada. `effective_stack(view, a, b)` calcula el máximo que dos asientos vivos pueden igualarse en la calle actual, contando las fichas que ya apostaron en esa calle.

## Liquidación

1. Se devuelve cualquier apuesta sin igualar. El bote bruto `final_pot` contiene todas las contribuciones restantes, incluidas las de participantes retirados.
2. Una mano que termina preflop cobra cero. Si se repartió flop, el motor aplica el porcentaje a todo el bote bruto. Redondea el cargo a la ficha más cercana, con empates hacia el entero par, y aplica el tope una sola vez. Los topes fraccionarios en BB se convierten a fichas enteras sin exceder el límite indicado.
3. El motor distribuye la comisión entre el bote principal y los secundarios en proporción a su tamaño. Asigna cualquier ficha faltante a los botes con mayor resto fraccionario, favoreciendo al principal cuando dos restos son iguales. Cada bote neto se distribuye entre sus ganadores. La primera posición ganadora a la izquierda del botón recibe la ficha impar de un empate.

`small_blind` y `big_blind` en la vista identifican los asientos. `small_blind_amount`, `big_blind_amount`, `buy_in`, `rake_cap` y `rake` expresan fichas. `rake_bps` expresa puntos básicos. Al liquidar una mano, `sum(payouts) + rake == final_pot` y la suma de variaciones de saldo es `-rake`. Las capturas antiguas siguen siendo legibles con su esquema original.

La regla de cobrar a partir del flop y el redondeo al par toman como referencia la documentación de PokerStars. Las tarifas publicadas dependen de la sala, la modalidad, las ciegas y la ocupación. El porcentaje, el tope y la distribución entre botes del ejemplo son supuestos del simulador. [Cálculo de comisión de PokerStars](https://www.pokerstars.com/poker/room/rake/) · [Tablas de Hold’em de GGPoker](https://ggpoker.com/poker-games/texas-holdem/)
