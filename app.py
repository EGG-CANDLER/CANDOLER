"""
CANDOLER backend — Flask API (Supabase edition).

* Verifies the Supabase JWT (Bearer token) on EVERY /api route.
* Runs YOLO prediction via the sealed predict.py + models/egg_candling_best.pt.
* /api/analyze validates, predicts, uploads the image to Supabase Storage
  (bucket: egg-images) and inserts a row into Postgres (egg_scans) in ONE request.
* Secrets are read from environment variables; CORS origins come from
  ALLOWED_ORIGINS. Runs under gunicorn in production.

Training code lives in training/ and is NOT part of this deployment.
"""

from __future__ import annotations

import base64
import os
from dotenv import load_dotenv
load_dotenv()
import uuid
from datetime import datetime, timedelta, timezone
from functools import wraps
from io import BytesIO

import jwt  # PyJWT
import numpy as np
import requests
from flask import Flask, g, jsonify, request
from flask_cors import CORS
from flask_limiter import Limiter
from flask_limiter.util import get_remote_address
from PIL import Image, UnidentifiedImageError

from config import (
    ANNOTATE_RATE_LIMIT,
    DARK_MEAN_THRESHOLD,
    ENABLE_AI_ANNOTATION,
    ENABLE_IMAGE_ENHANCEMENT,
    GEMINI_API_KEY,
    LIGHT_OVEREXPOSED_PCT,
    MAX_IMAGE_BYTES,
    MAX_IMAGE_DIMENSION,
    MIN_CONFIDENCE,
    MIN_IMAGE_HEIGHT,
    MIN_IMAGE_WIDTH,
    MODEL_PATH,
)
from annotation_service import annotate_egg_image, annotate_egg_image_with_status
from image_processing import analyze_image_factors, preprocess_candling_image
from predict import (
    MODEL_MISSING_MESSAGE,
    ModelNotTrainedError,
    load_model,
    model_is_ready,
    predict_image,
)

# ------------------------------------------------------------------
# Environment-driven configuration
# ------------------------------------------------------------------
SUPABASE_URL = os.environ.get("SUPABASE_URL", "").rstrip("/")
SUPABASE_SERVICE_KEY = os.environ.get("SUPABASE_SERVICE_KEY", "")
SUPABASE_JWT_SECRET = os.environ.get("SUPABASE_JWT_SECRET", "")
IMAGE_BUCKET = "egg-images"

_origins_raw = os.environ.get("ALLOWED_ORIGINS", "")
if _origins_raw:
    ALLOWED_ORIGINS = [o.strip() for o in _origins_raw.split(",") if o.strip()]
else:
    # Local dev fallback for the Vite dev server.
    ALLOWED_ORIGINS = ["http://localhost:5173", "http://127.0.0.1:5173"]

try:
    FLASK_DEBUG = os.environ.get("FLASK_DEBUG", "false").lower() == "true"
except AttributeError:
    FLASK_DEBUG = False

# Rate limit for POST /api/analyze (configurable via env var, e.g. "30/minute")
ANALYZE_RATE_LIMIT = os.environ.get("ANALYZE_RATE_LIMIT", "30/minute")


def _rate_limit_key() -> str:
    """Use authenticated user_id when available, fall back to client IP."""
    try:
        user = g.get("user")
        if user and user.get("user_id"):
            return f"user:{user['user_id']}"
    except Exception:
        pass
    return f"ip:{get_remote_address()}"


limiter = Limiter(
    key_func=_rate_limit_key,
    storage_uri="memory://",
    default_limits=[],
)


def _validate_startup() -> None:
    """Fail fast if required backend configuration is missing.

    Messages name the missing variable only — never its value.
    """
    missing = []
    if not SUPABASE_URL:
        missing.append("SUPABASE_URL")
    if not SUPABASE_SERVICE_KEY:
        missing.append("SUPABASE_SERVICE_KEY")
    if not SUPABASE_JWT_SECRET:
        missing.append("SUPABASE_JWT_SECRET")
    if missing:
        names = ", ".join(missing)
        raise RuntimeError(
            f"Missing required backend configuration: {names}. "
            "Copy .env.example to .env and fill in the values."
        )
    if not _origins_raw:
        print(
            "WARNING: ALLOWED_ORIGINS is not set. "
            "CORS will only allow http://localhost:5173 and http://127.0.0.1:5173."
        )

app = Flask(__name__)
CORS(
    app,
    origins=ALLOWED_ORIGINS,
    allow_headers=["Content-Type", "Authorization"],
    methods=["GET", "POST", "DELETE", "OPTIONS"],
    supports_credentials=False,
)
limiter.init_app(app)


# ------------------------------------------------------------------
# Authentication (Supabase JWT with JWKS & Secret Support)
# ------------------------------------------------------------------
_jwk_client = None


def _get_jwk_client():
    global _jwk_client
    if _jwk_client is None and SUPABASE_URL:
        jwks_url = f"{SUPABASE_URL}/auth/v1/.well-known/jwks.json"
        _jwk_client = jwt.PyJWKClient(jwks_url, timeout=10)
    return _jwk_client


def _extract_token() -> str | None:
    header = request.headers.get("Authorization", "")
    if header[:7].lower() == "bearer ":
        return header[7:].strip()
    return None


