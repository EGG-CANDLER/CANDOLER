"""Unit tests for image_processing.py and config.py image enhancement flags."""

from __future__ import annotations

import numpy as np
from PIL import Image, ImageDraw

import config
import image_processing


def test_enable_image_enhancement_defaults_false():
    assert config.ENABLE_IMAGE_ENHANCEMENT is False


def test_analyze_dark_image_returns_low():
    dark = Image.new("RGB", (128, 128), (10, 10, 10))
    metrics = image_processing.analyze_image_factors(dark)

    assert metrics["light_condition"] == "low"
    assert metrics["mean_luminance"] < config.LIGHT_LOW_LUMINANCE
    assert metrics["underexposed_pct"] > 90.0
    assert 0.0 <= metrics["light_intensity_score"] <= 100.0


def test_analyze_blown_out_image_returns_overexposed():
    bright = Image.new("RGB", (128, 128), (255, 255, 255))
    metrics = image_processing.analyze_image_factors(bright)

    assert metrics["light_condition"] == "overexposed"
    assert metrics["clipped_pct"] >= config.LIGHT_OVEREXPOSED_PCT
    assert metrics["light_intensity_score"] >= 95.0


def test_analyze_normal_image_returns_optimal():
    normal = Image.new("RGB", (128, 128), (150, 110, 70))
    metrics = image_processing.analyze_image_factors(normal)

    assert metrics["light_condition"] == "optimal"
    assert len(metrics["dominant_hsv"]) == 3
    assert 0.0 <= metrics["light_intensity_score"] <= 100.0
    assert metrics["contrast_std"] >= 0.0


def test_preprocess_roi_crops_bright_egg_on_dark_background():
    img = Image.new("RGB", (400, 400), (5, 5, 5))
    draw = ImageDraw.Draw(img)
    # Ellipse roughly 220x260 (~35% of 400x400 frame area)
    draw.ellipse((90, 70, 310, 330), fill=(220, 150, 80))

    processed, steps = image_processing.preprocess_candling_image(img)

    assert processed.mode == "RGB"
    assert "roi_crop" in steps
    assert "denoise" in steps
    assert "clahe" in steps
    assert processed.size[0] < 400
    assert processed.size[1] < 400


def test_preprocess_roi_fallback_to_full_frame_for_tiny_or_uniform_frame():
    # Uniform frame: largest contour covers ~100% (>90%), so ROI crop is skipped.
    uniform = Image.new("RGB", (240, 240), (140, 100, 70))
    processed_u, steps_u = image_processing.preprocess_candling_image(uniform)
    assert "roi_crop" not in steps_u
    assert processed_u.size == (240, 240)

    # Tiny bright spot (<15% of frame): ROI crop is skipped.
    tiny_spot = Image.new("RGB", (300, 300), (5, 5, 5))
    draw = ImageDraw.Draw(tiny_spot)
    draw.ellipse((135, 135, 165, 165), fill=(230, 180, 100))
    processed_t, steps_t = image_processing.preprocess_candling_image(tiny_spot)
    assert "roi_crop" not in steps_t
    assert processed_t.size == (300, 300)


def test_preprocess_downscales_large_image_and_preserves_rgb_mode():
    large = Image.new("RGBA", (1200, 900), (130, 95, 60, 255))
    processed, steps = image_processing.preprocess_candling_image(large)

    assert processed.mode == "RGB"
    assert max(processed.size) <= 640
    assert processed.size[0] > 0 and processed.size[1] > 0
    assert isinstance(steps, list)


def test_preprocess_failure_fallback_returns_original(monkeypatch):
    original = Image.new("RGB", (128, 128), (120, 90, 60))

    def boom(*args, **kwargs):
        raise RuntimeError("simulated OpenCV failure")

    monkeypatch.setattr(image_processing.cv2, "bilateralFilter", boom)

    processed, steps = image_processing.preprocess_candling_image(original)
    assert steps == []
    assert processed.mode == "RGB"
    assert processed.size == original.size
    assert np.array_equal(np.asarray(processed), np.asarray(original))
