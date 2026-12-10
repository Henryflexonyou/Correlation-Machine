from __future__ import annotations

import asyncio
import io
import json
import unittest
import uuid
from pathlib import Path

import pandas as pd
import httpx

from app import storage
from app.main import app
from app.cli import reproduce
from app.engine import analyze, run_backtest


ROOT = Path(__file__).resolve().parents[1]


def api_request(method: str, url: str, **kwargs):
    async def send():
        async with httpx.AsyncClient(
            transport=httpx.ASGITransport(app=app),
            base_url="http://test",
        ) as client:
            return await client.request(method, url, **kwargs)

    return asyncio.run(send())


def fixtures() -> tuple[pd.DataFrame, pd.DataFrame]:
    return (
        pd.read_csv(ROOT / "data" / "fixtures" / "synthetic_audience.csv"),
        pd.read_csv(ROOT / "data" / "fixtures" / "fixture_us_prices.csv"),
    )


def settings(fee_bps: float = 0) -> dict:
    return {
        "signal_transform": "change",
        "target_transform": "returns",
        "strategy": "external_signal",
        "threshold": 0,
        "fixed_quantity": 1,
        "initial_cash": 10000,
        "fee_bps": fee_bps,
        "slippage_bps": 0,
        "allow_short": False,
        "horizon": 1,
        "lag": 0,
        "rolling_window": 3,
        "symbol": "SYNTH-US",
    }


