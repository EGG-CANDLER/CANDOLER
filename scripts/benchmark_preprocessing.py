"""Benchmark predict_image() with and without candling image preprocessing.

Evaluates raw vs. preprocessed inference on training/yolo_dataset/val (if present)
and tests/fixtures/ without modifying ENABLE_IMAGE_ENHANCEMENT.

Usage:
    python scripts/benchmark_preprocessing.py
"""

from __future__ import annotations

import sys
from pathlib import Path

from PIL import Image, UnidentifiedImageError

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import IMAGE_EXTENSIONS, display_day_name  # noqa: E402
from image_processing import preprocess_candling_image  # noqa: E402
from predict import MODEL_MISSING_MESSAGE, model_is_ready, predict_image  # noqa: E402


def _eval_val_split(val_dir: Path) -> None:
    if not val_dir.is_dir():
        print(f"[SKIP] Validation directory not found: {val_dir}")
        return

    samples: list[tuple[Path, str]] = []
    for class_dir in sorted(val_dir.iterdir()):
        if not class_dir.is_dir():
            continue
        expected_day = display_day_name(class_dir.name)
        for img_path in sorted(class_dir.iterdir()):
            if img_path.is_file() and img_path.suffix.lower() in IMAGE_EXTENSIONS:
                samples.append((img_path, expected_day))

    if not samples:
        print(f"[SKIP] No validation images found in {val_dir}")
        return

    raw_correct = 0
    raw_confs: list[float] = []
    prep_correct = 0
    prep_confs: list[float] = []

    for img_path, expected_day in samples:
        with Image.open(img_path) as im:
            rgb = im.convert("RGB")

        raw_res = predict_image(rgb)
        raw_pred = raw_res.get("raw_predicted_day") or raw_res.get("predicted_day")
        if raw_pred == expected_day:
            raw_correct += 1
        raw_confs.append(float(raw_res["confidence"]))

        prep_rgb, _ = preprocess_candling_image(rgb)
        prep_res = predict_image(prep_rgb)
        prep_pred = prep_res.get("raw_predicted_day") or prep_res.get("predicted_day")
        if prep_pred == expected_day:
            prep_correct += 1
        prep_confs.append(float(prep_res["confidence"]))

    n = len(samples)
    print(f"=== Validation Split ({val_dir}, n={n}) ===")
    print(
        f"Raw          : top-1 accuracy = {raw_correct}/{n} ({raw_correct / n * 100:.2f}%), "
        f"mean confidence = {sum(raw_confs) / n:.2f}%"
    )
    print(
        f"Preprocessed : top-1 accuracy = {prep_correct}/{n} ({prep_correct / n * 100:.2f}%), "
        f"mean confidence = {sum(prep_confs) / n:.2f}%"
    )
    print()


def _eval_fixtures(fixtures_dir: Path) -> None:
    if not fixtures_dir.is_dir():
        print(f"[SKIP] Fixtures directory not found: {fixtures_dir}")
        return

    raw_confs: list[float] = []
    prep_confs: list[float] = []

    print(f"=== Test Fixtures ({fixtures_dir}) ===")
    for img_path in sorted(fixtures_dir.iterdir()):
        if not img_path.is_file() or img_path.suffix.lower() not in IMAGE_EXTENSIONS:
            continue
        try:
            with Image.open(img_path) as im:
                im.load()
                rgb = im.convert("RGB")
        except (UnidentifiedImageError, OSError, ModuleNotFoundError):
            print(f"  {img_path.name:20} -> skipped (unreadable/corrupt fixture)")
            continue

        raw_res = predict_image(rgb)
        prep_rgb, steps = preprocess_candling_image(rgb)
        prep_res = predict_image(prep_rgb)

        raw_confs.append(float(raw_res["confidence"]))
        prep_confs.append(float(prep_res["confidence"]))
        print(
            f"  {img_path.name:20} | raw: {raw_res['raw_predicted_day']} ({raw_res['confidence']:.2f}%) "
            f"| prep ({','.join(steps) or 'none'}): {prep_res['raw_predicted_day']} ({prep_res['confidence']:.2f}%)"
        )

    if raw_confs:
        print(
            f"Fixtures mean confidence -> raw: {sum(raw_confs) / len(raw_confs):.2f}%, "
            f"preprocessed: {sum(prep_confs) / len(prep_confs):.2f}%"
        )


def main() -> int:
    if not model_is_ready():
        print(MODEL_MISSING_MESSAGE)
        return 1

    _eval_val_split(ROOT_DIR / "training" / "yolo_dataset" / "val")
    _eval_fixtures(ROOT_DIR / "tests" / "fixtures")
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
