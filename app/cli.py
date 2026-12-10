"""Reproduce a saved UI experiment from the command line."""

from __future__ import annotations

import argparse
import importlib.util
import json
from pathlib import Path
from typing import Any

from app import storage
from app.engine import Strategy, StrategyContext, analyze, run_backtest


def _load_custom(path: str | None) -> Strategy | None:
    if not path:
        return None
    strategy_path = Path(path).resolve()
    spec = importlib.util.spec_from_file_location("local_user_strategy", strategy_path)
    if spec is None or spec.loader is None:
        raise ValueError(f"Cannot load strategy file: {strategy_path}")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    strategy_class = getattr(module, "CustomStrategy", None)
    if strategy_class is None:
        raise ValueError("Strategy file must define CustomStrategy.")
    strategy = strategy_class()
    if not isinstance(strategy, Strategy):
        raise ValueError("CustomStrategy must implement the app.engine.Strategy interface.")
    return strategy


def reproduce(experiment_id: str, output: str | None = None, strategy_file: str | None = None) -> dict[str, Any]:
    storage.initialize()
    saved = storage.load_experiment(experiment_id)
    settings = dict(saved["settings"])
    if strategy_file:
        settings["strategy"] = "custom"
    signal, signal_meta = storage.read_dataset(settings["signal_id"])
    target, target_meta = storage.read_dataset(settings["target_id"])
    signal_id, target_id = settings["signal_id"], settings["target_id"]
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
    engine_hash = storage.sha256_file(Path(__file__).with_name("engine.py"))
    saved_data_hashes = {entry["id"]: entry["data_sha256"] for entry in saved.get("manifest", {}).get("data", [])}
    actual_data_hashes = {signal_id: signal_meta["data_sha256"], target_id: target_meta["data_sha256"]}
    result = {
        "experiment_id": experiment_id,
        "settings": settings,
        "relationship": analyze(signal, target, research_settings, timezone, signal_timezone),
        "backtest": run_backtest(
            signal,
            target,
            settings,
            timezone,
            custom_strategy=_load_custom(strategy_file),
            signal_timezone=signal_timezone,
        ),
        "data_hashes": actual_data_hashes,
        "code_version": "0.1.0",
        "engine_sha256": engine_hash,
        "code_matches_saved_manifest": engine_hash == saved.get("manifest", {}).get("engine_sha256"),
        "data_matches_saved_manifest": all(saved_data_hashes.get(key) == value for key, value in actual_data_hashes.items()),
    }
    if strategy_file:
        result["custom_strategy_sha256"] = storage.sha256_file(Path(strategy_file).resolve())
    text = json.dumps(result, indent=2, default=str)
    if output:
        Path(output).resolve().write_text(text + "\n", encoding="utf-8")
    return result


def main() -> None:
    parser = argparse.ArgumentParser(description="Reproduce a saved Local Quant Workbench experiment.")
    subparsers = parser.add_subparsers(dest="command", required=True)
    run = subparsers.add_parser("run", help="Run a saved experiment with current local data.")
    run.add_argument("experiment_id")
    run.add_argument("--output", help="Write full result JSON to this path (default: stdout).")
    run.add_argument("--strategy-file", help="Run local CustomStrategy from this Python file.")
    args = parser.parse_args()
    result = reproduce(args.experiment_id, args.output, args.strategy_file)
    if not args.output:
        print(json.dumps(result, indent=2, default=str))
    else:
        print(f"Reproduced {args.experiment_id}; result written to {Path(args.output).resolve()}")


if __name__ == "__main__":
    main()