def _verify_token():
    """Return (user, None) on success, or (None, (response_dict, http_code)) on failure."""
    token = _extract_token()
    if not token:
        app.logger.warning("Auth failed: Missing bearer token")
        return None, ({"error": "token_missing", "message": "Missing bearer token"}, 401)

    try:
        header = jwt.get_unverified_header(token)
        token_alg = header.get("alg", "HS256")
        kid = header.get("kid")
    except Exception as e:
        app.logger.warning(f"Could not parse token header: {e}")
        token_alg = "HS256"
        kid = None

    payload = None
    # 1. Asymmetric token (ES256 / RS256) -> verify against Supabase JWKS public keys
    if token_alg in ["ES256", "RS256"]:
        try:
            jwk_client = _get_jwk_client()
            if jwk_client:
                signing_key = jwk_client.get_signing_key_from_jwt(token)
                payload = jwt.decode(
                    token,
                    signing_key.key,
                    algorithms=[token_alg],
                    audience="authenticated",
                )
        except jwt.PyJWTError as e:
            app.logger.warning(f"Auth failed: Asymmetric verification failed ({e})")
            return None, ({"error": "token_invalid", "message": f"Invalid token: {e}"}, 401)
        except Exception as e:
            app.logger.warning(f"Auth failed: JWKS fetch failed ({e})")

    # 2. Symmetric token (HS256 / HS384 / HS512) or fallback -> verify with SUPABASE_JWT_SECRET
    if payload is None:
        if not SUPABASE_JWT_SECRET:
            app.logger.error("Auth failed: SUPABASE_JWT_SECRET is missing")
            return None, ({"error": "server_misconfigured", "message": "Server not configured: SUPABASE_JWT_SECRET is missing"}, 503)

        try:
            allowed_algs = ["HS256", "HS384", "HS512"]
            payload = jwt.decode(
                token,
                SUPABASE_JWT_SECRET,
                algorithms=allowed_algs,
                audience="authenticated",
            )
        except jwt.ExpiredSignatureError:
            app.logger.warning("Auth failed: Token expired")
            return None, ({"error": "token_expired", "message": "Token expired"}, 401)
        except jwt.InvalidAudienceError as err:
            app.logger.warning(f"Auth failed: Invalid audience ({err})")
            return None, ({"error": "token_invalid", "message": f"Invalid token audience: {err}"}, 401)
        except jwt.InvalidTokenError as error:
            app.logger.warning(f"Auth failed: Invalid token ({error})")
            return None, ({"error": "token_invalid", "message": f"Invalid token: {error}"}, 401)

    # Verify issuer against Supabase project URL (accept base URL, /auth/v1 suffix, or 'supabase')
    issuer = payload.get("iss")
    if issuer and SUPABASE_URL:
        expected_issuers = {SUPABASE_URL, f"{SUPABASE_URL}/auth/v1", "supabase"}
        if issuer not in expected_issuers:
            app.logger.warning(f"Auth failed: Invalid issuer '{issuer}'. Expected one of {expected_issuers}")
            return None, ({"error": "token_invalid", "message": f"Invalid token issuer: {issuer}"}, 401)

    user_id = payload.get("sub")
    if not user_id:
        app.logger.warning("Auth failed: Token has no subject claim")
        return None, ({"error": "token_invalid", "message": "Token has no subject (sub) claim"}, 401)
    return {"user_id": user_id, "email": payload.get("email")}, None


def auth_required(func):
    """Require a valid Supabase Bearer token on every /api route."""

    @wraps(func)
    def wrapper(*args, **kwargs):
        if request.method == "OPTIONS":
            return func(*args, **kwargs)
        user, error = _verify_token()
        if error:
            error_data, code = error
            return jsonify({
                "success": False,
                **error_data,
            }), code
        g.user = user
        return func(*args, **kwargs)

    return wrapper


def _current_user_id() -> str:
    return g.user["user_id"]


@app.errorhandler(429)
def _rate_limit_exceeded(error):
    return jsonify(
        {
            "success": False,
            "code": "RATE_LIMIT_EXCEEDED",
            "message": "Too many analyze requests. Please slow down and try again later.",
        }
    ), 429


# ------------------------------------------------------------------
# Supabase helpers (Postgres + Storage over REST, service role key)
# ------------------------------------------------------------------
def _supabase_configured() -> bool:
    return bool(SUPABASE_URL and SUPABASE_SERVICE_KEY)


def _require_supabase() -> None:
    if not _supabase_configured():
        raise RuntimeError(
            "Supabase not configured. Set SUPABASE_URL and SUPABASE_SERVICE_KEY."
        )


def _service_headers(content_type: str = "application/json") -> dict:
    return {
        "apikey": SUPABASE_SERVICE_KEY,
        "Authorization": f"Bearer {SUPABASE_SERVICE_KEY}",
        "Content-Type": content_type,
    }


_VALID_SHELL_COLORS = {"white", "brown", "dark_brown", "unknown"}
_VALID_SHELL_THICKNESSES = {"thin", "normal", "thick", "unknown"}
_VALID_LIGHT_INPUTS = {"auto", "low", "normal", "high"}

