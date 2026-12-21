"""Small synthetic animations for release encoding and verification regressions."""

from __future__ import annotations

import hashlib
import json
import tempfile
import unittest
import zipfile
from io import BytesIO
from pathlib import Path
from unittest.mock import patch

from PIL import GifImagePlugin, Image, ImageSequence

if __package__:
    from . import build_release_assets, gif_assets, verify_release_assets
else:
    import build_release_assets
    import gif_assets
    import verify_release_assets


def animation(
    *,
    size=(16, 12),
    delays=(30, 70, 50),
    loop=2,
    color=(16, 201, 225),
    opaque=False,
) -> bytes:
    # Two identical frames followed by a moving colored block. A normal
    # Pillow save_all would merge the first two before the test even ran.
    frame = Image.new("P", size, 3)
    frame.putpalette(bytes((*color, 18, 200, 224, 252, 195, 17, 0, 0, 0)))
    info = {"loop": loop, "background": 3, "transparency": 3}
    out = BytesIO()
    out.writelines(GifImagePlugin.getheader(frame, info=info)[0])
    for i, duration in enumerate(delays):
        frame.paste(0 if opaque else 3, (0, 0, *size))
        x = 1 if i < 2 else 6
        frame.paste(0, (x, 1, x + 8, 9))
        frame.paste(1, (x, 1, x + 3, 6))
        frame.paste(2, (x + 1, 4, x + 4, 7))
        out.writelines(GifImagePlugin.getdata(frame, duration=duration, disposal=2, transparency=3))
    out.write(b";")
    return out.getvalue()


