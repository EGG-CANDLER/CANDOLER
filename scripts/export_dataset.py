"""Export egg_scans images and metadata from Supabase for annotation and retraining.

Downloads non-trashed scan images from the `egg-images` bucket into `Day_X/`
and `unlabeled/` folders alongside a `metadata.csv` file ready for Roboflow,
CVAT, or Ultralytics tooling.

Safe to run before or after migration 003: if the new factor columns do not
exist on `public.egg_scans` yet, those columns are omitted from `metadata.csv`.

Usage:
    python scripts/export_dataset.py --output training/exported_dataset
    python scripts/export_dataset.py --min-confidence 70 --since 2026-10-01
"""

from __future__ import annotations

import argparse
import csv
import os
import sys
from pathlib import Path

import requests
from dotenv import load_dotenv

ROOT_DIR = Path(__file__).resolve().parent.parent
if str(ROOT_DIR) not in sys.path:
    sys.path.insert(0, str(ROOT_DIR))

from config import class_folder_from_display  # noqa: E402

IMAGE_BUCKET = "egg-images"
FACTOR_COLUMNS = ("shell_color", "shell_thickness", "light_condition")


def _service_headers(service_key: str) -> dict[str, str]:
    return {
        "apikey": service_key,
        "Authorization": f"Bearer {service_key}",
    }


def _check_factor_columns_exist(supabase_url: str, service_key: str) -> bool:
    """Probe whether migration 003 factor columns exist on public.egg_scans."""
    resp = requests.get(
        f"{supabase_url}/rest/v1/egg_scans",
        headers=_service_headers(service_key),
        params=[("select", ",".join(FACTOR_COLUMNS)), ("limit", "1")],
        timeout=30,
    )
    if resp.status_code == 200:
        return True
    text = (resp.text or "").lower()
    if resp.status_code in (400, 404) and (
        "pgrst204" in text or "42703" in text or "column" in text
    ):
        return False
    resp.raise_for_status()
    return False


def _fetch_scans(
    supabase_url: str,
    service_key: str,
    *,
    user_id: str | None = None,
    since: str | None = None,
    min_confidence: float | None = None,
    include_low_confidence: bool = False,
) -> list[dict]:
    """Paginate all matching non-trashed egg_scans rows from PostgREST."""
    base_params: list[tuple[str, str]] = [
        ("select", "*"),
        ("deleted_at", "is.null"),
        ("order", "created_at.asc"),
    ]
    if user_id:
        base_params.append(("user_id", f"eq.{user_id}"))
    if since:
        base_params.append(("created_at", f"gte.{since}"))
    if min_confidence is not None:
        base_params.append(("confidence", f"gte.{min_confidence}"))
    if not include_low_confidence:
        base_params.append(("low_confidence", "eq.false"))

    rows: list[dict] = []
    page_size = 500
    offset = 0
    while True:
        params = base_params + [("limit", str(page_size)), ("offset", str(offset))]
        resp = requests.get(
            f"{supabase_url}/rest/v1/egg_scans",
            headers=_service_headers(service_key),
            params=params,
            timeout=60,
        )
        resp.raise_for_status()
        batch = resp.json() or []
        rows.extend(batch)
        if len(batch) < page_size:
            break
        offset += page_size
    return rows


def _download_image(
    supabase_url: str,
    service_key: str,
    image_url: str,
    dest_path: Path,
) -> bool:
    """Download an image from Supabase Storage (using service key if private)."""
    if not image_url:
        return False
    if f"/{IMAGE_BUCKET}/" in image_url:
        object_path = image_url.split(f"/{IMAGE_BUCKET}/", 1)[1].split("?")[0]
        download_url = f"{supabase_url}/storage/v1/object/{IMAGE_BUCKET}/{object_path}"
        headers = _service_headers(service_key)
    else:
        download_url = image_url
        headers = {}

    resp = requests.get(download_url, headers=headers, timeout=60)
    if resp.status_code == 404:
        return False
    resp.raise_for_status()
    dest_path.parent.mkdir(parents=True, exist_ok=True)
    dest_path.write_bytes(resp.content)
    return True


