# Local Quant Research Workbench

A Windows-friendly, local-first research and backtesting application. Import a numeric signal, fetch or import market bars, inspect release-aware relationships, test a strategy, click into its fills, and reproduce saved runs from Python or the CLI. The web server binds to `127.0.0.1`; uploaded datasets and saved runs stay in this project folder.

## Run on Windows

1. Install Python 3.10+ (Python 3.14 is supported by this project when its package wheels are available).
2. Double-click `start.bat`, or in PowerShell:

   ```powershell
   .\start.bat
   ```

   The script creates `.venv`, installs `requirements.txt`, and starts the local server.
3. Open <http://127.0.0.1:8000>.

To install/run explicitly:

```powershell
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
.\.venv\Scripts\python.exe -m uvicorn app.main:app --host 127.0.0.1 --port 8000
```

Stop the server with Ctrl+C. Interactive API documentation is at <http://127.0.0.1:8000/docs>.

## First workflow

The initial selectors load two clearly labeled **synthetic** fixtures:

- `data/fixtures/synthetic_audience.csv`: fictional monthly audience counts. Its 2024-01-31 reading was first released on 2024-02-15 at 18:00 New York time, after the US regular-session close.
- `data/fixtures/fixture_us_prices.csv`: fictional daily open/close prices, not an index or a real security.

Choose **Change** for the signal, **External signal threshold**, and a zero threshold. Run the experiment. The January observation must not be visible before its release; its first trade is filled at the 2024-02-16 session open. Select the trade row to see its observation date, exact release timestamp, decision time, fill time and price, fees, and trigger. Change fee/slippage, horizon, lag, date range, or strategy and run another saved experiment.

The relationship analysis shows Pearson and Spearman correlation, release-level sample size, approximate Newey–West/HAC standard error (not a p-value), rolling correlations, and an exploratory lead/lag view. Negative lags in that view can use market outcomes before publication and must not be interpreted as executable evidence. Longer horizons can overlap; samples under 30 releases are flagged. The app does not adjust conclusions for searching many markets/lags.

## Import data

Use **Import a local file** with CSV or Parquet. Preview the columns and map:

- observation date and numeric value (required);
- optional publication/release timestamp, symbol column, and frequency;
- series name, meaning, units, geography, and market timezone.

For multi-symbol files, choose a symbol filter to import one instrument as one series; the app refuses to collapse multiple symbols into one date/value history. Release timestamps should include an offset/timezone where possible (for example `2024-02-15T18:00:00-05:00`). Date/value rows with invalid values are excluded. If release history is absent, the research view can still use the observations, but the backtest visibly assumes availability at the end of the observation date in the signal's configured timezone. The source-file SHA-256 and normalized data SHA-256 are retained in the experiment manifest.

Imported uploads are local-only under `data/local/`; saved experiments and manifests are under `experiments/`. These are ignored by Git. Do not add credentials, private uploads, or restricted data to the repository.

## Market data connector

The first real connector is FRED's public CSV graph download for the documented `SP500` series (`https://fred.stlouisfed.org/series/SP500`); it requires no API key and requests all available observations from the source. It supplies **US S&P 500 price-index closes only**, with coverage beginning in December 2016, no daily open, no total-return series, and no historical release/vintage timestamps. The engine therefore uses close as an explicitly assumed open and observation-date-end availability. The S&P 500 index itself is not directly tradable.

The market interface represents US (New York/USD), Japan (Tokyo/JPY), South Korea (Seoul/KRW), and Singapore (Singapore/SGD). Only the US SP500 series is connected in this first version; import appropriately labeled local series for other markets. The connector explicitly rejects unsupported markets/series rather than returning success-shaped empty data. For tradable results, import an OHLC tradable proxy or security and label the instrument, currency, and total-return status precisely. For stronger provenance, attach historical release/vintage information where available.

To add a provider, implement a connector in `app/connectors.py` (or add a module following its `fetch_*` pattern) that returns a date/open/close frame and explicit metadata: source URL/name, retrieval time, instrument label and type, units/currency, market timezone, frequency, and availability limits. Add a market selector entry and route in `app/main.py`; keep credentials in environment variables or a local untracked `.env`, never in code, fixtures, logs, or Git. Add a small connector test that mocks the provider response and verifies the normalized schema and error path. Do not silently label a search-interest proxy as audience counts.

