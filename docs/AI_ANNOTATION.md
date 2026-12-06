# AI-Assisted Annotation Overlay (`GEMINI_API_KEY`)

CANDOLER includes an optional **AI-assisted visual annotation overlay** that asks the Google Gemini API to locate visible structures inside a candled egg photograph (`embryo`, `air_cell`, `blood_vessels`, `egg_outline`) and renders labeled bounding boxes in the UI.

---

## What It Does

1. After `POST /api/analyze` completes and displays the YOLO Day 1–21 classification, the dashboard optionally calls `POST /api/annotate` in the background (only when `ENABLE_AI_ANNOTATION=true` and `GEMINI_API_KEY` is configured).
2. The Flask backend fetches the **original** stored JPEG from Supabase Storage (never a CLAHE-enhanced image), downscales a copy to at most `1024px` to stay within Render's 512 MB free-tier memory budget, and sends it to Gemini's `generateContent` REST endpoint (`gemini-3.5-flash-lite` by default) using structured JSON output.
3. Gemini returns `[ymin, xmin, ymax, xmax]` coordinates on a `0–1000` scale, which `annotation_service.py` validates, clamps, and normalizes to `0–1` `{ x, y, w, h }` boxes.
4. No annotated image file is ever generated or stored — boxes are drawn client-side as an SVG overlay in `AnnotatedImage.jsx`, and the normalized JSON boxes are optionally cached in `egg_scans.detections`.
5. If Gemini is unavailable, times out, rate-limits, or returns invalid output, the app degrades gracefully: YOLO predictions remain unaffected and the UI displays a quiet `Annotation unavailable` note.

---

## What It Is NOT

- **Not a trained candling object detector:** Gemini is a general-purpose vision-language model, not a custom-trained poultry candling detector. Bounding boxes may be rough, miss faint vessels or early embryos, or vary between runs.
- **Not used for Day 1–21 prediction:** The local YOLO classifier (`predict.py` + `models/egg_candling_best.pt`) remains the sole source of `predicted_day`, `stage`, `confidence`, and `low_confidence`.

---

## Environment Variables

| Variable | Default | Description |
|---|---|---|
| `ENABLE_AI_ANNOTATION` | `false` | Master feature flag (`true`/`false`). Must be `true` to enable `/api/annotate` and UI controls. |
| `GEMINI_API_KEY` | `""` (empty) | Server-side Google Gemini API key. **Never** set this in frontend `VITE_*` variables. |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Gemini model ID used with `v1beta/models/<model>:generateContent`. |
| `ANNOTATE_RATE_LIMIT` | `10/minute` | Per-user rate limit on `POST /api/annotate` via Flask-Limiter (`memory://`). |

### How to Enable / Disable

- **Enable:** Set `ENABLE_AI_ANNOTATION=true` and `GEMINI_API_KEY=<your-key>` on the Flask backend (Render environment variables or `.env`), then restart the service.
- **Disable:** Set `ENABLE_AI_ANNOTATION=false` (or unset `GEMINI_API_KEY`). `GET /api/status` reports `"annotation_enabled": false`, `POST /api/annotate` returns `503`, and the frontend renders identically to pre-feature behavior with no overlay controls.

---

## Free-Tier & Privacy Notes

- **External API transmission:** Enabling this feature sends stored candled egg photos (downscaled to ≤ 1024px) to Google's Gemini API (`generativelanguage.googleapis.com`).
- **API terms & data usage:** Review Google's current Gemini API Terms of Service before enabling on proprietary farm datasets. Under Google AI Studio free-tier terms, submitted prompts and images may be logged or used by Google to improve products, whereas paid/billed API tiers typically offer different data-retention guarantees.
- **Rate limits & cost:** `ANNOTATE_RATE_LIMIT` (default `10/minute` per user) and DB caching in `egg_scans.detections` help avoid repeated calls for the same scan.

---

## Relationship to Training a Real YOLO Detector

This overlay is an interim visual aid and a stepping stone toward a dedicated detection model (see [ANNOTATION_WORKFLOW.md](./ANNOTATION_WORKFLOW.md)):

- It uses the exact same four target classes (`embryo`, `air_cell`, `blood_vessels`, `egg_outline`).
- Saved normalized boxes in `egg_scans.detections` (or exported images via `scripts/export_dataset.py`) can serve as **pre-labels** for human review and correction in **Roboflow** or **CVAT**.
- Once enough human-verified boxes are collected, you can train a real `YOLO11` object-detection model (`yolo11n.pt`) and replace Gemini pre-labeling with fast local inference.
