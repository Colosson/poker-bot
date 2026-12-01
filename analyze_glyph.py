import os
from PIL import Image
import numpy as np
from pppoker.scout import PPPokerScout

im = Image.open(os.environ["SHOT"]).convert("RGB")
a = np.array(im)
blocks = [(1165, 786, 1285, 960), (1295, 786, 1414, 960),
          (1424, 786, 1544, 960), (1554, 786, 1673, 960)]
with PPPokerScout() as scout:
    for i, (x0, y0, x1, y1) in enumerate(blocks):
        box = a[y0:y1, x0:x1]
        r, g, b = box[:, :, 0].astype(int), box[:, :, 1].astype(int), box[:, :, 2].astype(int)
        colored = (r > 120) & ((r - g > 40) | (r - b > 40))
        darkish = (r < 120) & (g < 120) & (b < 120)
        glyph = (colored | darkish)
        ys, xs = np.where(glyph)
        if len(xs) == 0:
            print(f"bloque {i}: sin glifo"); continue
        gx0, gy0, gx1, gy1 = xs.min(), ys.min(), xs.max(), ys.max()
        print(f"bloque {i}: glifo bbox ({gx0},{gy0},{gx1},{gy1}) w={gx1-gx0} h={gy1-gy0} rojo={colored.mean():.2f}")
        # aislar el glifo: fondo blanco, glifo negro
        out = np.full_like(box, 255)
        out[colored | darkish] = 0
        crop = Image.fromarray(out[gy0:gy1+1, gx0:gx1+1], "RGB")
        crop = crop.resize((crop.width * 6, crop.height * 6), Image.Resampling.LANCZOS)
        crop.save(f"/tmp/glyph{i}.png")
        items = scout.ocr(f"/tmp/glyph{i}.png")["items"]
        print(f"  OCR glifo: {[(t['text'], t['w'], t['h']) for t in items]}")