## Strategies and execution assumptions

Built-in strategies are **buy and hold**, a close-based **moving average**, and an **external-signal threshold** (long/flat by default, optional shorting). The signal rule acts on a release-ordered transformed value; threshold fitting can use the in-sample median, and walk-forward mode recalculates a median from earlier released values only. These are deliberately small baseline examples, not recommendations.

The independent engine and strategy interface are in [`app/engine.py`](app/engine.py). Its `Strategy.on_bar(context)` receives histories keyed by instrument/signal name, price history through the decision bar's close, signal rows released by that time, and current cash/positions/equity; return `Order` objects with target quantities. A custom strategy can be composed around multiple named histories and instrument state, but the built-in web runner currently supplies only one selected signal and one target and the simulator currently executes one target instrument. Extending the allocator/fill loop for portfolio-level multi-asset orders is still required before multi-instrument strategies can be run faithfully. `strategies/example_external_signal.py` is an editable example. For a saved UI experiment, run the custom implementation with:

```powershell
.\.venv\Scripts\python.exe -m app.cli run <experiment-id> --strategy-file strategies\example_external_signal.py --output custom-result.json
```

Custom strategies run locally as Python code and are intentionally not uploaded to or executed by the server.

Version 0.1 simulates one selected daily-bar asset, market orders, fixed-quantity target positions, cash, optional shorting, per-fill fee bps and adverse slippage bps. A signal is actionable only at the first modeled session open strictly after its release/decision timestamp; close-based moving-average decisions fill at the following available open. US (09:30–16:00), Japan (09:00–15:00), South Korea (09:00–15:30), and Singapore (09:00–17:00) use representative local exchange hours; other timezones default to 09:30–16:00. Sessions are inferred from source date rows and do not use a full exchange-holiday calendar. Missing OHLC opens are proxied by the value/close and labeled. No leverage/margin, dividends, borrow fees, partial fills, limit orders, intraday bars, multi-asset portfolio construction, FX conversion, or interest on cash are modeled. Positions are marked at the final close, not force-liquidated.

Date range, in-sample end, out-of-sample start, fit mode, walk-forward switch, and all execution parameters are saved with each experiment. A median fit uses only observations dated through the selected in-sample cutoff; the OOS start must follow it. Risk metrics use daily marked equity, 252 sessions/year, and the user-provided annual risk-free rate; short fixture histories make annualized values especially unstable.

## Reproduce an experiment

Every UI run writes `experiments/<id>/experiment.json` and `manifest.json`, recording configuration, data hashes, engine source hash, source metadata, and execution assumptions.

```powershell
.\.venv\Scripts\python.exe -m app.cli run <experiment-id> --output reproduced.json
```

The command reloads the locally stored datasets and recomputes research and backtest results. Compare `backtest.trades` and `backtest.metrics` with the saved UI run. It reports whether the current engine SHA-256 matches the saved manifest. If source code or a local dataset has changed, inspect the reported hashes; the run is not silently claimed to use the old code or bytes.

## Tests

```powershell
.\.venv\Scripts\python.exe -m unittest discover -s tests -v
```

The acceptance regressions check after-close release visibility / next-open fill and release attribution, future-value revision isolation for earlier fills/equity, exact fixed-quantity fee reduction, release-counted effective sample size, and a saved UI-engine result reproduced by the CLI.

## GitHub-ready publication

This workspace did not contain a Git repository or a designated GitHub remote, so no remote was assumed and no private data is published. Review `.gitignore`, initialize a local repository, and set your own empty GitHub repository URL:

```powershell
git init
git add .gitignore README.md requirements.txt start.bat app data\fixtures strategies tests
git commit -m "Build local quantitative research workbench"
git branch -M main
git remote add origin https://github.com/<YOUR-ACCOUNT>/<YOUR-REPOSITORY>.git
git push -u origin main
```
