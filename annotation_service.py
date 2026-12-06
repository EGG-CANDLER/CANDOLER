"""AI-assisted candled egg region annotation service via the Gemini REST API.

This module is strictly a visual aid: it asks Gemini to locate candled egg
regions (embryo, air_cell, blood_vessels, egg_outline) and normalizes the
returned bounding boxes into 0..1 image coordinates. All failures degrade
gracefully so the core YOLO prediction pipeline is never affected.
"""

from __future__ import annotations

import base64
import json
import logging
import math
import os
import re
import time
from io import BytesIO

import requests
from PIL import Image, ImageOps, UnidentifiedImageError

import config

logger = logging.getLogger(__name__)

ALLOWED_LABELS = frozenset({"embryo", "air_cell", "blood_vessels", "egg_outline"})
MAX_BOXES = 12
MAX_IMAGE_DIMENSION = 1024
REQUEST_TIMEOUT_SECONDS = 15.0
RETRY_DELAY_SECONDS = 0.5
TRANSIENT_STATUS_CODES = frozenset({429, 500, 502, 503, 504})

GEMINI_ENDPOINT_TEMPLATE = (
    "https://generativelanguage.googleapis.com/v1beta/models/{model}:generateContent"
)

_ANNOTATION_PROMPT = (
    "You are inspecting a candled chicken egg photograph. "
    "Locate any clearly visible regions from this exact allowed class list: "
    '"embryo", "air_cell", "blood_vessels", "egg_outline". '
    "Return JSON only as an array of objects, each with:\n"
    '- "label": one of "embryo", "air_cell", "blood_vessels", "egg_outline"\n'
    '- "box_2d": [ymin, xmin, ymax, xmax] integers normalized to a 0-1000 scale '
    "(origin 0,0 at top-left)\n"
    '- "confidence": optional float between 0.0 and 1.0\n'
    "Rules:\n"
    "- Omit any class you cannot clearly see rather than guessing.\n"
    "- Do not invent boxes or use any label outside the four allowed classes.\n"
    "- If the image is not a candled egg or no regions are visible, return an empty array []."
)

_RESPONSE_SCHEMA = {
    "type": "ARRAY",
    "items": {
        "type": "OBJECT",
        "properties": {
            "label": {
                "type": "STRING",
                "enum": ["embryo", "air_cell", "blood_vessels", "egg_outline"],
            },
            "box_2d": {
                "type": "ARRAY",
                "items": {"type": "INTEGER"},
                "description": "Bounding box [ymin, xmin, ymax, xmax] on a 0-1000 scale.",
            },
            "confidence": {
                "type": "NUMBER",
                "description": "Visual confidence between 0.0 and 1.0.",
            },
        },
        "required": ["label", "box_2d"],
    },
}

_FENCE_RE = re.compile(r"^\s*```(?:json)?\s*(.*?)\s*```\s*$", re.DOTALL | re.IGNORECASE)


def _resolve_api_key(api_key: str | None = None) -> str:
    if api_key is not None:
        return api_key.strip()
    env_val = os.environ.get("GEMINI_API_KEY")
    if env_val is not None:
        return env_val.strip()
    return (getattr(config, "GEMINI_API_KEY", "") or "").strip()


def _resolve_model(model: str | None = None) -> str:
    if model is not None and model.strip():
        return model.strip()
    env_val = os.environ.get("GEMINI_MODEL")
    if env_val is not None and env_val.strip():
        return env_val.strip()
    return (getattr(config, "GEMINI_MODEL", "") or "gemini-3.5-flash-lite").strip()


def _prepare_downscaled_jpeg(jpeg_bytes: bytes) -> bytes:
    """Decode image bytes, apply EXIF orientation, and downscale to <= 1024px."""
    if not jpeg_bytes:
        raise ValueError("Empty image bytes")
    try:
        img = Image.open(BytesIO(jpeg_bytes))
        img.load()
    except (UnidentifiedImageError, OSError) as exc:
        raise ValueError(f"Invalid image bytes: {exc}") from exc

    img = ImageOps.exif_transpose(img)
    if max(img.size) > MAX_IMAGE_DIMENSION:
        img.thumbnail((MAX_IMAGE_DIMENSION, MAX_IMAGE_DIMENSION), Image.Resampling.LANCZOS)
    rgb = img.convert("RGB")
    buf = BytesIO()
    rgb.save(buf, format="JPEG", quality=85)
    return buf.getvalue()


