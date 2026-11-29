#!/usr/bin/env python
"""Build the static Unique Wonders Map site."""

from __future__ import annotations

import argparse
import json
import shutil
import subprocess
import sys
import time
from pathlib import Path

from PIL import Image

if hasattr(sys.stdout, "reconfigure"):
    sys.stdout.reconfigure(encoding="utf-8", errors="replace")

REPO_ROOT = Path(__file__).resolve().parents[3]
SITE_ROOT = REPO_ROOT / "unique_wonders_site"
DIST_ROOT = SITE_ROOT / "dist"
DATA_ROOT = DIST_ROOT / "data"
REFERENCE_DIST = REPO_ROOT / ".eu5-base" / "reference_mods" / "national_destinies_site" / "dist"
HERE = Path(__file__).resolve().parent
WONDER_IMAGE_SOURCE_ROOT = REPO_ROOT / "assets" / "generated_wonders"
WONDER_IMAGE_SOURCE_EXTENSIONS = (".png", ".jpg", ".jpeg", ".webp")
WONDER_IMAGE_MAX_WIDTH = 960
WONDER_IMAGE_WEBP_QUALITY = 82
WONDER_IMAGE_WEBP_METHOD = 6


def require_path(path: Path, label: str) -> None:
    if not path.exists():
        raise FileNotFoundError(f"Missing {label}: {path}")


def step(label: str, action) -> None:
    print(f"\n=== {label} ===", flush=True)
    started = time.time()
    action()
    print(f"--- {label} done in {time.time() - started:.1f}s ---", flush=True)


def copy_map_assets() -> None:
    reference_tiles = REFERENCE_DIST / "tiles"
    reference_locations = REFERENCE_DIST / "data" / "locations_index.json"
    existing_tiles = DIST_ROOT / "tiles"
    existing_locations = DATA_ROOT / "locations_index.json"

    missing_reference_assets = [
        (path, label)
        for path, label in (
            (reference_tiles, "reference map tiles"),
            (reference_locations, "reference locations index"),
        )
        if not path.exists()
    ]
    if missing_reference_assets:
        if existing_tiles.exists() and existing_locations.exists():
            missing = ", ".join(label for _, label in missing_reference_assets)
            print(f"[WARN] Missing {missing}; reusing existing dist map assets.", flush=True)
            return
        missing_path, missing_label = missing_reference_assets[0]
        raise FileNotFoundError(f"Missing {missing_label}: {missing_path}")

    DATA_ROOT.mkdir(parents=True, exist_ok=True)
    shutil.copy2(
        reference_locations,
        DATA_ROOT / "locations_index.json",
    )
    shutil.copytree(
        reference_tiles,
        DIST_ROOT / "tiles",
        dirs_exist_ok=True,
    )


def build_wonders() -> None:
    result = subprocess.run(
        [
            sys.executable,
            str(HERE / "build_wonders.py"),
            "--locations-index",
            str(DATA_ROOT / "locations_index.json"),
            "--out",
            str(DATA_ROOT / "unique_wonders.json"),
        ],
        cwd=REPO_ROOT,
    )
    if result.returncode != 0:
        raise SystemExit(result.returncode)


def resolve_wonder_image_source(image_id: str) -> Path | None:
    for extension in WONDER_IMAGE_SOURCE_EXTENSIONS:
        candidate = WONDER_IMAGE_SOURCE_ROOT / f"{image_id}{extension}"
        if candidate.exists():
            return candidate
    return None


def export_web_wonder_image(
    source: Path,
    destination: Path,
    *,
    max_width: int = WONDER_IMAGE_MAX_WIDTH,
    quality: int = WONDER_IMAGE_WEBP_QUALITY,
) -> None:
    destination.parent.mkdir(parents=True, exist_ok=True)
    with Image.open(source) as raw:
        has_alpha = raw.mode in ("RGBA", "LA") or "transparency" in raw.info
        converted = raw.convert("RGBA" if has_alpha else "RGB")
        if max_width > 0 and converted.width > max_width:
            target_height = max(1, round(converted.height * (max_width / converted.width)))
            converted = converted.resize((max_width, target_height), Image.Resampling.LANCZOS)
        converted.save(
            destination,
            format="WEBP",
            quality=quality,
            method=WONDER_IMAGE_WEBP_METHOD,
        )


