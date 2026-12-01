"""Tests for the Jev vision decision module."""

import base64
import os
import unittest

from PIL import Image

from pppoker.jev_vision import encode_image, decide_with_vision


class EncodeImageTests(unittest.TestCase):
    def test_returns_jpg_and_base64(self):
        fmt, data = encode_image(Image.new("RGB", (500, 300), "green"))
        self.assertEqual(fmt, "jpg")
        decoded = base64.b64decode(data)
        self.assertTrue(decoded.startswith(b"\xff\xd8"))  # JPEG magic

    def test_downscales_oversized(self):
        fmt, data = encode_image(Image.new("RGB", (2000, 1000), "white"))
        self.assertEqual(fmt, "jpg")
        # decoded JPEG dimensions should be within 1568
        import io
        with Image.open(io.BytesIO(base64.b64decode(data))) as im:
            self.assertLessEqual(max(im.size), 1568)


@unittest.skipUnless(os.getenv("TYPESAFE_API_KEY") or
                     os.path.isfile(os.path.expanduser("~/.config/poker-practica/typesafe.key")),
                     "Requiere clave de TypeSafe")
class VisionIntegrationTests(unittest.TestCase):
    def test_decides_on_flop_capture(self):
        from credentials import enable_jev
        enable_jev()
        png = "/Users/juansebastiangonzalez/Documents/deepseek-harness/default-workspace/calibracion/flop-163541.png"
        import pathlib
        if not pathlib.Path(png).exists():
            self.skipTest("captura de flop no disponible")
        with Image.open(png) as im:
            receipt = decide_with_vision(im.convert("RGB"),
                                         {"fold": "Fold", "check": "Check", "bet": "Bet"},
                                         timeout=30)
        self.assertIsNotNone(receipt.get("chosen") or receipt.get("fallback"))
        if receipt.get("fallback"):
            self.fail(f"Jev vision falló: {receipt['fallback']}")


if __name__ == "__main__":
    unittest.main()
