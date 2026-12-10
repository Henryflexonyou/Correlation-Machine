"""Local dataset, experiment, and manifest persistence."""

from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from datetime import datetime, timezone
from pathlib import Path
from typing import Any

import pandas as pd

ROOT = Path(__file__).resolve().parents[1]
DATA_ROOT = ROOT / "data"
FIXTURE_ROOT = DATA_ROOT / "fixtures"
LOCAL_ROOT = DATA_ROOT / "local"
DATASET_ROOT = LOCAL_ROOT / "datasets"
STAGING_ROOT = LOCAL_ROOT / "staging"
EXPERIMENT_ROOT = ROOT / "experiments"


def initialize() -> None:
    for path in (DATASET_ROOT, STAGING_ROOT, EXPERIMENT_ROOT):
        path.mkdir(parents=True, exist_ok=True)


def sha256_file(path: Path) -> str:
    digest = hashlib.sha256()
    with path.open("rb") as stream:
        for chunk in iter(lambda: stream.read(1024 * 1024), b""):
            digest.update(chunk)
    return digest.hexdigest()


def safe_id(value: str) -> str:
    cleaned = re.sub(r"[^a-zA-Z0-9_-]+", "-", value).strip("-_").lower()
    if not cleaned:
        raise ValueError("Dataset ID must contain letters or numbers.")
    return cleaned[:60]


def read_frame(path: Path) -> pd.DataFrame:
    if path.suffix.lower() in (".parquet", ".pq"):
        return pd.read_parquet(path)
    return pd.read_csv(path)


def metadata_path(dataset_id: str) -> Path:
    if dataset_id in ("synthetic_audience", "fixture_us_prices"):
        return FIXTURE_ROOT / f"{dataset_id}.json"
    return DATASET_ROOT / f"{safe_id(dataset_id)}.json"


def data_path(dataset_id: str) -> Path:
    if dataset_id in ("synthetic_audience", "fixture_us_prices"):
        return FIXTURE_ROOT / f"{dataset_id}.csv"
    return DATASET_ROOT / f"{safe_id(dataset_id)}.csv"


def dataset_info(dataset_id: str) -> dict[str, Any]:
    path = data_path(dataset_id)
    meta_file = metadata_path(dataset_id)
    if not path.exists() or not meta_file.exists():
        raise FileNotFoundError(f"Dataset not found: {dataset_id}")
    meta = json.loads(meta_file.read_text(encoding="utf-8"))
    frame = read_frame(path)
    date_col = "date"
    dates = pd.to_datetime(frame[date_col], errors="coerce").dropna()
    releases = pd.to_datetime(frame["released_at"], errors="coerce", utc=True).dropna() if "released_at" in frame else pd.Series(dtype="datetime64[ns, UTC]")
    meta.update(
        {
            "id": dataset_id,
            "row_count": len(frame),
            "earliest_observation": dates.min().isoformat() if not dates.empty else None,
            "latest_observation": dates.max().isoformat() if not dates.empty else None,
            "first_usable_release": releases.min().isoformat() if not releases.empty else None,
            "missing_release_timestamps": int(len(frame) - len(releases)) if "released_at" in frame else len(frame),
            "data_sha256": sha256_file(path),
            "gaps": _gap_info(dates, meta.get("frequency", "unknown")),
        }
    )
    return meta


def _gap_info(dates: pd.Series, frequency: str) -> dict[str, Any]:
    if len(dates) < 3:
        return {"count": 0, "largest_gap_days": None, "frequency": frequency}
    ordered = dates.sort_values().drop_duplicates()
    gaps = ordered.diff().dt.total_seconds().dropna() / 86400
    median = float(gaps.median())
    if frequency.lower() in ("daily", "daily sessions", "business daily"):
        threshold = max(4, median * 4)
    elif frequency.lower() in ("weekly", "weekly sessions"):
        threshold = max(14, median * 2.5)
    else:
        threshold = max(median * 1.8, median + 1)
    missing = gaps[gaps > threshold]
    return {
        "count": int(len(missing)),
        "largest_gap_days": float(gaps.max()),
        "frequency": frequency,
    }


def list_datasets() -> list[dict[str, Any]]:
    initialize()
    ids = ["synthetic_audience", "fixture_us_prices"]
    for meta in DATASET_ROOT.glob("*.json"):
        ids.append(meta.stem)
    result = []
    for dataset_id in ids:
        try:
            result.append(dataset_info(dataset_id))
        except (FileNotFoundError, ValueError, KeyError):
            continue
    return result


def read_dataset(dataset_id: str) -> tuple[pd.DataFrame, dict[str, Any]]:
    return read_frame(data_path(dataset_id)), dataset_info(dataset_id)


def save_staging(frame: pd.DataFrame, filename: str) -> str:
    initialize()
    staging_id = uuid.uuid4().hex
    target = STAGING_ROOT / f"{staging_id}.csv"
    frame.to_csv(target, index=False)
    (STAGING_ROOT / f"{staging_id}.json").write_text(
        json.dumps({"filename": os.path.basename(filename)}, indent=2), encoding="utf-8"
    )
    return staging_id


