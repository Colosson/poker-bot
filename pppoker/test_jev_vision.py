"""Tests for the Jev vision decision module."""

import base64
import os
import unittest

from PIL import Image

from pppoker.jev_vision import encode_image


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


if __name__ == "__main__":
    unittest.main()
