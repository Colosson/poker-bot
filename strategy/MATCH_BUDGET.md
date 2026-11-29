# Presupuesto del benchmark de manos completas

La calibración local recorrió 1.000 repartos por ocupación, con 20.000 manos jugadas desde las distintas posiciones. Usó las semillas 73.000–73.999. El experimento comparativo comienza en la semilla 1.000.000. Los turnos se contaron jugando reglas y preparando la solicitud real de Jev en cada decisión del héroe.

El perfil usa ciegas de 50/100 fichas, 100 ciegas grandes de profundidad y una comisión simulada del 5 %, con máximo de 3 ciegas grandes y cobro únicamente si se ve el flop.

| Semillas por ocupación | Manos por política | Turnos del héroe | Millones de tokens estimados | USD estimados | Horas secuenciales a 2,50 s/turno | Horas a 1–5,4 s/turno |
|---:|---:|---:|---:|---:|---:|---:|
| 20 | 400 | 829 | 0.877 | 0.0368 | 0.57 | 0.23–1.24 |
| 50 | 1,000 | 2,061 | 2.180 | 0.0916 | 1.43 | 0.57–3.09 |
| 100 | 2,000 | 4,196 | 4.437 | 0.1863 | 2.91 | 1.17–6.29 |
| 250 | 5,000 | 10,473 | 11.074 | 0.4651 | 7.26 | 2.91–15.71 |
| 1000 | 20,000 | 42,174 | 44.574 | 1.8721 | 29.25 | 11.71–63.26 |

## Desglose por ocupación

Cada celda muestra turnos y USD estimados. Las manos por política equivalen a multiplicar las semillas por el número de asientos. Los intervalos de tiempo anteriores suponen ejecución secuencial. Los cinco procesos independientes pueden solaparse si el proveedor admite las peticiones simultáneas.

| Jugadores | Tokens estimados por turno | 20 semillas | 50 semillas | 100 semillas | 250 semillas | 1.000 semillas |
|---:|---:|---:|---:|---:|---:|---:|
| 2 | 982 | 140 / 0.0058 | 340 / 0.0140 | 705 / 0.0290 | 1,770 / 0.0731 | 7,231 / 0.2983 |
| 3 | 1,024 | 162 / 0.0070 | 408 / 0.0175 | 834 / 0.0358 | 2,124 / 0.0913 | 8,548 / 0.3677 |
| 4 | 1,058 | 171 / 0.0076 | 427 / 0.0190 | 853 / 0.0379 | 2,174 / 0.0966 | 8,617 / 0.3828 |
| 5 | 1,087 | 185 / 0.0085 | 446 / 0.0203 | 899 / 0.0411 | 2,196 / 0.1003 | 8,782 / 0.4010 |
| 6 | 1,118 | 171 / 0.0080 | 440 / 0.0207 | 905 / 0.0425 | 2,209 / 0.1038 | 8,996 / 0.4223 |

## Cómo interpretar el presupuesto

La relación de referencia es de 5.052 tokens declarados por TypeSafe en 6.451 bytes de peticiones compactas del piloto anterior. Se aplicó al tamaño medido de las nuevas peticiones, que incluyen el contexto de apuesta, las probabilidades y el rake. Una trayectoria real de Jev puede cambiar el número de calles y el tamaño de las solicitudes. Las tarifas usadas son US$0,042 por millón de tokens de entrada y salida gratuita. [Modelos de TypeSafe](https://docs.typesafe.ai/models)

El promedio de 2,50 segundos procede de cuatro llamadas reales anteriores. Sus tiempos individuales fueron 0,523, 0,903, 1,074 y 7,486 segundos. La banda de 1–5,4 segundos ilustra cómo se mueve la duración y permite calcular el efecto de otras tasas de servicio.

El límite monetario del ejecutor reserva hasta 65.536 tokens antes de cada POST y libera la diferencia al recibir consumo medido. Una llamada que pierde el acuse conserva la reserva completa de US$0,002753. Un resultado guardado en el checkpoint se reutiliza tras un reinicio. La suma de los límites individuales debe respetar el presupuesto agregado cuando se ejecuten cinco ocupaciones en paralelo.

La diferencia de bb/100 se calcula por reparto, promediando todas las rotaciones de asiento antes de estimar incertidumbre. El informe devuelve el intervalo de bootstrap marginal del 95 % y el del 99 % por ocupación para las cinco comparaciones. El piloto de 20 repartos por ocupación tiene carácter exploratorio. Una recomendación exige al menos 1.000 repartos completos y un intervalo ajustado que excluya cero.

La calibración se reproduce con `python3 -m strategy.benchmark --estimate --calibration-seeds 1000 --profile study`. El informe incluye la huella SHA-256 de la estrategia y el conteo detallado.