def copy_wonder_images(
    *,
    max_width: int = WONDER_IMAGE_MAX_WIDTH,
    quality: int = WONDER_IMAGE_WEBP_QUALITY,
) -> None:
    payload_path = DATA_ROOT / "unique_wonders.json"
    require_path(payload_path, "unique wonders data")

    payload = json.loads(payload_path.read_text(encoding="utf-8"))
    records = payload.get("wonders", [])
    if not isinstance(records, list):
        raise TypeError(f"{payload_path}.wonders must be a list")

    exported = 0
    total_bytes = 0
    missing: list[str] = []
    expected_destinations: set[Path] = set()
    output_dirs: set[Path] = set()

    for record in records:
        if not isinstance(record, dict):
            continue

        image_id = str(record.get("image") or record.get("key") or "").strip()
        image_path = str(record.get("image_path") or "").strip()
        if not image_path:
            missing.append(image_id)
            continue

        relative_image_path = Path(image_path)
        if relative_image_path.is_absolute() or ".." in relative_image_path.parts:
            raise ValueError(f"Invalid wonder image path in {payload_path}: {image_path}")

        source = resolve_wonder_image_source(image_id or relative_image_path.stem)
        if source is None:
            missing.append(image_id)
            continue

        destination = (DIST_ROOT / relative_image_path).resolve()
        output_dirs.add(destination.parent)
        expected_destinations.add(destination)
        export_web_wonder_image(
            source,
            destination,
            max_width=max_width,
            quality=quality,
        )
        total_bytes += destination.stat().st_size
        exported += 1

    removed = 0
    for output_dir in sorted(output_dirs):
        if not output_dir.exists():
            continue
        for existing in output_dir.iterdir():
            if existing.is_file() and existing.resolve() not in expected_destinations:
                existing.unlink()
                removed += 1

    size_mb = total_bytes / (1024 * 1024)
    print(
        f"exported {exported} wonder images as WebP ({size_mb:.2f} MB), removed {removed} stale files",
        flush=True,
    )
    if missing:
        print(f"missing wonder images: {', '.join(missing)}", flush=True)


def build_static_indexes() -> None:
    result = subprocess.run(
        [
            sys.executable,
            str(REPO_ROOT / "scripts" / "gen_index.py"),
        ],
        cwd=REPO_ROOT,
    )
    if result.returncode != 0:
        raise SystemExit(result.returncode)


def main() -> int:
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument(
        "--skip-map-assets",
        action="store_true",
        help="Do not refresh copied reference tiles or locations_index.json.",
    )
    parser.add_argument(
        "--max-image-width",
        type=int,
        default=WONDER_IMAGE_MAX_WIDTH,
        help=f"Maximum pixel width for exported WebP wonder images (default: {WONDER_IMAGE_MAX_WIDTH}).",
    )
    parser.add_argument(
        "--webp-quality",
        type=int,
        default=WONDER_IMAGE_WEBP_QUALITY,
        help=f"WebP quality for exported wonder images (default: {WONDER_IMAGE_WEBP_QUALITY}).",
    )
    args = parser.parse_args()

    if not args.skip_map_assets:
        step("map assets", copy_map_assets)
    step("static localization indexes", build_static_indexes)
    step("unique wonders data", build_wonders)
    step(
        "wonder image assets",
        lambda: copy_wonder_images(
            max_width=args.max_image_width,
            quality=args.webp_quality,
        ),
    )
    print("\n=== unique_wonders_site build complete ===")
    return 0


if __name__ == "__main__":
    sys.exit(main())
