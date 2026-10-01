"""
Build track-map configs (pixel_path) automatically from the track images.

The images in Frontend/TrackImages share one style: a dark outline with a
coloured centre stripe (red = sector 1, blue = sector 2, yellow = sector 3)
and a black ring on the start/finish line. This script walks along the
coloured stripe starting at the ring, in the direction of the red sector,
and writes an ordered, arc-length ``pixel_path`` the live map uses to place
cars from ``lap_distance / track_length``.

Run from the Backend directory::

    python tools/generate_track_paths.py            # all images, skip existing configs
    python tools/generate_track_paths.py --force    # overwrite (keeps a .bak copy)
    python tools/generate_track_paths.py Monza Spa --debug

``--debug`` writes ``<slug>_debug.png`` next to the configs with the traced path
and sector boundaries drawn on top of the image, to check the result by eye.
"""
from __future__ import annotations

import argparse
import json
import math
import shutil
import sys
from pathlib import Path
from typing import Optional

import numpy as np
from PIL import Image, ImageDraw

BACKEND = Path(__file__).resolve().parents[1]
IMAGES_DIR = BACKEND.parent / "Frontend" / "TrackImages"
CONFIGS_DIR = BACKEND / "track-map-configs"

# Image file stem -> slug the frontend derives from the game track name
# (telemetry.parser.TRACK_ID_TO_NAME, lowercased, spaces -> "_", no brackets).
IMAGE_TO_SLUG = {
    "Bahrain": "sakhir_bahrain",
    "Baku": "baku_azerbaijan",
    "Canada": "montreal",
    "United States": "texas",
    "Qatar": "losail",
    "Madring": "madrid",
}
SLUG_TO_NAME = {
    "sakhir_bahrain": "Sakhir (Bahrain)",
    "baku_azerbaijan": "Baku (Azerbaijan)",
    "montreal": "Montreal",
    "texas": "Texas",
    "losail": "Losail",
    "madrid": "Madrid",
}

SECTOR_RED, SECTOR_BLUE, SECTOR_YELLOW = 1, 2, 3
PATH_POINTS = 1500
STEP_PX = 3.0
CONE_DEG = 75.0
HAIRPIN_DEG = 120.0
BRIDGE_STEPS = (3.0, 6.0, 10.0, 16.0, 24.0, 36.0, 54.0, 80.0, 120.0, 180.0, 260.0, 360.0)
BACKTRACK_PX = 6.5


def slug_for(stem: str) -> str:
    if stem in IMAGE_TO_SLUG:
        return IMAGE_TO_SLUG[stem]
    return stem.lower().replace(" ", "_").replace("(", "").replace(")", "")


def load_rgb(path: Path) -> np.ndarray:
    img = Image.open(path).convert("RGBA")
    bg = Image.new("RGBA", img.size, (255, 255, 255, 255))
    return np.asarray(Image.alpha_composite(bg, img).convert("RGB"))