# Cached schema compatibility flag for pre/post-migration 003 safety:
# None = not yet checked, True = factor columns exist, False = missing (skip on insert).
_FACTOR_COLUMNS_AVAILABLE: bool | None = None

# Cached schema compatibility flag for pre/post-migration 004 safety:
# None = not yet checked, True = detections column exists, False = missing (skip on update).
_DETECTIONS_COLUMN_AVAILABLE: bool | None = None

ANNOTATION_DISCLAIMER = "AI-assisted visual overlay, not a trained detection model"
_DEFAULT_ANNOTATE_EGG_IMAGE = annotate_egg_image


def _annotation_enabled() -> bool:
    return bool(ENABLE_AI_ANNOTATION and (GEMINI_API_KEY or "").strip())


def _normalize_enum(value, allowed: set[str], default: str) -> str:
    if not isinstance(value, str):
        return default
    cleaned = value.strip().lower().replace("-", "_").replace(" ", "_")
    return cleaned if cleaned in allowed else default


def _is_missing_column_error(error: Exception) -> bool:
    """Return True if an HTTP/PostgREST error indicates an unknown/missing column."""
    parts = [str(error)]
    response = getattr(error, "response", None)
    if response is not None:
        try:
            parts.append(response.text or "")
        except Exception:
            pass
    haystack = " ".join(parts).lower()
    if "pgrst204" in haystack or "42703" in haystack or "unknown column" in haystack:
        return True
    if "column" in haystack and ("does not exist" in haystack or "could not find" in haystack):
        return True
    return False


def _insert_scan(row: dict) -> dict:
    _require_supabase()
    response = requests.post(
        f"{SUPABASE_URL}/rest/v1/egg_scans",
        headers={**_service_headers(), "Prefer": "return=representation"},
        json=row,
        timeout=60,
    )
    response.raise_for_status()
    data = response.json()
    return data[0] if data else row


def _insert_scan_safe(base_row: dict, factor_fields: dict) -> dict:
    """Insert egg_scans row with factor columns, falling back if migration 003 is not yet applied."""
    global _FACTOR_COLUMNS_AVAILABLE

    if _FACTOR_COLUMNS_AVAILABLE is False:
        return _insert_scan(base_row)

    try:
        saved = _insert_scan({**base_row, **factor_fields})
        _FACTOR_COLUMNS_AVAILABLE = True
        return saved
    except Exception as error:
        if _is_missing_column_error(error):
            _FACTOR_COLUMNS_AVAILABLE = False
            app.logger.warning(
                "egg_scans factor columns not found in database (migration 003 pending); "
                "retrying insert without factor columns."
            )
            return _insert_scan(base_row)
        raise


def _get_scan(log_id: int) -> dict | None:
    _require_supabase()
    response = requests.get(
        f"{SUPABASE_URL}/rest/v1/egg_scans",
        headers=_service_headers(),
        params=[
            ("select", "*"),
            ("id", f"eq.{log_id}"),
            ("user_id", f"eq.{_current_user_id()}"),
            ("limit", "1"),
        ],
        timeout=60,
    )
    response.raise_for_status()
    rows = response.json()
    return rows[0] if rows else None


def _update_scan(log_id: int, patch: dict) -> dict | None:
    _require_supabase()
    response = requests.patch(
        f"{SUPABASE_URL}/rest/v1/egg_scans",
        headers={**_service_headers(), "Prefer": "return=representation"},
        params=[("id", f"eq.{log_id}"), ("user_id", f"eq.{_current_user_id()}")],
        json=patch,
        timeout=60,
    )
    response.raise_for_status()
    data = response.json()
    return data[0] if data else None


def _save_scan_detections_safe(scan_id: int, detections: list[dict]) -> bool:
    """Persist detections to egg_scans.detections, skipping cleanly if migration 004 is pending."""
    global _DETECTIONS_COLUMN_AVAILABLE

    if _DETECTIONS_COLUMN_AVAILABLE is False:
        return False

    try:
        _update_scan(scan_id, {"detections": detections})
        _DETECTIONS_COLUMN_AVAILABLE = True
        return True
    except Exception as error:
        if _is_missing_column_error(error):
            _DETECTIONS_COLUMN_AVAILABLE = False
            app.logger.warning(
                "egg_scans.detections column not found in database (migration 004 pending); "
                "skipping annotation persistence."
            )
            return False
        app.logger.warning(f"Failed to persist detections for scan {scan_id}: {error}")
        return False


def _run_annotation(image_bytes: bytes) -> tuple[list[dict], str | None]:
    if annotate_egg_image is _DEFAULT_ANNOTATE_EGG_IMAGE:
        return annotate_egg_image_with_status(image_bytes, api_key=GEMINI_API_KEY)
    detections = annotate_egg_image(image_bytes)
    return (detections if isinstance(detections, list) else []), None


def _delete_scan(log_id: int) -> bool:
    _require_supabase()
    response = requests.delete(
        f"{SUPABASE_URL}/rest/v1/egg_scans",
        headers=_service_headers(),
        params=[("id", f"eq.{log_id}"), ("user_id", f"eq.{_current_user_id()}")],
        timeout=60,
    )
    response.raise_for_status()
    return True


