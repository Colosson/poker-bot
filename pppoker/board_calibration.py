"""Capture the current table's board cards for suit labeling (paso 3.2).

Run while the table is visible::

    python3 -m pppoker.board_calibration CARPETA

Each community card is saved as ``card-NNN.png`` (zoomed 4x) together with a
``cards.json`` describing rank/color/position. Label each file by renaming it
to the true card, e.g. ``card-001.png`` -> ``As.png``; the labeled folder feeds
the suit classifier calibration.
"""

import argparse
import json
import sys
from pathlib import Path

from PIL import Image

from .board import board_cards, zoomed_board_cards
from .scout import PPPokerScout


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("folder", type=Path, help="Carpeta donde guardar las capturas")
    args = parser.parse_args()
    args.folder.mkdir(parents=True, exist_ok=True)
    with PPPokerScout() as scout:
        scout.capture("/tmp/pppoker-board-cal.png")
        ocr = scout.ocr("/tmp/pppoker-board-cal.png")
        with Image.open("/tmp/pppoker-board-cal.png") as im:
            image = im.convert("RGB")
        cards = board_cards(image, ocr["items"])
        if len(cards) in (1, 2):
            cards = zoomed_board_cards(image, scout)
        if not cards:
            print("No se detectaron cartas comunitarias; la mesa debe estar visible.")
            return 1
        saved = []
        for index, card in enumerate(cards, start=1):
            x, y = int(card["x"]), int(card["y"])
            crop = image.crop((max(0, x - 10), max(0, y - 10),
                               min(image.width, x + 54), min(image.height, y + 62)))
            crop = crop.resize((crop.width * 4, crop.height * 4), Image.Resampling.LANCZOS)
            path = args.folder / f"card-{index:03d}.png"
            crop.save(path)
            saved.append({"file": path.name, "rank": card["rank"],
                          "suit_color": card["suit_color"], "x": x, "y": y})
        (args.folder / "cards.json").write_text(
            json.dumps(saved, ensure_ascii=False, indent=2))
        print(f"{len(saved)} cartas guardadas en {args.folder}")
        print("Renombra cada archivo al palo real (ej. card-001.png -> As.png).")
    return 0


if __name__ == "__main__":
    sys.exit(main())
