# CANDOLER Annotation & Retraining Workflow

This guide documents how to export real candling scans from Supabase, annotate internal egg structures outside the web app, and retrain the YOLO model in Google Colab.

---

## 1. Export Stored Candling Scans

The backend always uploads the **original** validated JPEG (never CLAHE-enhanced) to the Supabase `egg-images` bucket so annotators work from unaltered images.

Run the export script locally (requires `SUPABASE_URL` and `SUPABASE_SERVICE_KEY` in `.env` or environment):

```bash
python scripts/export_dataset.py --output training/exported_dataset
```

Optional filters:

- `--user-id <uuid>` — export scans for a single operator
- `--since 2026-10-01` — export scans from a date onward
- `--min-confidence 70` — only export scans at or above 70% confidence
- `--include-low-confidence` — include uncertain/low-confidence scans (saved under `unlabeled/` when `predicted_day` is empty)

Output structure:

```text
training/exported_dataset/
  Day_1/
  ...
  Day_21/
  unlabeled/
  metadata.csv   # filename, predicted_day, confidence, [shell_color, shell_thickness, light_condition,] created_at
```

Trashed rows (`deleted_at IS NOT NULL`) are skipped automatically. If migration `003_candling_factors.sql` has not been applied yet, factor columns are automatically omitted from `metadata.csv`.

---

## 2. Annotate Key Candling Regions

Import the exported folder (`Day_X/` + `unlabeled/`) into **Roboflow**, **CVAT**, or **Ultralytics HUB / YOLO** annotation tooling.

Recommended region classes (per panel feedback):

| Label | What to Annotate | Why It Matters |
|---|---|---|
| `egg_outline` | Outer boundary of the candled egg | Enables accurate egg localization and background removal |
| `air_cell` | Translucent air sac at the blunt end | Size and tilt correlate strongly with incubation day |
| `blood_vessels` | Vascular network radiating across the membrane | Key viability and Days 4–10 indicator |
| `embryo` | Darkening embryonic eye/body mass | Distinguishes early, mid, and late development |

Also use `metadata.csv` (`shell_color`, `shell_thickness`, `light_condition`) to balance your dataset across white, brown, and dark-brown shells and varying lighting conditions.

---

## 3. Retrain in Google Colab

### Option A: Improved YOLO11 Classification (`yolo11n-cls.pt`)

If you are keeping the existing day-by-day classifier (`Day_1` .. `Day_21`):

1. Clean mislabeled `Day_X/` folders using your manual review.
2. Optionally apply matching preprocessing (`ROI crop -> bilateral denoise -> LAB CLAHE -> normalization`) when building the split:
   ```bash
   python training/prepare_dataset.py --preprocess
   ```
3. Train in Google Colab (or locally via `python training/train_model.py` using `yolo11n-cls.pt`, `imgsz=224`).
4. Replace `models/egg_candling_best.pt` with the newly trained `best.pt`.
5. **Important**: Only set `ENABLE_IMAGE_ENHANCEMENT=true` on the Flask API if the new model was trained on `--preprocess` images. Keep `ENABLE_IMAGE_ENHANCEMENT=false` for models trained on raw images.

### Option B: Switching to YOLO11 Object Detection (`yolo11n.pt`) Later

Currently, [`predict.py`](../predict.py) expects a **classification** model (`result.probs`):

```python
probs = getattr(result, "probs", None)
if probs is None:
    raise RuntimeError("The loaded model did not return classification probabilities...")
```

If you later train a **YOLO11 object-detection** model (`result.boxes`) for `embryo`, `air_cell`, `blood_vessels`, and `egg_outline`:

1. Keep or run a **two-stage** or **multi-head** pipeline in `predict.py`:
   - Stage 1 (Detection): detect `egg_outline`, `embryo`, `air_cell`, `blood_vessels` (`result.boxes`), crop `egg_outline`, and return detected regions + bounding boxes.
   - Stage 2 (Classification) or Day-labeled Detection: predict `Day_1`..`Day_21` probabilities (`top_predictions`, `confidence`, `low_confidence`) so existing `/api/analyze` response fields remain intact.
2. Update `predict.py` to handle `result.boxes` alongside (or instead of) `result.probs` before deploying detection weights to `models/egg_candling_best.pt`.