def delete_from_storage(image_url: str | None) -> bool:
    """Extract object path from public storage URL and remove it from Supabase Storage."""
    if not image_url or f"/{IMAGE_BUCKET}/" not in image_url:
        return False
    _require_supabase()
    try:
        # URL format: .../storage/v1/object/public/egg-images/<object_path>
        object_path = image_url.split(f"/{IMAGE_BUCKET}/", 1)[1].split("?")[0]
        if not object_path:
            return False
        response = requests.delete(
            f"{SUPABASE_URL}/storage/v1/object/{IMAGE_BUCKET}/{object_path}",
            headers=_service_headers(),
            timeout=60,
        )
        return response.status_code in (200, 204)
    except Exception as e:
        app.logger.warning(f"Failed to delete storage file {image_url}: {e}")
        return False


def _query_scans(
    status_mode: str, day: str | None, date: str | None, page: int, per_page: int
):
    """Return (rows, total) for the current user with status/day/date filters.

    status_mode can be 'active', 'archived', or 'trash'.
    """
    _require_supabase()
    params = [
        ("select", "*"),
        ("user_id", f"eq.{_current_user_id()}"),
        ("order", "created_at.desc"),
        ("limit", str(per_page)),
        ("offset", str((page - 1) * per_page)),
    ]
    if status_mode == "trash":
        params.append(("deleted_at", "not.is.null"))
    elif status_mode == "archived":
        params.append(("deleted_at", "is.null"))
        params.append(("is_archived", "eq.true"))
    else:  # active (logs)
        params.append(("deleted_at", "is.null"))
        params.append(("is_archived", "eq.false"))
    if day:
        normalized = day.replace("_", " ").strip()
        if normalized.isdigit():
            normalized = f"Day {normalized}"
        params.append(("predicted_day", f"eq.{normalized}"))
    if date:
        try:
            start = datetime.strptime(date, "%Y-%m-%d")
        except ValueError:
            start = None
        if start:
            end = start + timedelta(days=1)
            params.append(
                (
                    "and",
                    f"(created_at.gte.{start.strftime('%Y-%m-%d')},"
                    f"created_at.lt.{end.strftime('%Y-%m-%d')})",
                )
            )
    headers = {**_service_headers(), "Prefer": "count=representation"}
    response = requests.get(
        f"{SUPABASE_URL}/rest/v1/egg_scans",
        headers=headers,
        params=params,
        timeout=60,
    )
    response.raise_for_status()
    rows = response.json()
    total = len(rows)
    content_range = response.headers.get("Content-Range", "")
    if "/" in content_range:
        try:
            total = int(content_range.rsplit("/", 1)[-1])
        except ValueError:
            pass
    return rows, total


def upload_to_storage(jpeg_bytes: bytes, day_label: str | None) -> str:
    """Upload JPEG bytes to the egg-images bucket, organized by predicted day."""
    _require_supabase()
    folder = day_label.replace(" ", "_") if day_label else "unassigned"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d_%H%M%S")
    filename = f"{stamp}_{uuid.uuid4().hex[:8]}.jpg"
    object_path = f"{folder}/{filename}"
    headers = _service_headers("image/jpeg")
    headers["x-upsert"] = "true"
    response = requests.post(
        f"{SUPABASE_URL}/storage/v1/object/{IMAGE_BUCKET}/{object_path}",
        headers=headers,
        data=jpeg_bytes,
        timeout=60,
    )
    response.raise_for_status()
    return f"{SUPABASE_URL}/storage/v1/object/public/{IMAGE_BUCKET}/{object_path}"


# ------------------------------------------------------------------
# Image validation (kept from the original app: min 64x64 + brightness)
# ------------------------------------------------------------------
def decode_image_payload(payload: str) -> bytes:
    if not payload:
        raise ValueError("No image received")
    data = payload.split(",", 1)[1] if "," in payload else payload
    return base64.b64decode(data)


def validate_image_bytes(image_bytes: bytes):
    warnings: list[str] = []
    if not image_bytes:
        raise ValueError("Image is empty")
    if len(image_bytes) > MAX_IMAGE_BYTES:
        raise ValueError(
            f"Image is too large ({len(image_bytes)} bytes). "
            f"Maximum allowed size is {MAX_IMAGE_BYTES} bytes."
        )
    try:
        image = Image.open(BytesIO(image_bytes))
        image.load()
    except (UnidentifiedImageError, OSError) as error:
        raise ValueError(f"Image could not be opened: {error}") from error

    width, height = image.size
    if width < MIN_IMAGE_WIDTH or height < MIN_IMAGE_HEIGHT:
        raise ValueError(
            f"Image is too small ({width}x{height}). "
            f"Need at least {MIN_IMAGE_WIDTH}x{MIN_IMAGE_HEIGHT}."
        )
    if width > MAX_IMAGE_DIMENSION or height > MAX_IMAGE_DIMENSION:
        raise ValueError(
            f"Image dimensions too large ({width}x{height}). "
            f"Maximum allowed dimension is {MAX_IMAGE_DIMENSION}px."
        )

    # Downscale image if larger than 1024px to prevent OOM on memory-constrained servers
    if width > 1024 or height > 1024:
        image.thumbnail((1024, 1024), Image.Resampling.LANCZOS)

    rgb = image.convert("RGB")
    array = np.asarray(rgb, dtype=np.float32)
    if array.size == 0:
        raise ValueError("Image contains no pixels")

    if float(array.mean()) < DARK_MEAN_THRESHOLD:
        warnings.append(
            "Lighting recommendation: Candling illumination appears low. "
            "For optimal accuracy, align the candling light source directly beneath the egg."
        )
    return rgb, warnings


