"""Tests for scripts/export_dataset.py (pre- and post-migration export)."""

from __future__ import annotations

import csv
from pathlib import Path

from scripts import export_dataset as exporter


class _Resp:
    def __init__(self, payload=None, *, status_code: int = 200, text: str = "", content: bytes = b""):
        self._payload = payload
        self.status_code = status_code
        self.text = text
        self.content = content

    def json(self):
        return self._payload

    def raise_for_status(self):
        if self.status_code >= 400:
            raise RuntimeError(f"HTTP {self.status_code}: {self.text}")


def test_export_dataset_pre_migration_omits_factor_columns(tmp_path: Path, monkeypatch):
    legacy_rows = [
        {
            "id": 1,
            "image_url": "https://test.supabase.co/storage/v1/object/public/egg-images/Day_7/a.jpg",
            "predicted_day": "Day 7",
            "confidence": 88.5,
            "low_confidence": False,
            "deleted_at": None,
            "created_at": "2026-10-01T10:00:00+00:00",
        },
        {
            "id": 2,
            "image_url": "https://test.supabase.co/storage/v1/object/public/egg-images/unassigned/b.jpg",
            "predicted_day": None,
            "confidence": 35.0,
            "low_confidence": True,
            "deleted_at": None,
            "created_at": "2026-10-02T10:00:00+00:00",
        },
    ]

    def fake_get(url, **kwargs):
        if "/rest/v1/egg_scans" in url:
            params = dict(kwargs.get("params") or [])
            if params.get("select") == "shell_color,shell_thickness,light_condition":
                return _Resp(status_code=400, text='{"code":"PGRST204","message":"column not found"}')
            return _Resp(legacy_rows)
        if "/storage/v1/object/egg-images/" in url:
            return _Resp(content=b"fake-jpeg-bytes")
        raise AssertionError(f"unexpected GET {url}")

    monkeypatch.setattr(exporter.requests, "get", fake_get)

    summary = exporter.export_dataset(
        supabase_url="https://test.supabase.co",
        service_key="service-key",
        output_dir=tmp_path,
        include_low_confidence=True,
    )

    assert summary == {"total_rows": 2, "downloaded": 2, "skipped": 0}
    assert (tmp_path / "Day_7" / "scan_1.jpg").is_file()
    assert (tmp_path / "unlabeled" / "scan_2.jpg").is_file()

    with (tmp_path / "metadata.csv").open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames == ["filename", "predicted_day", "confidence", "created_at"]
        csv_rows = list(reader)
        assert csv_rows[0]["filename"] == "Day_7/scan_1.jpg"
        assert csv_rows[1]["filename"] == "unlabeled/scan_2.jpg"


def test_export_dataset_post_migration_includes_factors(tmp_path: Path, monkeypatch):
    rows = [
        {
            "id": 5,
            "image_url": "https://test.supabase.co/storage/v1/object/public/egg-images/Day_12/c.jpg",
            "predicted_day": "Day 12",
            "confidence": 92.1,
            "low_confidence": False,
            "deleted_at": None,
            "shell_color": "brown",
            "shell_thickness": "thick",
            "light_condition": "optimal",
            "created_at": "2026-10-03T10:00:00+00:00",
        }
    ]

    def fake_get(url, **kwargs):
        if "/rest/v1/egg_scans" in url:
            params = dict(kwargs.get("params") or [])
            if params.get("select") == "shell_color,shell_thickness,light_condition":
                return _Resp([{"shell_color": "brown"}])
            return _Resp(rows)
        if "/storage/v1/object/egg-images/" in url:
            return _Resp(content=b"fake-jpeg-bytes")
        raise AssertionError(f"unexpected GET {url}")

    monkeypatch.setattr(exporter.requests, "get", fake_get)

    summary = exporter.export_dataset(
        supabase_url="https://test.supabase.co",
        service_key="service-key",
        output_dir=tmp_path,
    )

    assert summary == {"total_rows": 1, "downloaded": 1, "skipped": 0}
    with (tmp_path / "metadata.csv").open(newline="", encoding="utf-8") as fh:
        reader = csv.DictReader(fh)
        assert reader.fieldnames == [
            "filename",
            "predicted_day",
            "confidence",
            "shell_color",
            "shell_thickness",
            "light_condition",
            "created_at",
        ]
        csv_rows = list(reader)
        assert csv_rows[0]["shell_color"] == "brown"
        assert csv_rows[0]["shell_thickness"] == "thick"
        assert csv_rows[0]["light_condition"] == "optimal"