class GifTests(unittest.TestCase):
    def setUp(self):
        directory = tempfile.TemporaryDirectory()
        self.addCleanup(directory.cleanup)
        self.source = Path(directory.name) / "001_test.gif"
        self.source.write_bytes(animation())
        self.output = Path(directory.name) / "result.gif"

    def test_preserves_timing_loop_and_alpha(self):
        for custom in (False, True):
            with self.subTest(custom=custom):
                if custom:
                    result = gif_assets.convert_custom_gif(self.source, self.output)
                    self.assertEqual(result.content_size, 240)
                    self.assertLessEqual(self.output.stat().st_size, 500_000)
                else:
                    gif_assets.convert_gif_optimized(self.source, self.output)
                    self.assertLessEqual(self.output.stat().st_size, self.source.stat().st_size)
                data = self.output.read_bytes()
                with Image.open(BytesIO(data)) as gif:
                    self.assertEqual(gif.size, (240, 240) if custom else (16, 12))
                    self.assertEqual(gif.info["loop"], 2)
                    self.assertEqual(
                        [f.info["duration"] for f in ImageSequence.Iterator(gif)], [30, 70, 50]
                    )
                count = gif_assets.validate_gif(self.source, data, 240 if custom else None)
                self.assertEqual(count, 3)

    def test_only_nearby_colors_merge(self):
        data = animation(color=(16, 200, 224))
        merged = gif_assets.merge_close_colors(data)
        self.assertEqual(merged[13:16], merged[16:19])
        self.assertEqual(merged[19:], data[19:])
        self.assertLessEqual(max(abs(a - b) for a, b in zip(data, merged)), 1)

    def test_rare_shade_does_not_shift_a_large_fill(self):
        data = self.source.read_bytes()
        self.assertEqual(gif_assets.merge_close_colors(data), data)
        palette = [bytes((8, 16, 32)), bytes((10, 16, 32))]
        rare, _ = gif_assets.score_merge(palette, [990, 10], [0, 1])
        common, center = gif_assets.score_merge(palette, [500, 500], [0, 1])
        self.assertLess(rare, 0)
        self.assertGreater(common, 0)
        self.assertEqual(center, bytes((9, 16, 32)))

    def test_no_loop_and_empty_frames(self):
        self.source.write_bytes(animation(loop=None))
        gif_assets.convert_custom_gif(self.source, self.output)
        with Image.open(self.output) as result:
            self.assertNotIn("loop", result.info)
        Image.new("RGBA", (16, 12)).save(self.source)
        gif_assets.convert_custom_gif(self.source, self.output)
        self.assertEqual(gif_assets.validate_gif(self.source, self.output.read_bytes(), 240), 1)

    def test_median_refinement_keeps_dominant_fill(self):
        sample = Image.new("RGB", (3, 1), (30, 40, 50))
        sample.putpixel((2, 0), (51, 64, 72))
        palette = Image.new("P", (1, 1))
        palette.putpalette(bytes((37, 48, 57)))
        self.assertEqual(gif_assets.refine_palette(sample, palette), bytes((30, 40, 50)))

    def test_smoothing_protects_a_one_pixel_line(self):
        image = Image.new("RGBA", (15, 15), (253, 235, 237, 255))
        image.paste((241, 160, 162, 255), (3, 7, 12, 8))
        mask = gif_assets.stroke_mask(image)
        self.assertEqual(mask.getpixel((7, 7)), 255)
        self.assertEqual(mask.getpixel((7, 6)), 0)
        animation = gif_assets.Animation([image], [30], 0)
        data = gif_assets.encode(animation, animation.samples(), 24, 2, flat=True)
        offset = (240 - image.width) // 2
        with Image.open(BytesIO(data)) as gif:
            rendered = gif.convert("RGBA")
            self.assertEqual(rendered.getpixel((offset + 7, offset + 7)), (241, 160, 162, 255))

    def test_optimized_rejects_changed_playback_and_pixels(self):
        for change, message in [
            ({"delays": (30, 70)}, "frame count"),
            ({"delays": (40, 60, 50)}, "duration"),
            ({"loop": 0}, "loop"),
            ({"opaque": True}, "transparency"),
            ({"color": (16, 201, 227)}, "RGB"),
            ({"size": (17, 12)}, "expected"),
        ]:
            with self.subTest(change=change), self.assertRaisesRegex(ValueError, message):
                gif_assets.validate_gif(self.source, animation(**change), None)

    def test_240_rejects_bad_color_even_when_size_and_timing_match(self):
        self.source.write_bytes(animation(color=(230, 10, 30)))
        gif_assets.convert_custom_gif(self.source, self.output)
        self.source.write_bytes(animation())
        with self.assertRaisesRegex(ValueError, "RGB MAE"):
            gif_assets.validate_gif(self.source, self.output.read_bytes(), 240)

    def test_padding_keeps_the_canvas_and_clear_border(self):
        frames = gif_assets.Animation.read(self.source, 192)
        data = gif_assets.encode(frames, frames.samples(), 32, 1)
        self.assertEqual(gif_assets.validate_gif(self.source, data, 192), 3)
        with self.assertRaisesRegex(ValueError, "transparency"):
            gif_assets.validate_gif(self.source, data, 240)

    def test_impossible_limit_does_not_emit_a_degraded_gif(self):
        with (
            patch.object(gif_assets, "CUSTOM_GIF_MAX_BYTES", 1),
            patch.object(gif_assets, "CONTENT_SIZES", (240,)),
            patch.object(gif_assets, "encode", return_value=b"too big"),
            self.assertRaisesRegex(RuntimeError, "cannot meet"),
        ):
            gif_assets.convert_custom_gif(self.source, self.output)
        self.assertFalse(self.output.exists())

    def test_size_check_uses_zip_entry(self):
        with zipfile.ZipFile(BytesIO(), "w") as archive:
            item = {"path": "stickers/001_test.gif", "size": 500_000}
            archive.writestr(item["path"], bytes(500_001))
            with self.assertRaisesRegex(ValueError, "size does not match"):
                verify_release_assets.validate_gifs(archive, [item], custom=True, deep=False)
            item["size"] = 500_001
            with self.assertRaisesRegex(ValueError, "over 500,000"):
                verify_release_assets.validate_gifs(archive, [item], custom=True, deep=False)

    def test_manifest_cannot_disable_custom_checks(self):
        data = self.source.read_bytes()
        item = {
            "path": "stickers/001_test.gif",
            "size": len(data),
            "sha256": hashlib.sha256(data).hexdigest(),
            "content_size": None,
        }
        with zipfile.ZipFile(BytesIO(), "w") as archive:
            archive.writestr(item["path"], data)
            with self.assertRaisesRegex(ValueError, "invalid content size"):
                verify_release_assets.validate_gifs(archive, [item], custom=True, deep=True)
            item["sha256"] = "incorrect"
            with self.assertRaisesRegex(ValueError, "SHA-256"):
                verify_release_assets.validate_gifs(archive, [item], custom=True, deep=True)

    def test_missing_gifsicle_cannot_trigger_a_low_fps_fallback(self):
        with patch.object(build_release_assets, "tool_path", return_value=None):
            for target in ("gif-optimized", "gif-240-500k"):
                with self.subTest(target=target), self.assertRaisesRegex(RuntimeError, "gifsicle"):
                    build_release_assets.require_tools({target})

    def test_ci_requires_both_archives_and_every_sticker(self):
        root = self.source.parent
        entries = [{"id": "001", "path": "stickers/001_test.gif"}]
        (root / "manifest.json").write_text(json.dumps({"name": "test", "stickers": entries}))

        def write_zip(target, items):
            with zipfile.ZipFile(root / f"test-{target}.zip", "w") as archive:
                manifest = {"format": target, "stickers": items}
                archive.writestr("manifest.json", json.dumps(manifest))

        with patch.object(verify_release_assets, "ROOT", root):
            write_zip("gif-optimized", entries)
            with self.assertRaisesRegex(ValueError, "missing GIF archive"):
                verify_release_assets.require_complete_gifs(root)
            write_zip("gif-240-500k", [])
            with self.assertRaisesRegex(ValueError, "source list"):
                verify_release_assets.require_complete_gifs(root)
            write_zip("gif-240-500k", entries)
            verify_release_assets.require_complete_gifs(root)
