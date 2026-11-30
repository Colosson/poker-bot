# Integración con PPPoker (macOS)

Este paquete detecta, captura y (de forma optativa y consentida) hace clic sobre
la ventana del cliente de PPPoker en macOS. Se apoya en un ayudante nativo
(`native/PPPokerScout.swift`) compilado bajo demanda con las herramientas de Xcode.

## Alcance

- **Detección** de la ventana de PPPoker cuando se abre o pasa al frente.
- **Captura** de la ventana externa (ScreenCaptureKit) para reconstruir el estado.
- **Asesor**: muestra la acción que recomienda la política local; la persona hace clic.
- **Clic automático**: solo contra la mesa de práctica local (simulador). Contra una
  mesa real de PPPoker solo está permitido si se activa explícitamente un perfil de
  club conocido y **todas las personas de esa mesa lo consienten**. PPPoker prohíbe
  los bots; usarlo arriesga la cuenta y el saldo.

## Permisos de macOS

Ambos permisos se conceden a la aplicación que **lanza** el ayudante (normalmente
Terminal o iTerm), no al binario del proyecto:

- **Grabación de pantalla** — para `capture`.
  Ajustes del Sistema → Privacidad y seguridad → Grabación de pantalla.
- **Accesibilidad** — para `click`.
  Ajustes del Sistema → Privacidad y seguridad → Accesibilidad.

La detección (`list`, `apps`, `frontmost`) usa `CGWindowList` y no necesita permisos.

## Uso

```sh
# Avisar cuando PPPoker se abra o se cierre
python3 -m pppoker.advisor --watch

# Detectar y listar ventanas (sin permisos)
python3 -m pppoker.scout --apps
python3 -m pppoker.scout --list
python3 -m pppoker.scout --frontmost

# Capturar una vez
python3 -m pppoker.scout --capture /tmp/mesa.png

# Tomar muestras para calibrar el lector
python3 -m pppoker.advisor --calibrate calibracion --count 6 --interval 3
```

## Calibración del lector

`pppoker/reader.py:read_pppoker` es la única pieza que convierte una captura en el
`view` que consumen las políticas (`strategy/` y `cash_strategy/`). Hasta calibrarlo
lanza `CalibrationRequired`. El contrato del `view` está documentado en el docstring
de `reader.py`. Las coordenadas de los botones van en `pppoker/reader.py:pppoker_targets`
desde un perfil de calibración.

Para calibrar: con la mesa de PPPoker visible en cada fase (preflop, flop, turn,
river, con y sin apuesta), ejecuta `--calibrate` y comparte las capturas. El
reconocedor óptico de `display/board.py` se adaptará a ese diseño.
