# Ventana local de práctica en macOS

Desde la raíz del proyecto, `python3 -m native.build` compila con las herramientas de línea de comandos de Xcode e imprime la ruta de `TableHost`. Se requiere macOS 14 o posterior y un SDK de macOS 14.4 o posterior para compilar.

`python3 -m native.smoke` abre una ventana efímera de 1000 × 640 puntos en una sesión gráfica desbloqueada. La prueba usa una mano simulada, lee una captura real de ScreenCaptureKit, emite los eventos de ratón de AppKit, comprueba que la vista los recibió y rechaza un segundo clic basado en la misma captura. También pulsa **Repartir** al finalizar. Mantén la mesa al frente durante la prueba. Si falla la comparación óptica, conserva los dos PNG de esa mano sintética en `native/.build/diagnostics/`.

En macOS 14.4 o posterior el host consulta el inventario de superficies de su propio proceso. En macOS 14.0–14.3 la enumeración de ventanas necesita permiso de grabación de pantalla para la aplicación que inicia el proceso. Si macOS lo solicita, se concede en **Ajustes del Sistema → Privacidad y seguridad → Grabación de pantalla**. El modo `--test` comprueba el permiso previo en esas versiones. Los eventos se despachan directamente a la ventana propia usando AppKit.

## Protocolo

El proceso acepta un objeto JSON por línea en stdin y devuelve una respuesta por línea en stdout. Los fallos tienen `ok: false` y un campo `error` legible. Las coordenadas empiezan en la esquina superior izquierda de la mesa. **Esc** cierra la ventana.

| Operación | Parámetros | Respuesta cuando tiene éxito |
| --- | --- | --- |
| `show` | `png` absoluto, `hand`, `seq` | Versión y número de ventana. El PNG mide 1000 × 640. |
| `capture` | `path` absoluto del PNG de salida | Versión y dimensiones. ScreenCaptureKit captura la ventana identificada por su PID e ID. La muestra física se normaliza a píxeles lógicos. |
| `click` | `x`, `y`, `hand`, `seq` | `click: [x,y]` y versión, una vez recibidos los eventos de presión y liberación. |
| `poll` | Ninguno | Último clic humano pendiente con sus coordenadas y versión, o `click: null`. |
| `quit` | Ninguno | `ok: true` y cierre del proceso. |

Cada clic automático requiere una captura de la revisión actual y la consume. A los 30 segundos la captura caduca. Cambiar la imagen o el foco, o tocar la mesa manualmente, cancela el clic pendiente. Si hay un diálogo o el punto está cubierto por otra ventana, el host devuelve un error. El controlador debe volver a capturar y validar la mano, la secuencia y el botón antes de decidir otra vez.
