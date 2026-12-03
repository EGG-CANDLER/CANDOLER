"""
Candling image factor analysis and optional OpenCV preprocessing.

- analyze_image_factors(rgb): read-only lighting/contrast telemetry computed on
  the raw image (always active).
- preprocess_candling_image(rgb, ...): optional ROI crop, bilateral denoise,
  LAB CLAHE, and gentle exposure normalization (gated by ENABLE_IMAGE_ENHANCEMENT).

Memory guardrail: processing runs on a downscaled copy (max 640px) using
lightweight OpenCV ops suitable for 512 MB containers.
"""

from __future__ import annotations

import logging
from typing import Any

import cv2
import numpy as np
from PIL import Image

from config import LIGHT_LOW_LUMINANCE, LIGHT_OVEREXPOSED_PCT

logger = logging.getLogger(__name__)

_MAX_WORK_DIMENSION = 640
_ROI_MIN_AREA_RATIO = 0.15
_ROI_MAX_AREA_RATIO = 0.90
_ROI_PAD_RATIO = 0.10


def _downscale_copy(rgb: Image.Image, max_dim: int = _MAX_WORK_DIMENSION) -> Image.Image:
    """Return an RGB copy downscaled to at most max_dim on the longest side."""
    work = rgb.convert("RGB")
    w, h = work.size
    if w > max_dim or h > max_dim:
        work = work.copy()
        work.thumbnail((max_dim, max_dim), Image.Resampling.LANCZOS)
    return work


def _default_factors() -> dict[str, Any]:
    return {
        "mean_luminance": 0.0,
        "contrast_std": 0.0,
        "clipped_pct": 0.0,
        "underexposed_pct": 0.0,
        "dominant_hsv": [0.0, 0.0, 0.0],
        "light_condition": "optimal",
        "light_intensity_score": 50.0,
    }


def analyze_image_factors(
    rgb: Image.Image,
    *,
    low_luminance_threshold: float | None = None,
    overexposed_pct_threshold: float | None = None,
) -> dict[str, Any]:
    """Measure candling illumination and exposure metrics on the raw RGB image.

    LAB L is on OpenCV's 0-255 scale; light_intensity_score is normalized to 0-100.
    Never raises: falls back to safe default metrics on unexpected errors.
    """
    low_thresh = (
        LIGHT_LOW_LUMINANCE
        if low_luminance_threshold is None
        else float(low_luminance_threshold)
    )
    over_thresh = (
        LIGHT_OVEREXPOSED_PCT
        if overexposed_pct_threshold is None
        else float(overexposed_pct_threshold)
    )

    try:
        work = _downscale_copy(rgb)
        arr_rgb = np.asarray(work, dtype=np.uint8)
        if arr_rgb.size == 0 or arr_rgb.ndim != 3:
            return _default_factors()

        lab = cv2.cvtColor(arr_rgb, cv2.COLOR_RGB2LAB)
        l_chan = lab[:, :, 0].astype(np.float32)

        hsv = cv2.cvtColor(arr_rgb, cv2.COLOR_RGB2HSV)
        v_chan = hsv[:, :, 2]

        mean_lum = float(l_chan.mean())
        contrast_std = float(l_chan.std())
        total_pixels = float(v_chan.size)
        clipped_pct = float(np.count_nonzero(v_chan >= 250)) / total_pixels * 100.0
        underexposed_pct = float(np.count_nonzero(v_chan <= 20)) / total_pixels * 100.0

        # Estimate dominant HSV from non-shadow pixels when available so dark backgrounds
        # do not dominate the egg candling hue reading.
        fg_mask = v_chan > 20
        if np.any(fg_mask):
            fg_hsv = hsv[fg_mask]
            dom_h = float(np.median(fg_hsv[:, 0]))
            dom_s = float(np.median(fg_hsv[:, 1]))
            dom_v = float(np.median(fg_hsv[:, 2]))
        else:
            dom_h = float(np.median(hsv[:, :, 0]))
            dom_s = float(np.median(hsv[:, :, 1]))
            dom_v = float(np.median(hsv[:, :, 2]))

        if mean_lum < low_thresh:
            light_condition = "low"
        elif clipped_pct >= over_thresh or mean_lum > 225.0:
            light_condition = "overexposed"
        else:
            light_condition = "optimal"

        intensity_score = max(0.0, min(100.0, (mean_lum / 255.0) * 100.0))

        return {
            "mean_luminance": round(mean_lum, 2),
            "contrast_std": round(contrast_std, 2),
            "clipped_pct": round(clipped_pct, 2),
            "underexposed_pct": round(underexposed_pct, 2),
            "dominant_hsv": [round(dom_h, 2), round(dom_s, 2), round(dom_v, 2)],
            "light_condition": light_condition,
            "light_intensity_score": round(intensity_score, 2),
        }
    except Exception as exc:
        logger.warning("analyze_image_factors failed, using defaults: %s", exc)
        return _default_factors()


