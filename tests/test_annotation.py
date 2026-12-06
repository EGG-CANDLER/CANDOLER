"""Tests for AI-assisted annotation service and /api/annotate endpoints."""

from __future__ import annotations

import base64
import io
import json

import jwt as pyjwt
import pytest
import requests as req_lib
from PIL import Image

import annotation_service
import app as app_module

TEST_SECRET = "unit-test-secret-at-least-32-chars-long-1234"


class _Resp:
    def __init__(self, payload=None, *, text: str = "", content: bytes = b"", headers=None, status: int = 200):
        self._payload = payload
        self.text = text
        self.content = content
        self.headers = headers or {}
        self.status_code = status

    def json(self):
        if isinstance(self._payload, Exception):
            raise self._payload
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            err = req_lib.HTTPError(f"HTTP {self.status_code}", response=self)
            raise err


def _jpeg_bytes(width: int = 128, height: int = 128) -> bytes:
    img = Image.new("RGB", (width, height), (180, 90, 40))
    buf = io.BytesIO()
    img.save(buf, format="JPEG")
    return buf.getvalue()


def _gemini_ok_body(text_payload: str) -> dict:
    return {
        "candidates": [
            {
                "content": {
                    "parts": [{"text": text_payload}],
                }
            }
        ]
    }


def _auth(user_id: str = "user-1") -> dict:
    token = pyjwt.encode(
        {
            "sub": user_id,
            "email": "u@example.com",
            "aud": "authenticated",
            "iss": "https://test.supabase.co",
        },
        TEST_SECRET,
        algorithm="HS256",
    )
    return {"Authorization": f"Bearer {token}"}


@pytest.fixture()
def client(monkeypatch):
    monkeypatch.setattr(app_module, "SUPABASE_JWT_SECRET", TEST_SECRET)
    monkeypatch.setattr(app_module, "SUPABASE_URL", "https://test.supabase.co")
    monkeypatch.setattr(app_module, "SUPABASE_SERVICE_KEY", "service-key")
    monkeypatch.setattr(app_module, "_FACTOR_COLUMNS_AVAILABLE", None)
    monkeypatch.setattr(app_module, "_DETECTIONS_COLUMN_AVAILABLE", None)
    app_module.app.config["TESTING"] = True
    return app_module.app.test_client()


