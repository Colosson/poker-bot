import os
from PIL import Image
import numpy as np
im = Image.open(os.environ["SHOT"]).convert("RGB")
a = np.array(im)
blocks = [(1165, 786, 1285, 960), (1295, 786, 1414, 960),
          (1424, 786, 1544, 960), (1554, 786, 1673, 960)]
for i, (x0, y0, x1, y1) in enumerate(blocks):
    box = a[y0:y1, x0:x1]
    r, g, b = box[:, :, 0].astype(int), box[:, :, 1].astype(int), box[:, :, 2].astype(int)
    white = ((r > 210) & (g > 210) & (b > 210)).mean()
    red = ((r > 140) & (r - g > 50) & (r - b > 50)).mean()
    dark = ((r < 90) & (g < 90) & (b < 90)).mean()
    mid = 1 - white - red - dark
    print(f"bloque {i}: blanco={white:.2f} rojo={red:.2f} oscuro={dark:.2f} medio={mid:.2f}")
