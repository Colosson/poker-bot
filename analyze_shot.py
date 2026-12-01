import os
from PIL import Image
import numpy as np

im = Image.open(os.environ["SHOT"]).convert("RGB")
a = np.array(im)
for (x, y, name) in [(1559, 797, "A-flop"), (1493, 680, "5-encima"), (1614, 1595, "7-hero")]:
    box = a[max(0, y - 6):y + 56, max(0, x - 8):x + 48]
    r, g, b = box[:, :, 0].astype(int), box[:, :, 1].astype(int), box[:, :, 2].astype(int)
    white = ((r > 210) & (g > 210) & (b > 210)).mean()
    red = ((r > 140) & (r - g > 50) & (r - b > 50)).mean()
    dark = ((r < 90) & (g < 90) & (b < 90)).mean()
    print(f"{name}: blanco={white:.2f} rojo={red:.2f} oscuro={dark:.2f}")

row = a[790:812, 1400:1800]
r, g, b = row[:, :, 0].astype(int), row[:, :, 1].astype(int), row[:, :, 2].astype(int)
white = ((r > 210) & (g > 210) & (b > 210)).sum(axis=0)
print("perfil x (y 790-812):", [int(white[i]) for i in range(0, 400, 20)])