def _to_jpeg(rgb: Image.Image) -> bytes:
    buffer = BytesIO()
    rgb.save(buffer, format="JPEG", quality=95)
    return buffer.getvalue()


def _predict_from_bytes(jpeg_bytes: bytes) -> dict:
    """Run YOLO prediction directly from image bytes via PIL (no temp file)."""
    image = Image.open(BytesIO(jpeg_bytes))
    image.load()
    return predict_image(image)


# ------------------------------------------------------------------
# Row formatting
# ------------------------------------------------------------------
def _build_factor_recommendations(
    *,
    image_metrics: dict,
    shell_color: str,
    shell_thickness: str,
    light_input: str,
    confidence_ratio: float,
) -> list[str]:
    """Generate advisory recommendations from candling factors without altering predictions."""
    recs: list[str] = []
    measured_light = image_metrics.get("light_condition", "optimal")
    clipped_pct = float(image_metrics.get("clipped_pct") or 0.0)
    is_overexposed = measured_light == "overexposed" or clipped_pct >= LIGHT_OVEREXPOSED_PCT

    if measured_light == "low":
        recs.append(
            "Low candling light detected: use a stronger or closer candling light "
            "aligned directly beneath the egg."
        )
    elif light_input == "low":
        recs.append(
            "Operator noted dim candling light: verify light alignment or increase "
            "torch intensity if internal structures look faint."
        )

    if is_overexposed:
        recs.append(
            "Overexposed glare detected: excessive light can wash out blood vessels "
            "and fine embryonic features; reduce light intensity or shade edge leakage."
        )

    if (shell_color in {"brown", "dark_brown"} or shell_thickness == "thick") and confidence_ratio < 0.75:
        recs.append(
            "Dense or dark eggshell can reduce light transmission and visibility; "
            "verify with a higher-intensity candling light."
        )

    if shell_thickness == "thin" and (is_overexposed or light_input == "high"):
        recs.append(
            "Thin shell under strong light may cause light bleed and reduced contrast; "
            "slightly lower candling light intensity."
        )

    return recs


def _row_to_dict(row: dict) -> dict:
    created = row.get("created_at")
    date_s = time_s = date_d = time_d = ""
    if created:
        try:
            parsed = datetime.fromisoformat(str(created).replace("Z", "+00:00"))
            date_s = parsed.strftime("%Y-%m-%d")
            time_s = parsed.strftime("%H:%M:%S")
            date_d = parsed.strftime("%B %d, %Y")
            time_d = parsed.strftime("%I:%M %p").lstrip("0")
        except ValueError:
            pass
    stage = row.get("stage")
    light_condition = row.get("light_condition")
    light_intensity_score = row.get("light_intensity_score")
    shell_color = row.get("shell_color") or "unknown"
    shell_thickness = row.get("shell_thickness") or "unknown"
    raw_metrics = row.get("image_metrics")
    image_metrics = raw_metrics if isinstance(raw_metrics, dict) else {}
    raw_detections = row.get("detections")
    detections = raw_detections if isinstance(raw_detections, list) else None

    return {
        "id": row.get("id"),
        "image_url": row.get("image_url"),
        "predicted_day": row.get("predicted_day"),
        "stage": stage,
        "development_stage": stage,
        "confidence": row.get("confidence"),
        "top_predictions": row.get("top_predictions") or [],
        "low_confidence": bool(row.get("low_confidence")),
        "warning": row.get("warning"),
        "is_archived": bool(row.get("is_archived")),
        "deleted_at": row.get("deleted_at"),
        "is_trashed": bool(row.get("deleted_at")),
        "light_condition": light_condition,
        "light_intensity_score": light_intensity_score,
        "shell_color": shell_color,
        "shell_thickness": shell_thickness,
        "image_metrics": image_metrics,
        "detections": detections,
        "factors": {
            "light_condition": light_condition,
            "light_intensity_score": light_intensity_score,
            "shell_color": shell_color,
            "shell_thickness": shell_thickness,
            "image_metrics": image_metrics,
        },
        "created_at": row.get("created_at"),
        "date": date_s,
        "time": time_s,
        "date_display": date_d,
        "time_display": time_d,
    }


# ------------------------------------------------------------------
# Routes
# ------------------------------------------------------------------
@app.get("/")
def home():
    return jsonify(
        {
            "success": True,
            "service": "CANDOLER API",
            "endpoints": [
                "/api/status",
                "/api/analyze",
                "/api/annotate",
                "/api/logs",
                "/api/logs/<id>",
                "/api/logs/<id>/archive",
                "/api/logs/<id>/restore",
                "/api/logs/<id>/trash",
                "/api/logs/<id>/restore-trash",
                "/api/archives",
                "/api/trash",
            ],
        }
    )


