from __future__ import annotations

import json
import uuid
import io
from pathlib import Path
from typing import Any

import pandas as pd
from fastapi import FastAPI, File, HTTPException, UploadFile
from fastapi.responses import FileResponse
from fastapi.staticfiles import StaticFiles

from app import storage
from app.connectors import MARKETS, fetch_fred
from app.engine import analyze, run_backtest

app = FastAPI(title="Local Quant Workbench", version="0.1.0")
STATIC = Path(__file__).parent / "static"
storage.initialize()
app.mount("/static", StaticFiles(directory=STATIC), name="static")


@app.get("/")
def home() -> FileResponse:
    return FileResponse(STATIC / "index.html")


@app.get("/api/health")
def health() -> dict[str, str]:
    return {"status": "ok", "app": "Local Quant Workbench"}


@app.get("/api/markets")
def markets() -> dict[str, Any]:
    return MARKETS


@app.get("/api/datasets")
def datasets() -> list[dict[str, Any]]:
    return storage.list_datasets()


@app.post("/api/import/preview")
async def import_preview(file: UploadFile = File(...)) -> dict[str, Any]:
    filename = Path(file.filename or "upload.csv").name
    suffix = Path(filename).suffix.lower()
    if suffix not in (".csv", ".parquet", ".pq"):
        raise HTTPException(400, "Upload a CSV or Parquet file.")
    content = await file.read()
    if not content:
        raise HTTPException(400, "The uploaded file is empty.")
    if len(content) > 25 * 1024 * 1024:
        raise HTTPException(413, "Uploads are limited to 25 MB in this first version.")
    try:
        frame = pd.read_parquet(io.BytesIO(content)) if suffix in (".parquet", ".pq") else pd.read_csv(io.BytesIO(content))
    except Exception as exc:
        raise HTTPException(400, f"Could not read the uploaded file: {exc}") from exc
    if frame.empty:
        raise HTTPException(400, "The uploaded file has no rows.")
    staging_id = storage.save_staging(frame, filename)
    sample = json.loads(frame.head(8).to_json(orient="records", date_format="iso"))
    distinct_values = {
        str(column): frame[column].dropna().astype(str).drop_duplicates().head(100).tolist()
        for column in frame.columns
    }
    return {
        "staging_id": staging_id,
        "filename": filename,
        "columns": list(frame.columns),
        "rows": len(frame),
        "sample": sample,
        "distinct_values": distinct_values,
    }


@app.post("/api/import/commit")
def import_commit(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        return storage.commit_staging(str(payload.get("staging_id", "")), payload.get("mapping", {}))
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.post("/api/fetch/fred")
def fetch_market(payload: dict[str, Any]) -> dict[str, Any]:
    try:
        frame, metadata = fetch_fred(str(payload.get("series_id", "SP500")), str(payload.get("market", "US")))
        dataset_id = f"fred-{payload.get('market', 'US')}-{payload.get('series_id', 'SP500')}"
        return storage.save_dataset(frame, metadata, dataset_id)
    except (ValueError, RuntimeError) as exc:
        raise HTTPException(502 if isinstance(exc, RuntimeError) else 400, str(exc)) from exc


@app.post("/api/experiments/run")
def run_experiment(payload: dict[str, Any]) -> dict[str, Any]:
    settings = payload.get("settings", {})
    signal_id, target_id = settings.get("signal_id"), settings.get("target_id")
    if not signal_id or not target_id:
        raise HTTPException(400, "Select both a signal and a target series.")
    try:
        signal, signal_meta = storage.read_dataset(str(signal_id))
        target, target_meta = storage.read_dataset(str(target_id))
        settings = dict(settings)
        settings.setdefault("symbol", target_meta.get("instrument_label") or target_meta.get("name") or str(target_id))
        timezone = target_meta.get("market_timezone", "America/New_York")
        signal_timezone = signal_meta.get("market_timezone", timezone)
        research_settings = {
            "signal_transform": settings.get("signal_transform", "level"),
            "target_transform": settings.get("target_transform", "returns"),
            "lag": int(settings.get("lag", 0)),
            "horizon": int(settings.get("horizon", 1)),
            "rolling_window": int(settings.get("rolling_window", 6)),
            "start_date": settings.get("start_date"),
            "end_date": settings.get("end_date"),
        }
        relationship = analyze(signal, target, research_settings, timezone, signal_timezone)
        backtest = run_backtest(signal, target, settings, timezone, signal_timezone=signal_timezone)
        record = storage.save_experiment(
            str(payload.get("experiment_id") or uuid.uuid4().hex[:12]),
            settings,
            {
                "relationship": relationship,
                "backtest": backtest,
                "signal": signal_meta,
                "target": target_meta,
                "series": {
                    "signal": json.loads(signal.head(5000).to_json(orient="records", date_format="iso")),
                    "target": json.loads(target.head(5000).to_json(orient="records", date_format="iso")),
                },
            },
            [signal_meta, target_meta],
        )
        return record
    except FileNotFoundError as exc:
        raise HTTPException(404, str(exc)) from exc
    except (ValueError, KeyError) as exc:
        raise HTTPException(400, str(exc)) from exc


@app.get("/api/experiments")
def experiments() -> list[dict[str, Any]]:
    storage.initialize()
    result = []
    for path in sorted(storage.EXPERIMENT_ROOT.glob("*/experiment.json")):
        try:
            record = json.loads(path.read_text(encoding="utf-8"))
            result.append(
                {
                    "experiment_id": record["experiment_id"],
                    "created_at": record["manifest"]["created_at"],
                    "strategy": record["settings"].get("strategy"),
                }
            )
        except (OSError, KeyError, json.JSONDecodeError):
            continue
    return result


@app.get("/api/experiments/{experiment_id}")
def get_experiment(experiment_id: str) -> dict[str, Any]:
    try:
        return storage.load_experiment(experiment_id)
    except (ValueError, FileNotFoundError) as exc:
        raise HTTPException(404, str(exc)) from exc