def _crop_egg_roi(arr_rgb: np.ndarray) -> tuple[np.ndarray, bool]:
    """Detect the bright candled egg ROI via Otsu thresholding on LAB luminance."""
    h, w = arr_rgb.shape[:2]
    frame_area = float(h * w)
    if frame_area <= 0:
        return arr_rgb, False

    lab = cv2.cvtColor(arr_rgb, cv2.COLOR_RGB2LAB)
    l_chan = lab[:, :, 0]
    blurred = cv2.GaussianBlur(l_chan, (5, 5), 0)
    _, thresh = cv2.threshold(blurred, 0, 255, cv2.THRESH_BINARY + cv2.THRESH_OTSU)

    contours, _ = cv2.findContours(thresh, cv2.RETR_EXTERNAL, cv2.CHAIN_APPROX_SIMPLE)
    if not contours:
        return arr_rgb, False

    largest = max(contours, key=cv2.contourArea)
    area_ratio = float(cv2.contourArea(largest)) / frame_area
    if not (_ROI_MIN_AREA_RATIO <= area_ratio <= _ROI_MAX_AREA_RATIO):
        return arr_rgb, False

    x, y, bw, bh = cv2.boundingRect(largest)
    if bw < 32 or bh < 32:
        return arr_rgb, False

    pad_x = int(bw * _ROI_PAD_RATIO)
    pad_y = int(bh * _ROI_PAD_RATIO)
    x0 = max(0, x - pad_x)
    y0 = max(0, y - pad_y)
    x1 = min(w, x + bw + pad_x)
    y1 = min(h, y + bh + pad_y)

    cropped = arr_rgb[y0:y1, x0:x1]
    if cropped.size == 0:
        return arr_rgb, False
    return cropped, True


def _apply_clahe_lab(arr_rgb: np.ndarray) -> np.ndarray:
    """Enhance local contrast on the LAB L channel without shifting chroma."""
    lab = cv2.cvtColor(arr_rgb, cv2.COLOR_RGB2LAB)
    l_chan, a_chan, b_chan = cv2.split(lab)
    clahe = cv2.createCLAHE(clipLimit=2.0, tileGridSize=(8, 8))
    l_enhanced = clahe.apply(l_chan)
    merged = cv2.merge((l_enhanced, a_chan, b_chan))
    return cv2.cvtColor(merged, cv2.COLOR_LAB2RGB)


def _normalize_exposure_and_wb(arr_rgb: np.ndarray) -> tuple[np.ndarray, bool]:
    """Apply gentle gamma and bounded gray-world balance only under extreme luminance."""
    lab = cv2.cvtColor(arr_rgb, cv2.COLOR_RGB2LAB)
    mean_lum = float(lab[:, :, 0].mean())
    if 50.0 <= mean_lum <= 210.0:
        return arr_rgb, False

    gamma = 0.75 if mean_lum < 50.0 else 1.25
    lut = np.array(
        [((i / 255.0) ** gamma) * 255.0 for i in range(256)],
        dtype=np.float32,
    )
    adjusted = cv2.LUT(arr_rgb, np.clip(lut, 0, 255).astype(np.uint8)).astype(np.float32)

    # Subtle bounded gray-world white balance so candling hues remain informative.
    channel_means = adjusted.mean(axis=(0, 1))
    gray_mean = float(channel_means.mean())
    if gray_mean > 1.0:
        gains = np.clip(gray_mean / np.maximum(channel_means, 1.0), 0.85, 1.15)
        adjusted = adjusted * gains

    return np.clip(adjusted, 0, 255).astype(np.uint8), True


def preprocess_candling_image(
    rgb: Image.Image,
    *,
    crop_roi: bool = True,
    denoise: bool = True,
    clahe: bool = True,
    normalize: bool = True,
) -> tuple[Image.Image, list[str]]:
    """Preprocess an egg candling image for model inference.

    Always works on a downscaled copy (max 640px) and falls back cleanly to the
    original RGB image on any error.
    """
    fallback = rgb.convert("RGB")
    applied_steps: list[str] = []

    try:
        work = _downscale_copy(fallback)
        arr = np.asarray(work, dtype=np.uint8)
        if arr.size == 0 or arr.ndim != 3:
            return fallback, []

        if crop_roi:
            arr, cropped = _crop_egg_roi(arr)
            if cropped:
                applied_steps.append("roi_crop")

        if denoise:
            arr = cv2.bilateralFilter(arr, d=5, sigmaColor=35, sigmaSpace=35)
            applied_steps.append("denoise")

        if clahe:
            arr = _apply_clahe_lab(arr)
            applied_steps.append("clahe")

        if normalize:
            arr, normalized = _normalize_exposure_and_wb(arr)
            if normalized:
                applied_steps.append("normalize")

        return Image.fromarray(arr, mode="RGB"), applied_steps
    except Exception as exc:
        logger.warning("preprocess_candling_image failed, returning original: %s", exc)
        return fallback, []