def _strip_markdown_fences(raw_text: str) -> str:
    text = raw_text.strip()
    match = _FENCE_RE.match(text)
    if match:
        return match.group(1).strip()
    return text


def _extract_candidate_text(response_json: dict) -> str | None:
    """Pull the JSON text from Gemini's generateContent response body."""
    if not isinstance(response_json, dict):
        return None
    candidates = response_json.get("candidates")
    if not isinstance(candidates, list) or not candidates:
        return None
    content = candidates[0].get("content") if isinstance(candidates[0], dict) else None
    if not isinstance(content, dict):
        return None
    parts = content.get("parts")
    if not isinstance(parts, list):
        return None
    for part in parts:
        if not isinstance(part, dict):
            continue
        if part.get("thought"):
            continue
        text = part.get("text")
        if isinstance(text, str) and text.strip():
            return text
    return None


def _clamp01(value: float) -> float:
    return max(0.0, min(1.0, value))


def _sanitize_confidence(raw_conf) -> float | None:
    if raw_conf is None or isinstance(raw_conf, bool):
        return None
    try:
        val = float(raw_conf)
    except (TypeError, ValueError):
        return None
    if not math.isfinite(val):
        return None
    return round(_clamp01(val), 4)


def _convert_box_2d(raw_box) -> dict[str, float] | None:
    """Convert Gemini [ymin, xmin, ymax, xmax] (0-1000) to {x, y, w, h} (0-1)."""
    if not isinstance(raw_box, (list, tuple)) or len(raw_box) != 4:
        return None
    coords: list[float] = []
    for item in raw_box:
        if isinstance(item, bool):
            return None
        try:
            num = float(item)
        except (TypeError, ValueError):
            return None
        if not math.isfinite(num):
            return None
        coords.append(num / 1000.0)

    ymin, xmin, ymax, xmax = (_clamp01(c) for c in coords)
    width = xmax - xmin
    height = ymax - ymin
    if width <= 0.0 or height <= 0.0:
        return None

    x = round(xmin, 4)
    y = round(ymin, 4)
    w = round(width, 4)
    h = round(height, 4)
    if w <= 0.0 or h <= 0.0:
        return None
    return {"x": x, "y": y, "w": w, "h": h}


def _parse_and_sanitize_detections(raw_text: str) -> tuple[list[dict], bool]:
    """Parse Gemini JSON text and return (sanitized_detections, parse_ok)."""
    cleaned = _strip_markdown_fences(raw_text)
    try:
        parsed = json.loads(cleaned)
    except (json.JSONDecodeError, TypeError, ValueError) as exc:
        logger.warning("Gemini annotation JSON parse failed: %s", exc)
        return [], False

    if isinstance(parsed, dict):
        for key in ("detections", "objects", "items", "annotations"):
            if isinstance(parsed.get(key), list):
                parsed = parsed[key]
                break

    if not isinstance(parsed, list):
        logger.warning("Gemini annotation JSON was not a list: %s", type(parsed).__name__)
        return [], False

    results: list[dict] = []
    for entry in parsed:
        if len(results) >= MAX_BOXES:
            break
        if not isinstance(entry, dict):
            continue
        raw_label = entry.get("label")
        if not isinstance(raw_label, str):
            continue
        label = raw_label.strip().lower()
        if label not in ALLOWED_LABELS:
            continue

        box = _convert_box_2d(entry.get("box_2d"))
        if box is None:
            continue

        results.append(
            {
                "label": label,
                "confidence": _sanitize_confidence(entry.get("confidence")),
                "box": box,
            }
        )

    return results, True