# ------------------------------------------------------------------
# Section 1: annotation_service unit tests
# ------------------------------------------------------------------
class TestAnnotationService:
    def test_missing_api_key_returns_empty_without_calling_http(self, monkeypatch):
        monkeypatch.delenv("GEMINI_API_KEY", raising=False)
        monkeypatch.setattr(annotation_service.config, "GEMINI_API_KEY", "")

        def fail_post(*args, **kwargs):
            raise AssertionError("HTTP call should not occur without API key")

        monkeypatch.setattr(annotation_service.requests, "post", fail_post)
        result = annotation_service.annotate_egg_image(_jpeg_bytes())
        assert result == []

    def test_valid_gemini_output_normalizes_coordinates(self, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        payload = json.dumps(
            [
                {"label": "egg_outline", "box_2d": [100, 200, 900, 800], "confidence": 0.92},
                {"label": "embryo", "box_2d": [350, 400, 550, 600], "confidence": 0.81},
            ]
        )

        captured = {}

        def fake_post(url, headers=None, json=None, timeout=None):
            captured["url"] = url
            captured["headers"] = headers
            captured["payload"] = json
            captured["timeout"] = timeout
            return _Resp(_gemini_ok_body(payload), status=200)

        monkeypatch.setattr(annotation_service.requests, "post", fake_post)
        result = annotation_service.annotate_egg_image(_jpeg_bytes())

        assert len(result) == 2
        assert result[0] == {
            "label": "egg_outline",
            "confidence": 0.92,
            "box": {"x": 0.2, "y": 0.1, "w": 0.6, "h": 0.8},
        }
        assert result[1] == {
            "label": "embryo",
            "confidence": 0.81,
            "box": {"x": 0.4, "y": 0.35, "w": 0.2, "h": 0.2},
        }
        assert captured["headers"]["x-goog-api-key"] == "test-key"
        assert "responseSchema" in captured["payload"]["generationConfig"]

    def test_handles_markdown_fences_and_downscales_large_image(self, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        fenced = "```json\n[{\"label\": \"air_cell\", \"box_2d\": [50, 300, 250, 700]}]\n```"
        sent_dims = []

        def fake_post(url, headers=None, json=None, timeout=None):
            b64 = json["contents"][0]["parts"][0]["inline_data"]["data"]
            sent_img = Image.open(io.BytesIO(base64.b64decode(b64)))
            sent_dims.append(sent_img.size)
            return _Resp(_gemini_ok_body(fenced), status=200)

        monkeypatch.setattr(annotation_service.requests, "post", fake_post)
        result = annotation_service.annotate_egg_image(_jpeg_bytes(2400, 1600))

        assert sent_dims == [(1024, 683)]
        assert len(result) == 1
        assert result[0]["label"] == "air_cell"
        assert result[0]["confidence"] is None
        assert result[0]["box"] == {"x": 0.3, "y": 0.05, "w": 0.4, "h": 0.2}

    def test_sanitizes_out_of_range_unknown_labels_and_caps_at_12(self, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        items = [
            # Clamped into [0, 1]
            {"label": "egg_outline", "box_2d": [-50, -20, 1100, 1050], "confidence": 1.5},
            # Unknown label -> dropped
            {"label": "chicken_hand", "box_2d": [100, 100, 300, 300], "confidence": 0.9},
            # Zero / inverted box -> dropped
            {"label": "embryo", "box_2d": [500, 500, 500, 600], "confidence": 0.7},
            {"label": "air_cell", "box_2d": [400, 600, 300, 500], "confidence": 0.7},
            # Completely outside 0-1000 -> collapses to zero size after clamp -> dropped
            {"label": "blood_vessels", "box_2d": [1200, 1200, 1400, 1400], "confidence": 0.7},
        ]
        # Add 15 more valid boxes -> total valid would be 16, must cap at 12
        for i in range(15):
            items.append({"label": "blood_vessels", "box_2d": [100 + i, 100, 200 + i, 200]})

        monkeypatch.setattr(
            annotation_service.requests,
            "post",
            lambda *a, **kw: _Resp(_gemini_ok_body(json.dumps(items)), status=200),
        )
        result = annotation_service.annotate_egg_image(_jpeg_bytes())

        assert len(result) == 12
        assert result[0]["label"] == "egg_outline"
        assert result[0]["confidence"] == 1.0
        assert result[0]["box"] == {"x": 0.0, "y": 0.0, "w": 1.0, "h": 1.0}
        assert all(item["label"] in annotation_service.ALLOWED_LABELS for item in result)

    def test_malformed_json_and_empty_result_never_raise(self, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        monkeypatch.setattr(
            annotation_service.requests,
            "post",
            lambda *a, **kw: _Resp(_gemini_ok_body("{not valid json"), status=200),
        )
        detections, warning = annotation_service.annotate_egg_image_with_status(_jpeg_bytes())
        assert detections == []
        assert warning is not None

        monkeypatch.setattr(
            annotation_service.requests,
            "post",
            lambda *a, **kw: _Resp(_gemini_ok_body("[]"), status=200),
        )
        detections_empty, warning_empty = annotation_service.annotate_egg_image_with_status(_jpeg_bytes())
        assert detections_empty == []
        assert warning_empty is None

    def test_retries_once_on_transient_error(self, monkeypatch):
        monkeypatch.setenv("GEMINI_API_KEY", "test-key")
        monkeypatch.setattr(annotation_service.time, "sleep", lambda _: None)
        calls = {"n": 0}

        def flaky_post(*args, **kwargs):
            calls["n"] += 1
            if calls["n"] == 1:
                return _Resp({}, status=503)
            return _Resp(
                _gemini_ok_body(json.dumps([{"label": "embryo", "box_2d": [200, 200, 400, 400]}])),
                status=200,
            )

        monkeypatch.setattr(annotation_service.requests, "post", flaky_post)
        result = annotation_service.annotate_egg_image(_jpeg_bytes())
        assert calls["n"] == 2
        assert len(result) == 1


# ------------------------------------------------------------------
# Section 2: /api/status, /api/annotate, /api/logs/<id> tests
# ------------------------------------------------------------------
class TestAnnotationEndpoints:
    def test_status_annotation_enabled_flag(self, client, monkeypatch):
        monkeypatch.setattr(app_module, "ENABLE_AI_ANNOTATION", False)
        monkeypatch.setattr(app_module, "GEMINI_API_KEY", "")
        resp = client.get("/api/status")
        assert resp.status_code == 200
        assert resp.get_json()["annotation_enabled"] is False

        monkeypatch.setattr(app_module, "ENABLE_AI_ANNOTATION", True)
        monkeypatch.setattr(app_module, "GEMINI_API_KEY", "")
        assert client.get("/api/status").get_json()["annotation_enabled"] is False

        monkeypatch.setattr(app_module, "ENABLE_AI_ANNOTATION", True)
        monkeypatch.setattr(app_module, "GEMINI_API_KEY", "secret-gemini-key")
        assert client.get("/api/status").get_json()["annotation_enabled"] is True

    def test_annotate_requires_auth_and_enabled_flag(self, client, monkeypatch):
        assert client.post("/api/annotate", json={"scan_id": 1}).status_code == 401

        monkeypatch.setattr(app_module, "ENABLE_AI_ANNOTATION", False)
        monkeypatch.setattr(app_module, "GEMINI_API_KEY", "key")
        resp = client.post("/api/annotate", json={"scan_id": 1}, headers=_auth())
        assert resp.status_code == 503
        assert resp.get_json()["code"] == "ANNOTATION_DISABLED"

        monkeypatch.setattr(app_module, "ENABLE_AI_ANNOTATION", True)
        monkeypatch.setattr(app_module, "GEMINI_API_KEY", "")
        resp2 = client.post("/api/annotate", json={"scan_id": 1}, headers=_auth())
        assert resp2.status_code == 503

    def test_annotate_ownership_check_returns_404(self, client, monkeypatch):
        monkeypatch.setattr(app_module, "ENABLE_AI_ANNOTATION", True)
        monkeypatch.setattr(app_module, "GEMINI_API_KEY", "test-key")

        seen_params = {}

        def fake_get(url, **kwargs):
            seen_params.update(dict(kwargs.get("params") or []))
            # Supabase returns empty list because user_id doesn't match
            return _Resp([])

        monkeypatch.setattr(app_module.requests, "get", fake_get)
        resp = client.post("/api/annotate", json={"scan_id": 42}, headers=_auth("user-99"))
        assert resp.status_code == 404
        assert seen_params["id"] == "eq.42"
        assert seen_params["user_id"] == "eq.user-99"

    def test_annotate_valid_flow_persists_and_uses_cache(self, client, monkeypatch):
        monkeypatch.setattr(app_module, "ENABLE_AI_ANNOTATION", True)
        monkeypatch.setattr(app_module, "GEMINI_API_KEY", "test-key")

        scan_row = {
            "id": 7,
            "user_id": "user-1",
            "image_url": "https://test.supabase.co/storage/v1/object/public/egg-images/Day_14/egg.jpg",
            "detections": None,
        }
        gemini_calls = {"n": 0}
        patch_calls = []

        def fake_get(url, **kwargs):
            if "/rest/v1/egg_scans" in url:
                return _Resp([dict(scan_row)])
            if "egg.jpg" in url:
                return _Resp(content=_jpeg_bytes())
            raise AssertionError(f"Unexpected GET {url}")

        def fake_post(url, **kwargs):
            gemini_calls["n"] += 1
            return _Resp(
                _gemini_ok_body(
                    json.dumps([{"label": "embryo", "box_2d": [250, 300, 650, 700], "confidence": 0.88}])
                )
            )

        def fake_patch(url, **kwargs):
            patch_calls.append(kwargs["json"])
            scan_row["detections"] = kwargs["json"]["detections"]
            return _Resp([dict(scan_row)])

        monkeypatch.setattr(app_module.requests, "get", fake_get)
        monkeypatch.setattr(annotation_service.requests, "post", fake_post)
        monkeypatch.setattr(app_module.requests, "patch", fake_patch)

        # First call -> runs Gemini & persists
        resp1 = client.post("/api/annotate", json={"scan_id": 7}, headers=_auth())
        assert resp1.status_code == 200
        data1 = resp1.get_json()
        assert data1["success"] is True
        assert data1["scan_id"] == 7
        assert data1["source"] == "gemini"
        assert "not a trained detection model" in data1["disclaimer"]
        assert data1["persisted"] is True
        assert len(data1["detections"]) == 1
        assert gemini_calls["n"] == 1
        assert len(patch_calls) == 1

        # Second call -> returns saved detections without calling Gemini
        resp2 = client.post("/api/annotate", json={"scan_id": 7}, headers=_auth())
        assert resp2.status_code == 200
        data2 = resp2.get_json()
        assert data2["cached"] is True
        assert len(data2["detections"]) == 1
        assert gemini_calls["n"] == 1

        # Third call with force=true -> re-runs Gemini
        resp3 = client.post("/api/annotate", json={"scan_id": 7, "force": True}, headers=_auth())
        assert resp3.status_code == 200
        assert gemini_calls["n"] == 2

    def test_annotate_missing_column_fallback_returns_detections(self, client, monkeypatch):
        monkeypatch.setattr(app_module, "ENABLE_AI_ANNOTATION", True)
        monkeypatch.setattr(app_module, "GEMINI_API_KEY", "test-key")

        scan_row = {
            "id": 15,
            "user_id": "user-1",
            "image_url": "https://test.supabase.co/storage/v1/object/public/egg-images/Day_7/egg.jpg",
        }
        patch_calls = {"n": 0}

        def fake_get(url, **kwargs):
            if "/rest/v1/egg_scans" in url:
                return _Resp([scan_row])
            return _Resp(content=_jpeg_bytes())

        def fake_post(url, **kwargs):
            return _Resp(
                _gemini_ok_body(
                    json.dumps([{"label": "air_cell", "box_2d": [50, 200, 200, 700]}])
                )
            )

        def fake_patch(url, **kwargs):
            patch_calls["n"] += 1
            err_resp = _Resp(
                {"code": "PGRST204", "message": "Could not find the 'detections' column"},
                text='{"code":"PGRST204","message":"Could not find the \'detections\' column"}',
                status=400,
            )
            raise req_lib.HTTPError("400 Client Error", response=err_resp)

        monkeypatch.setattr(app_module.requests, "get", fake_get)
        monkeypatch.setattr(annotation_service.requests, "post", fake_post)
        monkeypatch.setattr(app_module.requests, "patch", fake_patch)

        resp1 = client.post("/api/annotate", json={"scan_id": 15}, headers=_auth())
        assert resp1.status_code == 200
        data1 = resp1.get_json()
        assert data1["persisted"] is False
        assert len(data1["detections"]) == 1
        assert app_module._DETECTIONS_COLUMN_AVAILABLE is False
        assert patch_calls["n"] == 1

        # Second call skips PATCH completely because flag is cached False
        resp2 = client.post("/api/annotate", json={"scan_id": 15}, headers=_auth())
        assert resp2.status_code == 200
        assert patch_calls["n"] == 1

    def test_annotate_gemini_failure_returns_200_with_warning_and_skips_persist(self, client, monkeypatch):
        monkeypatch.setattr(app_module, "ENABLE_AI_ANNOTATION", True)
        monkeypatch.setattr(app_module, "GEMINI_API_KEY", "test-key")
        monkeypatch.setattr(annotation_service.time, "sleep", lambda _: None)

        scan_row = {
            "id": 21,
            "user_id": "user-1",
            "image_url": "https://test.supabase.co/storage/v1/object/public/egg-images/Day_9/egg.jpg",
        }

        monkeypatch.setattr(
            app_module.requests,
            "get",
            lambda url, **kw: _Resp([scan_row]) if "/rest/v1/" in url else _Resp(content=_jpeg_bytes()),
        )
        monkeypatch.setattr(
            annotation_service.requests,
            "post",
            lambda *a, **kw: (_ for _ in ()).throw(req_lib.Timeout("timed out")),
        )
        monkeypatch.setattr(
            app_module.requests,
            "patch",
            lambda *a, **kw: (_ for _ in ()).throw(AssertionError("Should not persist on failure")),
        )

        resp = client.post("/api/annotate", json={"scan_id": 21}, headers=_auth())
        assert resp.status_code == 200
        data = resp.get_json()
        assert data["detections"] == []
        assert data["persisted"] is False
        assert "warning" in data

    def test_log_detail_includes_detections_with_safe_default(self, client, monkeypatch):
        legacy_row = {
            "id": 5,
            "user_id": "user-1",
            "predicted_day": "Day 10",
            "created_at": "2026-10-08T12:00:00+00:00",
        }
        monkeypatch.setattr(app_module.requests, "get", lambda *a, **kw: _Resp([legacy_row]))
        resp = client.get("/api/logs/5", headers=_auth())
        assert resp.status_code == 200
        assert resp.get_json()["log"]["detections"] is None

        with_boxes = {
            **legacy_row,
            "detections": [{"label": "egg_outline", "confidence": 0.9, "box": {"x": 0.1, "y": 0.1, "w": 0.8, "h": 0.8}}],
        }
        monkeypatch.setattr(app_module.requests, "get", lambda *a, **kw: _Resp([with_boxes]))
        resp2 = client.get("/api/logs/5", headers=_auth())
        assert resp2.status_code == 200
        assert len(resp2.get_json()["log"]["detections"]) == 1