def export_dataset(
    *,
    supabase_url: str,
    service_key: str,
    output_dir: Path,
    user_id: str | None = None,
    since: str | None = None,
    min_confidence: float | None = None,
    include_low_confidence: bool = False,
) -> dict[str, int]:
    supabase_url = supabase_url.rstrip("/")
    has_factors = _check_factor_columns_exist(supabase_url, service_key)
    rows = _fetch_scans(
        supabase_url,
        service_key,
        user_id=user_id,
        since=since,
        min_confidence=min_confidence,
        include_low_confidence=include_low_confidence,
    )

    if rows and not has_factors:
        has_factors = any(col in rows[0] for col in FACTOR_COLUMNS)

    output_dir.mkdir(parents=True, exist_ok=True)
    csv_columns = ["filename", "predicted_day", "confidence"]
    if has_factors:
        csv_columns.extend(FACTOR_COLUMNS)
    csv_columns.append("created_at")

    downloaded = 0
    skipped = 0
    metadata_rows: list[dict] = []

    for row in rows:
        if row.get("deleted_at") is not None:
            skipped += 1
            continue

        predicted_day = row.get("predicted_day")
        folder_name = class_folder_from_display(predicted_day) if predicted_day else "unlabeled"
        scan_id = row.get("id", downloaded + 1)
        image_url = row.get("image_url") or ""
        ext = Path(image_url.split("?")[0]).suffix.lower() or ".jpg"
        if ext not in {".jpg", ".jpeg", ".png", ".webp", ".bmp"}:
            ext = ".jpg"

        rel_path = Path(folder_name) / f"scan_{scan_id}{ext}"
        dest_path = output_dir / rel_path
        if not _download_image(supabase_url, service_key, image_url, dest_path):
            skipped += 1
            continue

        downloaded += 1
        record = {
            "filename": rel_path.as_posix(),
            "predicted_day": predicted_day or "",
            "confidence": row.get("confidence") if row.get("confidence") is not None else "",
            "created_at": row.get("created_at") or "",
        }
        if has_factors:
            for col in FACTOR_COLUMNS:
                record[col] = row.get(col) if row.get(col) is not None else ""
        metadata_rows.append(record)

    csv_path = output_dir / "metadata.csv"
    with csv_path.open("w", newline="", encoding="utf-8") as fh:
        writer = csv.DictWriter(fh, fieldnames=csv_columns)
        writer.writeheader()
        writer.writerows(metadata_rows)

    return {"total_rows": len(rows), "downloaded": downloaded, "skipped": skipped}


def main() -> int:
    load_dotenv()

    parser = argparse.ArgumentParser(
        description="Export CANDOLER egg_scans images and metadata for annotation/retraining."
    )
    parser.add_argument(
        "--output",
        default=str(ROOT_DIR / "training" / "exported_dataset"),
        help="Destination folder for Day_X/, unlabeled/, and metadata.csv",
    )
    parser.add_argument("--user-id", default=None, help="Filter scans to a specific user UUID")
    parser.add_argument(
        "--since",
        default=None,
        help="Include scans created on/after this ISO timestamp/date (e.g. 2026-10-01)",
    )
    parser.add_argument(
        "--min-confidence",
        type=float,
        default=None,
        help="Minimum prediction confidence (0-100) to export",
    )
    parser.add_argument(
        "--include-low-confidence",
        action="store_true",
        help="Include low-confidence scans (placed into unlabeled/ when predicted_day is null)",
    )
    args = parser.parse_args()

    supabase_url = os.environ.get("SUPABASE_URL", "").strip()
    service_key = os.environ.get("SUPABASE_SERVICE_KEY", "").strip()
    if not supabase_url or not service_key:
        print(
            "Error: SUPABASE_URL and SUPABASE_SERVICE_KEY must be set in environment or .env.",
            file=sys.stderr,
        )
        return 1

    summary = export_dataset(
        supabase_url=supabase_url,
        service_key=service_key,
        output_dir=Path(args.output),
        user_id=args.user_id,
        since=args.since,
        min_confidence=args.min_confidence,
        include_low_confidence=args.include_low_confidence,
    )
    print(
        f"Export complete -> {args.output}\n"
        f"  Matched rows : {summary['total_rows']}\n"
        f"  Downloaded   : {summary['downloaded']}\n"
        f"  Skipped      : {summary['skipped']}"
    )
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