def annotate_egg_image_with_status(
    jpeg_bytes: bytes,
    *,
    api_key: str | None = None,
    model: str | None = None,
    timeout: float = REQUEST_TIMEOUT_SECONDS,
) -> tuple[list[dict], str | None]:
    """Call Gemini to locate candled egg structures.

    Never raises. Returns (detections, warning_message), where warning_message is
    None on a successful Gemini response (even if detections is []).
    """
    resolved_key = _resolve_api_key(api_key)
    if not resolved_key:
        logger.warning("AI annotation skipped: GEMINI_API_KEY is not configured.")
        return [], "AI annotation is not configured."

    try:
        scaled_jpeg = _prepare_downscaled_jpeg(jpeg_bytes)
    except ValueError as exc:
        logger.warning("AI annotation skipped: %s", exc)
        return [], "Invalid image data for annotation."

    resolved_model = _resolve_model(model)
    url = GEMINI_ENDPOINT_TEMPLATE.format(model=resolved_model)
    headers = {
        "Content-Type": "application/json",
        "x-goog-api-key": resolved_key,
    }
    payload = {
        "contents": [
            {
                "parts": [
                    {
                        "inline_data": {
                            "mime_type": "image/jpeg",
                            "data": base64.b64encode(scaled_jpeg).decode("ascii"),
                        }
                    },
                    {"text": _ANNOTATION_PROMPT},
                ]
            }
        ],
        "generationConfig": {
            "temperature": 0.1,
            "responseMimeType": "application/json",
            "responseSchema": _RESPONSE_SCHEMA,
        },
    }

    last_warning = "Annotation service unavailable."
    for attempt in range(2):
        try:
            response = requests.post(url, headers=headers, json=payload, timeout=timeout)
        except requests.Timeout:
            last_warning = "Annotation request timed out."
            logger.warning("Gemini annotation attempt %d timed out", attempt + 1)
            if attempt == 0:
                time.sleep(RETRY_DELAY_SECONDS)
                continue
            return [], last_warning
        except requests.RequestException as exc:
            last_warning = "Annotation service unreachable."
            logger.warning("Gemini annotation request error (attempt %d): %s", attempt + 1, exc)
            if attempt == 0:
                time.sleep(RETRY_DELAY_SECONDS)
                continue
            return [], last_warning
        except Exception as exc:
            logger.warning("Unexpected error calling Gemini annotation: %s", exc)
            return [], "Annotation service error."

        if response.status_code in TRANSIENT_STATUS_CODES:
            last_warning = f"Annotation service busy (HTTP {response.status_code})."
            logger.warning(
                "Gemini annotation transient HTTP %s on attempt %d",
                response.status_code,
                attempt + 1,
            )
            if attempt == 0:
                time.sleep(RETRY_DELAY_SECONDS)
                continue
            return [], last_warning

        if response.status_code >= 400:
            logger.warning(
                "Gemini annotation failed with HTTP %s: %s",
                response.status_code,
                (response.text or "")[:300],
            )
            return [], "Annotation service returned an error."

        try:
            body = response.json()
        except ValueError as exc:
            logger.warning("Gemini annotation returned non-JSON HTTP body: %s", exc)
            return [], "Annotation service returned invalid data."

        candidate_text = _extract_candidate_text(body)
        if not candidate_text:
            logger.warning("Gemini annotation returned empty candidates/text.")
            return [], "Annotation model returned no output."

        detections, parse_ok = _parse_and_sanitize_detections(candidate_text)
        if not parse_ok:
            return [], "Annotation model returned malformed output."
        return detections, None

    return [], last_warning


def annotate_egg_image(jpeg_bytes: bytes) -> list[dict]:
    """Locate candled egg regions via Gemini and return normalized bounding boxes.

    Never raises into callers; returns [] on any failure.
    """
    try:
        detections, _ = annotate_egg_image_with_status(jpeg_bytes)
        return detections
    except Exception as exc:
        logger.warning("Unexpected annotation failure: %s", exc)
        return []
