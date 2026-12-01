import os
from PIL import Image
from pppoker.scout import PPPokerScout

im = Image.open(os.environ["SHOT"]).convert("RGB")
blocks = [(1165, 786, 1285, 960), (1295, 786, 1414, 960),
          (1424, 786, 1544, 960), (1554, 786, 1673, 960)]
with PPPokerScout() as scout:
    for i, (x0, y0, x1, y1) in enumerate(blocks):
        # esquina superior-izquierda: el rango (~60x80 del bloque)
        crop = im.crop((x0 + 4, y0 + 4, x0 + 70, y0 + 95))
        crop = crop.resize((crop.width * 8, crop.height * 8), Image.Resampling.LANCZOS)
        crop.save(f"/tmp/rank{i}.png")
        items = scout.ocr(f"/tmp/rank{i}.png")["items"]
        print(f"bloque {i}: {[(t['text'], t['w'], t['h']) for t in items]}")