class AcceptanceTests(unittest.TestCase):
    def test_january_release_is_not_traded_before_publication_and_fills_next_open(self) -> None:
        signal, market = fixtures()
        result = run_backtest(signal, market, settings())
        first = result["trades"][0]
        self.assertEqual(first["signal_observation_date"], "2024-01-31")
        self.assertEqual(first["signal_release_timestamp"], "2024-02-15T23:00:00+00:00")
        self.assertEqual(first["fill_date"], "2024-02-16")
        self.assertEqual(first["fill_price"], 102)
        self.assertEqual(first["availability_assumed"], False)
        self.assertEqual(first["side"], "buy")
        self.assertTrue(all(t["fill_date"] > "2024-02-15" for t in result["trades"] if t["signal_observation_date"] == "2024-01-31"))

    def test_signal_release_timezone_is_independent_of_market_timezone(self) -> None:
        signal, market = fixtures()
        signal = pd.DataFrame(
            {
                "date": ["2023-12-31", "2024-01-31"],
                "value": [5, 10],
                "released_at": ["2024-01-15 17:00:00", "2024-02-15 17:00:00"],
            }
        )
        result = run_backtest(signal, market, settings(), "America/New_York", signal_timezone="Asia/Tokyo")
        self.assertEqual(result["trades"][0]["signal_release_timestamp"], "2024-02-15T08:00:00+00:00")
        self.assertEqual(result["trades"][0]["fill_date"], "2024-02-15")

    def test_future_audience_revision_does_not_change_earlier_trades_or_equity(self) -> None:
        signal, market = fixtures()
        baseline = run_backtest(signal, market, settings())
        revised = signal.copy()
        revised.loc[revised["date"] == "2024-04-30", "value"] = 9000
        changed = run_backtest(revised, market, settings())
        baseline_prefix = [row for row in baseline["equity_curve"] if row["date"] <= "2024-04-16"]
        changed_prefix = [row for row in changed["equity_curve"] if row["date"] <= "2024-04-16"]
        self.assertEqual(baseline_prefix, changed_prefix)
        self.assertEqual(
            [t for t in baseline["trades"] if t["fill_date"] <= "2024-04-16"],
            [t for t in changed["trades"] if t["fill_date"] <= "2024-04-16"],
        )

    def test_fee_reduces_equity_by_exact_fixed_quantity_fill_fees(self) -> None:
        signal, market = fixtures()
        free = run_backtest(signal, market, settings(0))
        charged = run_backtest(signal, market, settings(10))
        expected_fee = sum(t["quantity"] * t["fill_price"] * 10 / 10000 for t in charged["trades"])
        self.assertGreater(len(charged["trades"]), 1)
        self.assertAlmostEqual(free["metrics"]["ending_equity"] - charged["metrics"]["ending_equity"], expected_fee, places=9)

    def test_research_counts_releases_not_carried_daily_rows(self) -> None:
        signal, market = fixtures()
        result = analyze(signal, market, {"signal_transform": "level", "horizon": 1, "lag": 0})
        self.assertLessEqual(result["effective_n"], len(signal))
        self.assertEqual(result["effective_n"], len(result["pairs"]))
        self.assertTrue(result["flags"]["small_sample"])

    def test_saved_ui_and_cli_results_match(self) -> None:
        signal, market = fixtures()
        suffix = uuid.uuid4().hex[:10]
        signal_id = f"acceptance-signal-{suffix}"
        target_id = f"acceptance-target-{suffix}"
        signal_meta = storage.save_dataset(
            signal,
            {"name": "acceptance signal", "source": "test fixture", "units": "fictional units", "frequency": "monthly", "market_timezone": "America/New_York"},
            signal_id,
        )
        target_meta = storage.save_dataset(
            market,
            {"name": "acceptance target", "source": "test fixture", "units": "USD", "frequency": "daily", "market_timezone": "America/New_York"},
            target_id,
        )
        config = settings()
        config.update({"signal_id": signal_id, "target_id": target_id})
        response = api_request(
            "POST",
            "/api/experiments/run",
            json={"experiment_id": f"acceptance-cli-ui-{suffix}", "settings": config},
        )
        self.assertEqual(response.status_code, 200, response.text)
        saved = response.json()
        ui_result = saved["result"]["backtest"]
        cli_result = reproduce(saved["experiment_id"])
        self.assertEqual(ui_result["trades"], cli_result["backtest"]["trades"])
        self.assertEqual(ui_result["metrics"], cli_result["backtest"]["metrics"])
        # Ensure manifest survives independently from the returned in-memory result.
        manifest_path = storage.EXPERIMENT_ROOT / saved["experiment_id"] / "manifest.json"
        self.assertTrue(json.loads(manifest_path.read_text(encoding="utf-8"))["engine_sha256"])
        for dataset_id in (signal_id, target_id):
            storage.data_path(dataset_id).unlink()
            storage.metadata_path(dataset_id).unlink()
        experiment_dir = storage.EXPERIMENT_ROOT / saved["experiment_id"]
        (experiment_dir / "experiment.json").unlink()
        (experiment_dir / "manifest.json").unlink()
        experiment_dir.rmdir()

    def test_csv_import_preview_and_column_mapping_work(self) -> None:
        response = api_request(
            "POST",
            "/api/import/preview",
            files={
                "file": (
                    "unusual-series.csv",
                    b"period,observations,published,ticker\n2025-01-31,3.5,2025-02-10T12:00:00Z,AAA\n2025-01-31,4,2025-02-10T12:00:00Z,BBB\n",
                    "text/csv",
                )
            },
        )
        self.assertEqual(response.status_code, 200, response.text)
        preview = response.json()
        self.assertEqual(preview["columns"], ["period", "observations", "published", "ticker"])
        dataset_id = "import-test-" + preview["staging_id"][:10]
        mapping = {
            "name": dataset_id,
            "date_column": "period",
            "value_column": "observations",
            "release_column": "published",
            "symbol_column": "ticker",
            "units": "test units",
            "frequency": "monthly",
            "market_timezone": "UTC",
        }
        rejected = api_request(
            "POST",
            "/api/import/commit",
            json={
                "staging_id": preview["staging_id"],
                "mapping": mapping,
            },
        )
        self.assertEqual(rejected.status_code, 400)
        mapping["symbol_filter"] = "AAA"
        imported = api_request(
            "POST",
            "/api/import/commit",
            json={"staging_id": preview["staging_id"], "mapping": mapping},
        )
        self.assertEqual(imported.status_code, 200, imported.text)
        self.assertEqual(imported.json()["row_count"], 1)
        self.assertIsNotNone(imported.json()["first_usable_release"])
        self.assertEqual(storage.read_dataset(dataset_id)[0]["symbol"].iloc[0], "AAA")
        storage.data_path(dataset_id).unlink()
        storage.metadata_path(dataset_id).unlink()

    def test_parquet_upload_preview_is_supported(self) -> None:
        data = io.BytesIO()
        pd.DataFrame({"timestamp": ["2025-01-01"], "measurement": [2.5]}).to_parquet(data, index=False)
        response = api_request(
            "POST",
            "/api/import/preview",
            files={"file": ("sample.parquet", data.getvalue(), "application/octet-stream")},
        )
        self.assertEqual(response.status_code, 200, response.text)
        self.assertEqual(response.json()["columns"], ["timestamp", "measurement"])
        staging_id = response.json()["staging_id"]
        (storage.STAGING_ROOT / f"{staging_id}.csv").unlink()
        (storage.STAGING_ROOT / f"{staging_id}.json").unlink()


if __name__ == "__main__":
    unittest.main()