@app.get("/api/status")
def api_status():
    ready = model_is_ready()
    if ready:
        try:
            load_model()
        except Exception:
            pass

    user = None
    token = _extract_token()
    if token and SUPABASE_JWT_SECRET:
        try:
            payload = jwt.decode(
                token,
                SUPABASE_JWT_SECRET,
                algorithms=["HS256"],
                audience="authenticated",
            )
            user = {"user_id": payload.get("sub"), "email": payload.get("email")}
        except jwt.PyJWTError:
            pass

    return jsonify(
        {
            "success": True,
            "model_ready": model_is_ready(),
            "model_path": str(MODEL_PATH),
            "model_message": None if model_is_ready() else MODEL_MISSING_MESSAGE,
            "min_confidence": MIN_CONFIDENCE,
            "supabase_configured": _supabase_configured(),
            "annotation_enabled": _annotation_enabled(),
            "user": user,
        }
    )


@app.post("/api/annotate")
@auth_required
@limiter.limit(lambda: ANNOTATE_RATE_LIMIT)
def api_annotate():
    """Run optional AI-assisted visual region annotation on a saved scan image."""
    if not _annotation_enabled():
        return jsonify(
            {
                "success": False,
                "code": "ANNOTATION_DISABLED",
                "message": "AI annotation is disabled or not configured.",
            }
        ), 503

    payload = request.get_json(silent=True) or {}
    raw_scan_id = payload.get("scan_id")
    if isinstance(raw_scan_id, bool):
        return jsonify({"success": False, "message": "Invalid scan_id."}), 400
    try:
        scan_id = int(raw_scan_id)
    except (TypeError, ValueError):
        return jsonify({"success": False, "message": "scan_id is required."}), 400
    if scan_id <= 0:
        return jsonify({"success": False, "message": "Invalid scan_id."}), 400

    force = bool(payload.get("force"))

    try:
        row = _get_scan(scan_id)
    except Exception as error:
        return jsonify({"success": False, "message": f"Database error: {error}"}), 502
    if row is None:
        return jsonify({"success": False, "message": "Scan not found"}), 404

    existing = row.get("detections")
    if not force and isinstance(existing, list) and len(existing) > 0:
        return jsonify(
            {
                "success": True,
                "scan_id": scan_id,
                "detections": existing,
                "source": "gemini",
                "cached": True,
                "disclaimer": ANNOTATION_DISCLAIMER,
            }
        )

    image_url = row.get("image_url")
    if not image_url:
        return jsonify(
            {
                "success": True,
                "scan_id": scan_id,
                "detections": [],
                "source": "gemini",
                "disclaimer": ANNOTATION_DISCLAIMER,
                "warning": "Stored scan image URL is missing.",
            }
        )

    try:
        img_resp = requests.get(image_url, timeout=15)
        img_resp.raise_for_status()
        image_bytes = img_resp.content
    except Exception as error:
        app.logger.warning(f"Failed to fetch scan {scan_id} image for annotation: {error}")
        return jsonify(
            {
                "success": True,
                "scan_id": scan_id,
                "detections": [],
                "source": "gemini",
                "disclaimer": ANNOTATION_DISCLAIMER,
                "warning": "Could not load stored scan image for annotation.",
            }
        )

    detections, warning = _run_annotation(image_bytes)
    persisted = False
    if warning is None:
        persisted = _save_scan_detections_safe(scan_id, detections)

    response_payload = {
        "success": True,
        "scan_id": scan_id,
        "detections": detections,
        "source": "gemini",
        "disclaimer": ANNOTATION_DISCLAIMER,
        "persisted": persisted,
    }
    if warning:
        response_payload["warning"] = warning
    return jsonify(response_payload)


