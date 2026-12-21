"""Encode and compare GIFs for the two compressed release archives."""

from __future__ import annotations

import subprocess
from dataclasses import dataclass
from io import BytesIO
from itertools import zip_longest
from math import ceil, dist, isqrt, log2
from pathlib import Path
from statistics import median

from PIL import GifImagePlugin, Image, ImageChops, ImageFilter, ImageOps, ImageSequence, ImageStat


CUSTOM_GIF_MAX_BYTES = 500_000
CUSTOM_GIF_SIZE = 240
CONTENT_SIZES = tuple(range(CUSTOM_GIF_SIZE, 159, -8))
MIN_SAMPLED_FRAMES = 60
MAX_SAMPLED_FRAMES = 80
MAX_SAMPLE_DELAY_MS = 60
OPTIMIZED_CHANNEL_ERROR = 1
# Estimated bits saved per one-level channel change required for a merge.
MIN_BITS_PER_CHANGE = 0.6
CUSTOM_MAX_MAE = 8.0


def optimize(data: bytes) -> bytes:
    # Removing "empty" frames can change both the count and the delay sequence.
    result = subprocess.run(
        ["gifsicle", "--careful", "-O3", "-Okeep-empty"],
        input=data,
        capture_output=True,
    )
    if result.returncode:
        raise RuntimeError(f"gifsicle failed: {result.stderr.decode(errors='replace')}")
    return result.stdout


def score_merge(palette: list[bytes], counts: list[int], group: list[int]) -> tuple[float, bytes]:
    """Trade off estimated entropy savings against the number of channels changed."""
    total = sum(counts[i] for i in group)
    center = bytearray()
    changes = 0
    for channel in range(3):
        values = [palette[i][channel] for i in group]
        low, high = min(values), max(values)
        if high - low > 2 * OPTIMIZED_CHANNEL_ERROR:
            return 0, b""
        # A two-level span has just one valid midpoint. For adjacent levels,
        # keep the more frequent value to minimize the number of changes.
        if high - low == 2:
            value = low + 1
        else:
            upper = sum(counts[i] for i in group if palette[i][channel] == high)
            value = high if upper * 2 > total else low
        center.append(value)
        changes += sum(counts[i] for i in group if palette[i][channel] != value)
    saved = sum(counts[i] * log2(total / counts[i]) for i in group)
    return saved - MIN_BITS_PER_CHANGE * changes, bytes(center)


def merge_close_colors(data: bytes) -> bytes:
    """Coalesce near-identical global palette entries, keeping indices intact."""
    # The global table follows the 6-byte signature and 7-byte screen descriptor.
    # Local palettes, transparency indices, delays and compressed frames stay intact.
    if len(data) < 13 or data[:6] not in (b"GIF87a", b"GIF89a"):
        raise ValueError("invalid GIF header")
    if not data[10] & 0x80:
        return data
    count = 2 << (data[10] & 7)
    table = data[13 : 13 + count * 3]
    if len(table) != count * 3:
        raise ValueError("truncated global palette")
    # Use the first frame to prioritize common colors. Only change the global
    # table when the sample actually uses it.
    with Image.open(BytesIO(data)) as gif:
        if gif.mode != "P" or bytes(gif.getpalette()) != table:
            return data
        counts = gif.histogram()
        if "transparency" in gif.info:
            counts[gif.info["transparency"]] = 0

    palette = [table[i : i + 3] for i in range(0, len(table), 3)]
    span = 2 * OPTIMIZED_CHANNEL_ERROR
    remaining = sorted((i for i in range(count) if counts[i]), key=lambda i: -counts[i])
    while remaining:
        first = remaining.pop(0)
        nearby = [
            i
            for i in remaining
            if all(abs(a - b) <= span for a, b in zip(palette[first], palette[i]))
        ]
        group = [first]
        score, center = 0.0, palette[first]
        while nearby:
            # Adding an infrequent shade can shift a whole area of flat color.
            # Stop as soon as the extra savings no longer justify that change.
            options = ((score_merge(palette, counts, group + [i]), i) for i in nearby)
            (new_score, new_center), index = max(options, key=lambda option: option[0][0])
            if new_score <= score:
                break
            score, center = new_score, new_center
            nearby.remove(index)
            remaining.remove(index)
            group.append(index)
        for index in group:
            palette[index] = center
    return data[:13] + b"".join(palette) + data[13 + len(table) :]


def convert_gif_optimized(source: Path, output: Path) -> None:
    original = source.read_bytes()
    candidate = optimize(merge_close_colors(original))
    output.write_bytes(candidate if len(candidate) < len(original) else original)


