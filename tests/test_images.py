from __future__ import annotations

import io
import unittest

from PIL import Image

from dropline.images import prepare_image


def _encode(image: Image.Image, image_format: str, **kwargs) -> bytes:
    output = io.BytesIO()
    image.save(output, image_format, **kwargs)
    return output.getvalue()


def _decode(data: bytes) -> Image.Image:
    image = Image.open(io.BytesIO(data))
    image.load()
    return image


class PrepareImageTests(unittest.TestCase):
    def test_exif_orientation_six_is_rotated_upright(self) -> None:
        exif = Image.Exif()
        exif[0x0112] = 6
        data = _encode(Image.new("RGB", (400, 200), "red"), "JPEG", exif=exif)

        prepared = _decode(prepare_image(data))

        self.assertEqual(prepared.format, "JPEG")
        self.assertEqual(prepared.size, (200, 400))

    def test_rgba_is_converted_to_rgb(self) -> None:
        data = _encode(Image.new("RGBA", (300, 300), (0, 0, 255, 128)), "PNG")

        self.assertEqual(_decode(prepare_image(data)).mode, "RGB")

    def test_long_edge_is_scaled_to_1568(self) -> None:
        data = _encode(Image.new("RGB", (4000, 3000), "green"), "JPEG")

        self.assertEqual(_decode(prepare_image(data)).size, (1568, 1176))

    def test_short_edge_below_128_is_skipped(self) -> None:
        data = _encode(Image.new("RGB", (600, 100), "white"), "PNG")

        self.assertIsNone(prepare_image(data))

    def test_corrupt_data_is_skipped_without_raising(self) -> None:
        truncated = _encode(Image.new("RGB", (300, 300), "blue"), "JPEG")[:200]

        self.assertIsNone(prepare_image(b"not an image"))
        self.assertIsNone(prepare_image(truncated))