def classify(rgb: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
    """Return (sector class per pixel 0/1/2/3, start-marker mask)."""
    hsv = np.asarray(Image.fromarray(rgb).convert("HSV")).astype(np.int16)
    h, s, v = hsv[..., 0], hsv[..., 1], hsv[..., 2]
    colored = (s > 90) & (v > 110)
    cls = np.zeros(h.shape, dtype=np.uint8)
    cls[colored & ((h < 14) | (h > 236))] = SECTOR_RED
    cls[colored & (h >= 20) & (h <= 50)] = SECTOR_YELLOW
    cls[colored & (h >= 130) & (h <= 180)] = SECTOR_BLUE
    marker = v < 40
    return cls, marker


def find_start(marker: np.ndarray) -> tuple[np.ndarray, float]:
    # The ring is the only pure-black shape (the outline is dark grey, V≈80).
    ys, xs = np.nonzero(marker)
    if len(xs) < 20:
        raise ValueError("start/finish marker (black ring) not found")
    cx, cy = float(xs.mean()), float(ys.mean())
    radius = float(np.percentile(np.hypot(xs - cx, ys - cy), 99.5))
    return np.array([cx, cy]), radius


def exit_point(cls: np.ndarray, start: np.ndarray, radius: float) -> tuple[np.ndarray, float]:
    """Where the red stripe leaves the ring, and the heading from the ring centre to it."""
    ys, xs = np.nonzero(cls == SECTOR_RED)
    d = np.hypot(xs - start[0], ys - start[1])
    near = (d > radius) & (d < radius + 12)
    if not near.any():
        near = (d > radius) & (d < radius + 40)
    if not near.any():
        raise ValueError("no red (sector 1) stripe next to the start marker")
    p = np.array([xs[near].mean(), ys[near].mean()])
    return p, math.atan2(p[1] - start[1], p[0] - start[0])


class TraceError(ValueError):
    def __init__(self, msg: str, partial: np.ndarray, rgb: Optional[np.ndarray] = None):
        super().__init__(msg)
        self.partial = partial
        self.rgb = rgb


def _segment_dist(p: np.ndarray, a: np.ndarray, b: np.ndarray) -> float:
    ab = b - a
    t = 0.0 if not ab.any() else float(np.clip(np.dot(p - a, ab) / np.dot(ab, ab), 0.0, 1.0))
    return float(np.hypot(*(a + t * ab - p)))


def trace(cls: np.ndarray, start: np.ndarray, radius: float, first: np.ndarray, heading: float) -> np.ndarray:
    """March along the stripe: at each step take the angular run of stripe pixels
    closest to straight ahead and move through its centre. Going straight wins at
    crossings (e.g. the Suzuka bridge); bigger steps bridge the marker and gaps."""
    angles = np.deg2rad(np.arange(-CONE_DEG, CONE_DEG + 0.1, 1.0))
    fine = np.deg2rad(np.arange(-CONE_DEG, CONE_DEG + 0.01, 0.2))
    wide = np.deg2rad(np.arange(-HAIRPIN_DEG, HAIRPIN_DEG + 0.1, 1.0))
    pos = first.astype(float).copy()
    pts = [start.astype(float).copy(), pos.copy()]
    travelled = float(np.hypot(*(first - start)))
    min_loop = 2 * math.pi * radius + 200.0

    h, w = cls.shape

    def probe(step: float, cone: np.ndarray) -> tuple[np.ndarray, np.ndarray]:
        """Sector colour under each probe point (0 = none), ignoring the path just walked."""
        xs = pos[0] + step * np.cos(heading + cone)
        ys = pos[1] + step * np.sin(heading + cone)
        xi, yi = np.rint(xs).astype(int), np.rint(ys).astype(int)
        inside = (xi >= 0) & (xi < w) & (yi >= 0) & (yi < h)
        colors = np.zeros(len(cone), dtype=np.int16)
        colors[inside] = cls[yi[inside], xi[inside]]
        # The stripe is several px wide: without this the march can turn sideways
        # twice inside it and walk back the way it came.
        recent = np.array(pts[-60:-2])
        if len(recent):
            d2 = (xs[:, None] - recent[None, :, 0]) ** 2 + (ys[:, None] - recent[None, :, 1]) ** 2
            colors[(d2 <= BACKTRACK_PX**2).any(axis=1)] = 0
        return colors, colors > 0

    current = SECTOR_RED
    # 1) small step straight-ish; 2) longer jumps straight-ish to cross the ring or a
    #    gap (e.g. where the Suzuka bridge outline covers the stripe); 3) only then a
    #    wide cone for hairpins. Jumps may change colour only when they cross the ring,
    #    so they cannot hop onto a neighbouring stretch of track (Baku castle).
    attempts = [(s, angles if s < 60 else fine, s > 6.0) for s in BRIDGE_STEPS[:8]]
    attempts += [(STEP_PX, wide, False)]

    def resume_hidden_stripe() -> Optional[np.ndarray]:
        """The stripe can run hidden under another stretch's outline (Baku castle):
        jump to the nearest pixel of the same colour roughly straight ahead."""
        ys, xs = np.nonzero(cls == current)
        dx, dy = xs - pos[0], ys - pos[1]
        dist = np.hypot(dx, dy)
        off = np.abs((np.arctan2(dy, dx) - heading + math.pi) % (2 * math.pi) - math.pi)
        ok = (dist > 60) & (dist < 600) & (off < math.radians(45))
        if not ok.any():
            return None
        cand = np.stack([xs[ok], ys[ok]], axis=1).astype(float)
        walked = np.array(pts)
        # drop anything on the path already walked
        keep = np.ones(len(cand), dtype=bool)
        for chunk in range(0, len(walked), 500):
            w_ = walked[chunk : chunk + 500]
            d2 = ((cand[:, None, :] - w_[None, :, :]) ** 2).sum(axis=2)
            keep &= (d2 > 20.0**2).all(axis=1)
        if not keep.any():
            return None
        score = dist[ok][keep] * (1.0 + off[ok][keep])
        return cand[keep][int(score.argmin())]

    for _ in range(40000):
        moved = False
        for step, cone, is_jump in attempts:
            colors, hits = probe(step, cone)
            if not hits.any():
                continue
            angles_used = cone
            # Contiguous runs of hits. Where two stretches of track touch (Baku castle,
            # Suzuka crossover) stay on the colour we are already on; otherwise take
            # the run closest to straight ahead.
            idx = np.nonzero(hits)[0]
            runs = np.split(idx, np.nonzero(np.diff(idx) > 1)[0] + 1)
            run_color = [int(np.bincount(colors[r]).argmax()) for r in runs]
            same = [r for r, c in zip(runs, run_color) if c == current]
            if is_jump and not same:
                crosses_ring = []
                for r in runs:
                    a = heading + float(angles_used[r].mean())
                    end = pos + step * np.array([math.cos(a), math.sin(a)])
                    if _segment_dist(start, pos, end) < radius:
                        crosses_ring.append(r)
                if not crosses_ring:
                    continue
                runs_ok = crosses_ring
            else:
                runs_ok = runs
            pool = same or runs_ok
            best = min(pool, key=lambda r: abs(angles_used[r].mean()))
            arriving_from = current
            current = run_color[[id(r) for r in runs].index(id(best))]
            heading = heading + float(angles_used[best].mean())
            prev = pos
            pos = pos + step * np.array([math.cos(heading), math.sin(heading)])
            travelled += step
            moved = True
            break
        if (
            not moved
            and travelled > min_loop
            and current == SECTOR_YELLOW
            and float(np.hypot(*(pos - start))) < radius * 1.5
        ):
            pts.append(pos.copy())
            pts.append(start.astype(float).copy())
            return np.array(pts)
        if not moved:
            target = resume_hidden_stripe()
            if target is not None:
                arriving_from = current
                heading = math.atan2(target[1] - pos[1], target[0] - pos[0])
                prev = pos
                travelled += float(np.hypot(*(target - pos)))
                pos = target
                moved = True
        if not moved:
            raise TraceError(f"lost the stripe after {travelled:.0f}px at {pos.round(1).tolist()}", np.array(pts))
        # The stripe runs under the ring centre; a straight passing next to the ring
        # (Miami) must not close the lap. Bridging steps can jump across the ring,
        # so test the whole segment, and only once we are back on sector 3.
        if travelled > min_loop and _segment_dist(start, prev, pos) < radius * 0.6:
            # First return to the ring ends the lap. Requiring sector 3 used to miss
            # the close (Monaco / Las Vegas) and the march would walk the circuit
            # many times, stretching every car along a 25-lap path.
            if arriving_from == SECTOR_YELLOW or travelled > max(min_loop * 4, 1500.0):
                pts.append(start.astype(float).copy())
                return np.array(pts)
        pts.append(pos.copy())
    raise TraceError("path did not close back on the start marker", np.array(pts))


def trim_to_first_lap(pts: np.ndarray, start: np.ndarray, min_loop: float) -> np.ndarray:
    """Keep only the first closed lap if the march walked the stripe more than once."""
    if len(pts) < 10:
        return pts
    seg = np.hypot(*np.diff(pts, axis=0).T)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    close = 40.0
    for i in range(1, len(pts)):
        if cum[i] < max(min_loop, 1500.0):
            continue
        if float(np.hypot(*(pts[i] - start))) < close:
            return np.vstack([pts[: i + 1], start.astype(float)])
    return pts


def resample(pts: np.ndarray, n: int) -> tuple[np.ndarray, float]:
    seg = np.hypot(*np.diff(pts, axis=0).T)
    cum = np.concatenate([[0.0], np.cumsum(seg)])
    total = float(cum[-1])
    t = np.linspace(0.0, total, n)
    xs = np.interp(t, cum, pts[:, 0])
    ys = np.interp(t, cum, pts[:, 1])
    return np.stack([xs, ys], axis=1), total


def sector_boundaries(cls: np.ndarray, path: np.ndarray) -> tuple[float, float]:
    labels = []
    last = SECTOR_RED
    for x, y in path:
        xi, yi = int(round(x)), int(round(y))
        win = cls[max(0, yi - 2) : yi + 3, max(0, xi - 2) : xi + 3]
        vals = win[win > 0]
        if vals.size:
            last = int(np.bincount(vals).argmax())
        labels.append(last)
    labels = np.array(labels)
    n = len(labels)
    # A sector starts where a long run of its colour begins. Short runs come from
    # the sampling window touching a neighbouring stretch of track (e.g. Baku).
    min_run = max(5, n // 40)

    def first_long_run(color: int, after: int) -> int:
        i = after
        while i < n:
            if labels[i] == color:
                j = i
                while j < n and labels[j] == color:
                    j += 1
                if j - i >= min_run:
                    return i
                i = j
            else:
                i += 1
        return -1

    i2 = first_long_run(SECTOR_BLUE, 0)
    i3 = first_long_run(SECTOR_YELLOW, i2) if i2 >= 0 else -1
    if i2 < 0 or i3 < 0:
        raise ValueError("sector colours are not in red -> blue -> yellow order")
    return i2 / (n - 1), i3 / (n - 1)


def build_config(image_path: Path) -> tuple[dict, np.ndarray, tuple[float, float]]:
    rgb = load_rgb(image_path)
    cls, marker = classify(rgb)
    start, radius = find_start(marker)
    first, heading = exit_point(cls, start, radius)
    try:
        raw = trace(cls, start, radius, first, heading)
    except TraceError as exc:
        exc.rgb = rgb
        raise
    min_loop = 2 * math.pi * radius + 200.0
    raw = trim_to_first_lap(raw, start, min_loop)
    path, length_px = resample(raw, PATH_POINTS)
    h, w = rgb.shape[:2]
    if length_px > 3.5 * (w + h):
        raise ValueError(
            f"traced path is {length_px:.0f}px on a {w}x{h} image; the march probably looped"
        )
    s2, s3 = sector_boundaries(cls, path)
    slug = slug_for(image_path.stem)
    config = {
        "track_slug": slug,
        "track_name": SLUG_TO_NAME.get(slug, image_path.stem),
        "image_file": image_path.name,
        "image_width": int(w),
        "image_height": int(h),
        "calibrated": True,
        "generated": "auto-from-image",
        "path_length_px": round(length_px, 1),
        # image-path progress where sector 2 / sector 3 colours begin
        "sector_progress": [round(s2, 6), round(s3, 6)],
        "start_finish": {"progress": 0, "px": round(float(start[0]), 3), "py": round(float(start[1]), 3)},
        "pixel_path": [
            {"progress": round(i / (PATH_POINTS - 1), 6), "px": round(float(x), 3), "py": round(float(y), 3)}
            for i, (x, y) in enumerate(path)
        ],
    }
    return config, rgb, (s2, s3)


def write_debug(rgb: np.ndarray, config: dict, out: Path) -> None:
    img = Image.fromarray(rgb).convert("RGB")
    draw = ImageDraw.Draw(img)
    pts = [(p["px"], p["py"]) for p in config["pixel_path"]]
    draw.line(pts, fill=(0, 200, 0), width=2)
    n = len(pts)
    for frac, color in zip(config["sector_progress"], ((255, 0, 255), (0, 160, 255))):
        x, y = pts[int(round(frac * (n - 1)))]
        draw.ellipse((x - 9, y - 9, x + 9, y + 9), outline=color, width=4)
    for i in range(0, n, n // 12):
        x, y = pts[i]
        draw.text((x + 6, y - 6), f"{i / (n - 1):.2f}", fill=(0, 0, 0))
    img.save(out)


def write_partial_debug(rgb: np.ndarray, pts: np.ndarray, out: Path) -> None:
    """Failed trace: path coloured green -> red along its length, end marked."""
    img = Image.fromarray(rgb).convert("RGB")
    draw = ImageDraw.Draw(img)
    n = len(pts)
    for i in range(1, n):
        f = i / n
        draw.line([tuple(pts[i - 1]), tuple(pts[i])], fill=(int(255 * f), int(200 * (1 - f)), 0), width=2)
    x, y = pts[-1]
    draw.ellipse((x - 10, y - 10, x + 10, y + 10), outline=(255, 0, 255), width=4)
    img.save(out)


def main(argv: Optional[list[str]] = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__, formatter_class=argparse.RawDescriptionHelpFormatter)
    ap.add_argument("tracks", nargs="*", help="Image names without extension (default: all)")
    ap.add_argument("--force", action="store_true", help="Overwrite existing configs (writes .bak first)")
    ap.add_argument("--debug", action="store_true", help="Write <slug>_debug.png overlays")
    args = ap.parse_args(argv)

    images = sorted(IMAGES_DIR.glob("*.png"))
    if args.tracks:
        wanted = {t.lower() for t in args.tracks}
        images = [p for p in images if p.stem.lower() in wanted]
    if not images:
        print(f"no images found in {IMAGES_DIR}")
        return 1

    CONFIGS_DIR.mkdir(parents=True, exist_ok=True)
    failures = 0
    for image_path in images:
        slug = slug_for(image_path.stem)
        out = CONFIGS_DIR / f"{slug}.json"
        if out.exists() and not args.force:
            print(f"skip   {image_path.stem:<16} {out.name} exists (use --force)")
            continue
        try:
            config, rgb, (s2, s3) = build_config(image_path)
        except ValueError as exc:
            failures += 1
            print(f"FAIL   {image_path.stem:<16} {exc}")
            if args.debug and isinstance(exc, TraceError) and exc.rgb is not None:
                write_partial_debug(exc.rgb, exc.partial, CONFIGS_DIR / f"{slug}_debug_fail.png")
            continue
        if out.exists():
            shutil.copyfile(out, out.with_suffix(".json.bak"))
        out.write_text(json.dumps(config, indent=1), encoding="utf-8")
        if args.debug:
            write_debug(rgb, config, CONFIGS_DIR / f"{slug}_debug.png")
        print(
            f"ok     {image_path.stem:<16} -> {out.name:<22} path={config['path_length_px']:.0f}px "
            f"S2@{s2:.3f} S3@{s3:.3f}"
        )
    return 1 if failures else 0


if __name__ == "__main__":
    sys.exit(main())