@app.post("/api/analyze")
@auth_required
@limiter.limit(lambda: ANALYZE_RATE_LIMIT)
def api_analyze():
    """Validate + predict + upload to Storage + insert log — in ONE request."""
    payload = request.get_json(silent=True) or {}
    shell_color = _normalize_enum(payload.get("shell_color"), _VALID_SHELL_COLORS, "unknown")
    shell_thickness = _normalize_enum(
        payload.get("shell_thickness"), _VALID_SHELL_THICKNESSES, "unknown"
    )
    light_input = _normalize_enum(payload.get("light_condition"), _VALID_LIGHT_INPUTS, "auto")

    try:
        image_bytes = decode_image_payload(payload.get("image"))
        rgb, quality_warnings = validate_image_bytes(image_bytes)
    except (ValueError, OSError) as error:
        return jsonify({"success": False, "message": str(error)}), 400

    if not model_is_ready():
        return jsonify(
            {
                "success": False,
                "code": "MODEL_NOT_TRAINED",
                "message": MODEL_MISSING_MESSAGE,
            }
        ), 409

    # Always measure light/contrast factors on the raw validated image.
    image_metrics = analyze_image_factors(rgb)
    measured_light = image_metrics.get("light_condition", "optimal")
    light_intensity_score = image_metrics.get("light_intensity_score")

    original_jpeg_bytes = _to_jpeg(rgb)
    if ENABLE_IMAGE_ENHANCEMENT:
        inference_rgb, applied_steps = preprocess_candling_image(rgb)
        inference_bytes = _to_jpeg(inference_rgb)
    else:
        applied_steps = []
        inference_bytes = original_jpeg_bytes

    image_metrics = {
        **image_metrics,
        "light_input": light_input,
        "preprocessing_applied": applied_steps,
        "enhancement_enabled": ENABLE_IMAGE_ENHANCEMENT,
    }

    try:
        prediction = _predict_from_bytes(inference_bytes)
    except ModelNotTrainedError as error:
        return jsonify(
            {"success": False, "code": "MODEL_NOT_TRAINED", "message": str(error)}
        ), 409
    except Exception as error:
        return jsonify(
            {"success": False, "message": f"YOLO analysis failed: {error}"}
        ), 500

    conf_raw = prediction.get("confidence_raw")
    if conf_raw is None:
        conf_raw = float(prediction.get("confidence") or 0.0) / 100.0
    recommendations = _build_factor_recommendations(
        image_metrics=image_metrics,
        shell_color=shell_color,
        shell_thickness=shell_thickness,
        light_input=light_input,
        confidence_ratio=float(conf_raw),
    )

    # Low-confidence behaviour is preserved: prediction["status"] carries the
    # low-confidence message and prediction["low_confidence"] flags it.
    warnings = list(quality_warnings)
    for rec in recommendations:
        if rec not in warnings:
            warnings.append(rec)
    warning_text = " ".join(warnings) if warnings else None
    if prediction.get("low_confidence"):
        low_msg = prediction.get("status") or "Low confidence"
        warning_text = f"{warning_text} {low_msg}" if warning_text else low_msg

    # Always upload the ORIGINAL validated JPEG, never the enhanced copy.
    try:
        image_url = upload_to_storage(original_jpeg_bytes, prediction.get("predicted_day"))
    except Exception as error:
        return jsonify({"success": False, "message": f"Image upload failed: {error}"}), 502

    base_row = {
        "user_id": _current_user_id(),
        "image_url": image_url,
        "predicted_day": prediction.get("predicted_day"),
        "stage": prediction.get("development_stage"),
        "confidence": prediction.get("confidence"),
        "top_predictions": prediction.get("top_predictions") or [],
        "low_confidence": bool(prediction.get("low_confidence")),
        "warning": warning_text,
        "is_archived": False,
    }
    factor_fields = {
        "light_condition": measured_light,
        "light_intensity_score": light_intensity_score,
        "shell_color": shell_color,
        "shell_thickness": shell_thickness,
        "image_metrics": image_metrics,
    }
    try:
        saved = _insert_scan_safe(base_row, factor_fields)
    except Exception as error:
        return jsonify(
            {"success": False, "message": f"Database save failed: {error}"}
        ), 502

    factors_payload = {
        "light_condition": measured_light,
        "light_intensity_score": light_intensity_score,
        "shell_color": shell_color,
        "shell_thickness": shell_thickness,
        "image_metrics": image_metrics,
    }
    log = _row_to_dict(saved)
    return jsonify(
        {
            "success": True,
            "id": log["id"],
            "log_id": log["id"],
            "saved": True,
            "predicted_day": prediction.get("predicted_day"),
            "raw_predicted_day": prediction.get("raw_predicted_day"),
            "stage": prediction.get("development_stage"),
            "development_stage": prediction.get("development_stage"),
            "confidence": prediction.get("confidence"),
            "top_predictions": prediction.get("top_predictions") or [],
            "low_confidence": bool(prediction.get("low_confidence")),
            "status": prediction.get("status"),
            "warnings": warnings,
            "warning": warning_text,
            "recommendations": recommendations,
            "factors": factors_payload,
            "light_condition": measured_light,
            "light_intensity_score": light_intensity_score,
            "shell_color": shell_color,
            "shell_thickness": shell_thickness,
            "image_metrics": image_metrics,
            "image_url": image_url,
            "date": log["date"],
            "time": log["time"],
            "date_display": log["date_display"],
            "time_display": log["time_display"],
        }
    )


# ------------------------------------------------------------------
# Logs / archives / trash
# ------------------------------------------------------------------
def _handle_list(status_mode: str):
    day = (request.args.get("day") or "").strip()
    date = (request.args.get("date") or "").strip()
    try:
        page = max(int(request.args.get("page") or 1), 1)
    except ValueError:
        page = 1
    try:
        per_page = min(max(int(request.args.get("per_page") or 10), 1), 100)
    except ValueError:
        per_page = 10

    try:
        rows, total = _query_scans(status_mode, day or None, date or None, page, per_page)
    except Exception as error:
        return jsonify({"success": False, "message": f"Database error: {error}"}), 502

    pages = (total + per_page - 1) // per_page if total else 1
    return jsonify(
        {
            "success": True,
            "total": total,
            "page": page,
            "per_page": per_page,
            "pages": pages,
            "logs": [_row_to_dict(row) for row in rows],
        }
    )


@app.get("/api/logs")
@auth_required
def api_logs():
    return _handle_list("active")


@app.get("/api/archives")
@auth_required
def api_archives():
    return _handle_list("archived")


@app.get("/api/trash")
@auth_required
def api_trash():
    return _handle_list("trash")