def commit_staging(staging_id: str, mapping: dict[str, Any]) -> dict[str, Any]:
    initialize()
    if not re.fullmatch(r"[a-f0-9]{32}", staging_id):
        raise ValueError("Invalid staging upload ID.")
    source = STAGING_ROOT / f"{staging_id}.csv"
    if not source.exists():
        raise FileNotFoundError("The staged upload has expired or does not exist.")
    raw = pd.read_csv(source)
    date_col, value_col = mapping.get("date_column"), mapping.get("value_column")
    if date_col not in raw or value_col not in raw:
        raise ValueError("Choose existing date and value columns from the preview.")
    symbol_col = mapping.get("symbol_column")
    if symbol_col:
        if symbol_col not in raw:
            raise ValueError("The selected symbol column is not present.")
        symbols = raw[symbol_col].dropna().astype(str).unique()
        symbol_filter = str(mapping.get("symbol_filter", "")).strip()
        if symbol_filter:
            raw = raw.loc[raw[symbol_col].astype(str) == symbol_filter]
        elif len(symbols) > 1:
            raise ValueError("This file contains multiple symbols; enter the symbol to import as one series.")
    normalized = pd.DataFrame(
        {
            "date": pd.to_datetime(raw[date_col], errors="coerce"),
            "value": pd.to_numeric(raw[value_col], errors="coerce"),
        }
    )
    release_col = mapping.get("release_column")
    if release_col:
        if release_col not in raw:
            raise ValueError("The selected release timestamp column is not present.")
        normalized["released_at"] = raw[release_col]
    if symbol_col and symbol_col in raw:
        normalized["symbol"] = raw[symbol_col].astype(str)
    normalized = normalized.dropna(subset=["date", "value"]).sort_values("date")
    if normalized.empty:
        raise ValueError("No rows have both a valid date and numeric value.")
    dataset_id = safe_id(str(mapping.get("name") or Path(json.loads((STAGING_ROOT / f"{staging_id}.json").read_text())["filename"]).stem))
    target = DATASET_ROOT / f"{dataset_id}.csv"
    source_bytes_hash = sha256_file(source)
    normalized.to_csv(target, index=False)
    meta = {
        "name": str(mapping.get("name") or dataset_id),
        "description": str(mapping.get("description", "")),
        "source": str(mapping.get("source", "Local user upload")),
        "source_filename": json.loads((STAGING_ROOT / f"{staging_id}.json").read_text())["filename"],
        "source_file_sha256": source_bytes_hash,
        "units": str(mapping.get("units", "unspecified")),
        "geography": str(mapping.get("geography", "")),
        "frequency": str(mapping.get("frequency", "unknown")),
        "market_timezone": str(mapping.get("market_timezone", "UTC")),
        "retrieved_at": datetime.now(timezone.utc).isoformat(),
        "release_timestamp_column": release_col,
        "release_history": "provided" if release_col else "unknown; trading assumes observation-date end",
    }
    metadata_path(dataset_id).write_text(json.dumps(meta, indent=2), encoding="utf-8")
    source.unlink(missing_ok=True)
    (STAGING_ROOT / f"{staging_id}.json").unlink(missing_ok=True)
    return dataset_info(dataset_id)


def save_dataset(frame: pd.DataFrame, meta: dict[str, Any], dataset_id: str) -> dict[str, Any]:
    initialize()
    dataset_id = safe_id(dataset_id)
    path = DATASET_ROOT / f"{dataset_id}.csv"
    frame.to_csv(path, index=False)
    meta = dict(meta)
    meta.setdefault("name", dataset_id)
    meta.setdefault("retrieved_at", datetime.now(timezone.utc).isoformat())
    metadata_path(dataset_id).write_text(json.dumps(meta, indent=2), encoding="utf-8")
    return dataset_info(dataset_id)


def save_experiment(experiment_id: str, settings: dict[str, Any], result: dict[str, Any], dataset_meta: list[dict]) -> dict[str, Any]:
    initialize()
    experiment_id = safe_id(experiment_id or uuid.uuid4().hex[:12])
    folder = EXPERIMENT_ROOT / experiment_id
    folder.mkdir(parents=True, exist_ok=True)
    manifest = {
        "experiment_id": experiment_id,
        "created_at": datetime.now(timezone.utc).isoformat(),
        "code_version": "0.1.0",
        "engine_sha256": sha256_file(Path(__file__).with_name("engine.py")),
        "requirements_sha256": sha256_file(ROOT / "requirements.txt"),
        "data": [
            {
                "id": entry["id"],
                "data_sha256": entry["data_sha256"],
                "source_file_sha256": entry.get("source_file_sha256"),
                "source": entry.get("source"),
                "units": entry.get("units"),
                "retrieved_at": entry.get("retrieved_at"),
                "instrument_label": entry.get("instrument_label"),
                "release_history": entry.get("release_history"),
            }
            for entry in dataset_meta
        ],
        "strategy_parameters": settings,
        "execution_settings": result.get("assumptions"),
    }
    record = {"experiment_id": experiment_id, "settings": settings, "manifest": manifest, "result": result}
    (folder / "experiment.json").write_text(json.dumps(record, indent=2, default=str), encoding="utf-8")
    (folder / "manifest.json").write_text(json.dumps(manifest, indent=2, default=str), encoding="utf-8")
    return record


def load_experiment(experiment_id: str) -> dict[str, Any]:
    path = EXPERIMENT_ROOT / safe_id(experiment_id) / "experiment.json"
    if not path.exists():
        raise FileNotFoundError(f"Saved experiment not found: {experiment_id}")
    return json.loads(path.read_text(encoding="utf-8"))