def resize_frame(frame: Image.Image, size: int) -> Image.Image:
    # Resize RGBA together so transparent pixels don't bleed into the outline.
    return ImageOps.pad(frame.convert("RGBA"), (size, size), Image.Resampling.BICUBIC)


def sample_counts(delays: list[int]) -> list[int]:
    """Only resample long, fast, constant-rate clips. Leave pauses intact."""
    n = len(delays)
    if n <= MAX_SAMPLED_FRAMES or len(set(delays)) != 1 or delays[0] not in (20, 30, 40):
        return []
    duration = sum(delays)
    # Keep more than half the frames so midpoint sampling preserves both
    # endpoints and never skips two successive source frames.
    minimum = max(MIN_SAMPLED_FRAMES, n // 2 + 1, ceil(duration / MAX_SAMPLE_DELAY_MS))
    counts = {(duration * fps + 500) // 1000 for fps in (27, 24, 22, 20, 18)}
    counts.add(MAX_SAMPLED_FRAMES)
    choices = [c for c in counts if minimum < c <= MAX_SAMPLED_FRAMES]
    return sorted(choices, reverse=True) + [minimum]


@dataclass
class Animation:
    frames: list[Image.Image]
    delays: list[int]
    loop: int | None

    @classmethod
    def read(cls, source: Path, size: int) -> Animation:
        frames, delays = [], []
        with Image.open(source) as gif:
            loop = gif.info.get("loop")
            for frame in ImageSequence.Iterator(gif):
                frames.append(resize_frame(frame, size))
                delays.append(frame.info.get("duration", 0))
        return cls(frames, delays, loop)

    def sampled(self, count: int) -> Animation:
        if count not in sample_counts(self.delays):
            raise ValueError(f"invalid sampled frame count: {count}")
        # Take the source frame at each ideal interval's midpoint. Round
        # cumulative boundaries in GIF ticks (10 ms) to avoid timing drift.
        n = len(self.frames)
        frames = [self.frames[(2 * i + 1) * n // (2 * count)] for i in range(count)]
        ticks = sum(self.delays) // 10
        ends = [(i * ticks + count // 2) // count for i in range(count + 1)]
        delays = [10 * (b - a) for a, b in zip(ends, ends[1:])]
        return Animation(frames, delays, self.loop)

    def samples(self) -> Image.Image:
        # Short animations need a denser grid to capture rare colors. Aim for
        # 64K samples overall, and at least a 32x32 grid on every frame.
        side = min(self.frames[0].width, max(32, isqrt(65_536 // len(self.frames))))
        pixels = [
            rgba[:3]
            for frame in self.frames
            for rgba in frame.resize((side, side), Image.Resampling.NEAREST).get_flattened_data()
            if rgba[3] >= 128
        ]
        sample = Image.new("RGB", (max(1, len(pixels)), 1))
        sample.putdata(pixels)
        return sample


def refine_palette(sample: Image.Image, palette: Image.Image) -> bytes:
    # Keep the assignments fixed. The per-channel median minimizes absolute
    # error for the samples mapped to that entry, including large flat fills.
    table = bytearray(palette.getpalette())
    groups = [[] for _ in range(len(table) // 3)]
    indices = sample.quantize(palette=palette, dither=Image.Dither.NONE).tobytes()
    for index, pixel in zip(indices, sample.get_flattened_data(), strict=True):
        groups[index].append(pixel)
    for index, group in enumerate(groups):
        if group:
            table[3 * index : 3 * index + 3] = bytes(round(median(c)) for c in zip(*group))
    return bytes(table)


def flat_palette(sample: Image.Image, count: int) -> Image.Image:
    """Give solid fills priority over intermediate shades along antialiased edges."""
    histogram = sorted(sample.getcolors(sample.width * sample.height), reverse=True)
    colors = []
    for radius in (50, 40, 30, 20, 10):
        for _, color in histogram:
            if all(dist(color, other) > radius for other in colors):
                colors.append(color)
                if len(colors) == count:
                    palette = Image.new("P", (1, 1))
                    palette.putpalette(b"".join(map(bytes, colors)))
                    return palette
    return sample.quantize(colors=count, method=Image.Quantize.MAXCOVERAGE, kmeans=1)


def stroke_mask(frame: Image.Image, *, uniform_only: bool = False) -> Image.Image:
    """Protect thin light or dark strokes that a 3x3 majority filter would erase."""
    gray = frame.convert("L")
    contrast = Image.new("L", frame.size)
    for x, y in ((0, 2), (2, 0)):
        a = ImageChops.offset(gray, x, y)
        b = ImageChops.offset(gray, -x, -y)
        # A stroke is lighter (or darker) than BOTH sides, unlike a gradual edge.
        bright = ImageChops.subtract(gray, ImageChops.lighter(a, b))
        dark = ImageChops.subtract(ImageChops.darker(a, b), gray)
        stroke = ImageChops.lighter(bright, dark)
        if uniform_only:
            # On the tightest budgets keep thin features on otherwise flat fills.
            different = ImageChops.difference(a, b).point(lambda d: 255 if d > 3 else 0)
            stroke.paste(0, mask=different)
        contrast = ImageChops.lighter(contrast, stroke)
    return contrast.point(lambda c: 255 if c >= 40 else 0)


def encode(
    animation: Animation, sample: Image.Image, colors: int, smoothing: int, flat: bool = False
) -> bytes:
    # A shared palette prevents color drift on static parts of the animation.
    transparent = colors - 1
    if flat:
        palette = flat_palette(sample, transparent)
    else:
        palette = sample.quantize(colors=transparent, method=Image.Quantize.MAXCOVERAGE, kmeans=1)
    canvas = Image.new("P", (CUSTOM_GIF_SIZE, CUSTOM_GIF_SIZE), transparent)
    canvas.putpalette(refine_palette(sample, palette) + b"\0\0\0")
    info = {"background": transparent, "transparency": transparent, "loop": animation.loop}
    output = BytesIO()
    output.writelines(GifImagePlugin.getheader(canvas, info=info)[0])
    for frame, delay in zip(animation.frames, animation.delays, strict=True):
        indexed = frame.convert("RGB").quantize(palette=palette, dither=Image.Dither.NONE)
        mask = frame.getchannel("A").point(lambda a: 255 if a < 128 else 0)
        # On hard-to-compress clips remove isolated color speckles. Only replace
        # visible colors and always reapply the original silhouette.
        if smoothing:
            protected = ImageChops.lighter(mask, stroke_mask(frame, uniform_only=smoothing > 1))
            indexed.paste(transparent, mask=mask)
            for _ in range(smoothing):
                filtered = indexed.filter(ImageFilter.ModeFilter(3))
                visible = filtered.point(lambda i: 255 if i != transparent else 0, "L")
                indexed.paste(filtered, mask=ImageChops.subtract(visible, protected))
        indexed.paste(transparent, mask=mask)
        offset = (CUSTOM_GIF_SIZE - frame.width) // 2
        # save_all merges duplicate frames, even when their delays are distinct.
        output.writelines(
            GifImagePlugin.getdata(
                indexed,
                offset=(offset, offset),
                duration=delay,
                transparency=transparent,
                disposal=2,
            )
        )
    output.write(b";")
    return optimize(output.getvalue())


def custom_frame_error(expected: Image.Image, actual: Image.Image, label: str) -> float:
    """Check the silhouette and measure RGB MAE on the visible pixels only."""
    offset = (CUSTOM_GIF_SIZE - expected.width) // 2
    mask = expected.getchannel("A").point(lambda a: 255 if a >= 128 else 0)
    alpha = Image.new("L", actual.size)
    alpha.paste(mask, (offset, offset))
    rgba = actual.convert("RGBA")
    if ImageChops.difference(alpha, rgba.getchannel("A")).getbbox():
        raise ValueError(f"{label}: transparency changed")
    if not mask.getbbox():
        return 0.0
    box = (offset, offset, offset + expected.width, offset + expected.height)
    diff = ImageChops.difference(expected.convert("RGB"), rgba.crop(box).convert("RGB"))
    return sum(ImageStat.Stat(diff, mask).mean) / 3


@dataclass
class Candidate:
    data: bytes
    content_size: int
    colors: int
    smoothing: int
    error: float
    sampled_frames: int | None = None


def best_fit(animation: Animation, size: int) -> Candidate | None:
    sample = animation.samples()
    best = None

    def attempt(
        colors: int, smoothing: int = 0, flat: bool = False, clip: Animation = animation
    ) -> bool:
        nonlocal best
        data = encode(clip, sample, colors, smoothing, flat)
        if len(data) > CUSTOM_GIF_MAX_BYTES:
            return False
        # Score actual decoded pixels, not palette size or compressed bytes.
        with Image.open(BytesIO(data)) as gif:
            frames = zip(clip.frames, ImageSequence.Iterator(gif), strict=True)
            errors = [
                custom_frame_error(expected, actual, f"candidate frame {i}")
                for i, (expected, actual) in enumerate(frames, 1)
            ]
        if max(errors) <= CUSTOM_MAX_MAE:
            error = sum(errors) / len(errors)
            if best is None or error < best.error:
                sampled = len(clip.frames) if clip is not animation else None
                best = Candidate(data, size, colors, smoothing, error, sampled)
        return True

    if size == CUSTOM_GIF_SIZE:
        if attempt(256) and best is not None:
            return best
        # Use the measured byte count to narrow the palette search. Retain
        # the best result seen, since palette quality isn't strictly monotone.
        choices = (24, 28, 32, 40, 48, 56, 64, 80, 96, 112, 128, 160, 192, 224)
        low, high = 0, len(choices) - 1
        while low <= high:
            middle = (low + high) // 2
            if attempt(choices[middle]):
                low = middle + 1
            else:
                high = middle - 1
        if best is not None:
            return best

        # Spend fewer frames before resorting to smoothing or padding. Keep
        # full resolution and at least 32 palette entries on this path.
        counts = sample_counts(animation.delays)
        if counts:
            attempt(32, flat=True)
            if best is not None:
                return best
        for count in counts:
            clip = animation.sampled(count)
            for flat in (True, False):
                for colors in (32, 40, 48, 64, 80):
                    if not attempt(colors, flat=flat, clip=clip):
                        break
            if best is not None:
                return best

    # Probe a compact setting before spending time refining this resolution.
    if not attempt(24, 2, flat=True):
        return None
    if size == CUSTOM_GIF_SIZE:
        for colors in (64, 48, 40, 32, 28, 24):
            if attempt(colors, 1):
                break
    else:
        attempt(24, 1, flat=True)
        attempt(32, 1, flat=True)
    if best is None or best.error > 5:
        attempt(48, 2, flat=True)
        attempt(32, 2, flat=True)
    return best


def convert_custom_gif(source: Path, output: Path) -> Candidate:
    # A smaller centered drawing is the last resort. It keeps all frames.
    for size in CONTENT_SIZES:
        candidate = best_fit(Animation.read(source, size), size)
        if candidate is not None:
            output.write_bytes(candidate.data)
            return candidate
    raise RuntimeError(
        f"{source.name}: cannot meet {CUSTOM_GIF_MAX_BYTES} bytes "
        f"within the timing limits and RGB error <= {CUSTOM_MAX_MAE}"
    )


def validate_gif(
    source: Path, data: bytes, content_size: int | None, sampled_frames: int | None = None
) -> int:
    """Compare the final decoded animation with the original, frame by frame."""
    with Image.open(source) as original, Image.open(BytesIO(data)) as result:
        if result.format != "GIF":
            raise ValueError(f"{source.name}: expected GIF")
        canvas = CUSTOM_GIF_SIZE
        if sampled_frames is not None and (
            content_size != canvas or type(sampled_frames) is not int
        ):
            raise ValueError(f"{source.name}: invalid sampled frame count or content size")
        expected_size = original.size if content_size is None else (canvas, canvas)
        if result.size != expected_size:
            raise ValueError(f"{source.name}: expected {expected_size}, got {result.size}")
        if original.info.get("loop") != result.info.get("loop"):
            raise ValueError(f"{source.name}: loop count changed")

        if sampled_frames is not None:
            try:
                sampled = Animation.read(source, canvas).sampled(sampled_frames)
            except ValueError as exc:
                raise ValueError(f"{source.name}: {exc}") from exc
            references = zip(sampled.frames, sampled.delays, strict=True)
        else:
            references = (
                (frame, frame.info.get("duration", 0)) for frame in ImageSequence.Iterator(original)
            )
        frames = zip_longest(references, ImageSequence.Iterator(result))
        for index, (entry, frame) in enumerate(frames, 1):
            label = f"{source.name} frame {index}"
            if entry is None or frame is None:
                raise ValueError(f"{label}: frame count changed")
            reference, delay = entry
            if delay != frame.info.get("duration", 0):
                raise ValueError(f"{label}: frame duration changed")

            if content_size is None:
                expected = reference.convert("RGBA")
                # Premultiplication ignores RGB under fully transparent pixels.
                actual = frame.convert("RGBA")
                diff = ImageChops.difference(expected.convert("RGBa"), actual.convert("RGBa"))
                extrema = diff.getextrema()
                if extrema[3][1]:
                    raise ValueError(f"{label}: transparency changed")
                if max(high for _, high in extrema[:3]) > OPTIMIZED_CHANNEL_ERROR:
                    raise ValueError(f"{label}: optimized RGB channel error exceeds limit")
            else:
                expected = (
                    reference
                    if sampled_frames is not None
                    else resize_frame(reference, content_size)
                )
                error = custom_frame_error(expected, frame, label)
                if error > CUSTOM_MAX_MAE:
                    raise ValueError(f"{label}: RGB MAE {error:.2f} exceeds {CUSTOM_MAX_MAE}")
    return index