@app.get("/api/logs/<int:log_id>")
@auth_required
def api_log_detail(log_id: int):
    try:
        row = _get_scan(log_id)
    except Exception as error:
        return jsonify({"success": False, "message": f"Database error: {error}"}), 502
    if row is None:
        return jsonify({"success": False, "message": "Log not found"}), 404
    return jsonify({"success": True, "log": _row_to_dict(row)})


def _set_archived(log_id: int, value: bool, active_msg: str, archived_msg: str):
    try:
        row = _get_scan(log_id)
    except Exception as error:
        return jsonify({"success": False, "message": f"Database error: {error}"}), 502
    if row is None:
        return jsonify({"success": False, "message": "Log not found"}), 404
    if row.get("deleted_at"):
        return jsonify(
            {"success": False, "message": "Item is in trash. Restore from trash first."}
        ), 400
    if bool(row.get("is_archived")) == value:
        return jsonify(
            {"success": False, "message": archived_msg if value else active_msg}
        ), 400
    try:
        _update_scan(log_id, {"is_archived": value})
    except Exception as error:
        return jsonify({"success": False, "message": f"Database error: {error}"}), 502
    verb = "archived" if value else "restored"
    return jsonify(
        {
            "success": True,
            "message": f"Detection log {verb} successfully.",
            "log_id": log_id,
        }
    )


@app.post("/api/logs/<int:log_id>/archive")
@auth_required
def archive_log(log_id: int):
    return _set_archived(
        log_id,
        True,
        "This detection is already active.",
        "This detection is already archived.",
    )


@app.post("/api/logs/<int:log_id>/restore")
@auth_required
def restore_log(log_id: int):
    return _set_archived(
        log_id,
        False,
        "This detection is already active.",
        "This detection is already archived.",
    )


@app.post("/api/logs/<int:log_id>/trash")
@auth_required
def trash_log(log_id: int):
    """Move scan to trash (Logs -> Archive -> Trash flow)."""
    try:
        row = _get_scan(log_id)
    except Exception as error:
        return jsonify({"success": False, "message": f"Database error: {error}"}), 502
    if row is None:
        return jsonify({"success": False, "message": "Log not found"}), 404
    if row.get("deleted_at"):
        return jsonify({"success": False, "message": "This detection is already in trash."}), 400

    now_iso = datetime.now(timezone.utc).isoformat()
    try:
        # Preserve is_archived = true so restoring returns it back to Archive
        _update_scan(log_id, {"deleted_at": now_iso, "is_archived": True})
    except Exception as error:
        return jsonify({"success": False, "message": f"Database error: {error}"}), 502

    return jsonify(
        {
            "success": True,
            "message": "Detection log moved to trash successfully.",
            "log_id": log_id,
        }
    )


@app.post("/api/logs/<int:log_id>/restore-trash")
@auth_required
def restore_trash_log(log_id: int):
    """Restore scan from trash back to Archive."""
    try:
        row = _get_scan(log_id)
    except Exception as error:
        return jsonify({"success": False, "message": f"Database error: {error}"}), 502
    if row is None:
        return jsonify({"success": False, "message": "Log not found"}), 404
    if not row.get("deleted_at"):
        return jsonify({"success": False, "message": "This detection is not in trash."}), 400

    try:
        _update_scan(log_id, {"deleted_at": None, "is_archived": True})
    except Exception as error:
        return jsonify({"success": False, "message": f"Database error: {error}"}), 502

    return jsonify(
        {
            "success": True,
            "message": "Detection log restored from trash successfully.",
            "log_id": log_id,
        }
    )


@app.delete("/api/logs/<int:log_id>")
@auth_required
def delete_log_permanent(log_id: int):
    """Permanently delete scan row and remove image from Supabase Storage."""
    try:
        row = _get_scan(log_id)
    except Exception as error:
        return jsonify({"success": False, "message": f"Database error: {error}"}), 502
    if row is None:
        return jsonify({"success": False, "message": "Log not found"}), 404

    image_url = row.get("image_url")
    if image_url:
        delete_from_storage(image_url)

    try:
        _delete_scan(log_id)
    except Exception as error:
        return jsonify({"success": False, "message": f"Database delete failed: {error}"}), 502

    return jsonify(
        {
            "success": True,
            "message": "Detection log permanently deleted.",
            "log_id": log_id,
        }
    )


# ------------------------------------------------------------------
# Startup
# ------------------------------------------------------------------
if __name__ == "__main__":
    _validate_startup()
    print("======================================")
    print(" CHICKEN EGG CANDLING API (Supabase)")
    print("======================================")
    print(f"Model         : {MODEL_PATH} ({'ready' if model_is_ready() else 'MISSING'})")
    print(f"Supabase URL  : {SUPABASE_URL or '(not set)'}")
    print(f"Service key   : {'set' if SUPABASE_SERVICE_KEY else '(not set)'}")
    print(f"JWT secret    : {'set' if SUPABASE_JWT_SECRET else '(not set)'}")
    print(f"CORS origins  : {', '.join(ALLOWED_ORIGINS)}")
    print("======================================")
    app.run(host="127.0.0.1", port=5000, debug=FLASK_DEBUG)

