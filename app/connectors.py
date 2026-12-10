"""Market data connectors."""

from __future__ import annotations

import io
import urllib.error
import urllib.parse
import urllib.request

import pandas as pd


MARKETS = {
    "US": {"name": "United States", "timezone": "America/New_York", "currency": "USD", "provider": "FRED SP500"},
    "JP": {"name": "Japan", "timezone": "Asia/Tokyo", "currency": "JPY", "provider": "Import a source file"},
    "KR": {"name": "South Korea", "timezone": "Asia/Seoul", "currency": "KRW", "provider": "Import a source file"},
    "SG": {"name": "Singapore", "timezone": "Asia/Singapore", "currency": "SGD", "provider": "Import a source file"},
}


def fetch_fred(series_id: str, market: str) -> tuple[pd.DataFrame, dict]:
    """Fetch FRED's public CSV graph download; the bundled connector covers the US SP500 series."""
    market_key = market.upper()
    if market_key not in MARKETS:
        raise ValueError(f"Unsupported market: {market}. Supported markets: {', '.join(MARKETS)}.")
    if market_key != "US":
        raise ValueError(
            f"The configured FRED connector currently covers the US only. For {MARKETS[market_key]['name']}, import a CSV/Parquet file with local market timestamps."
        )
    series_id = series_id.strip().upper()
    if series_id != "SP500":
        raise ValueError("This first-version connector supports FRED series SP500 only.")
    url = "https://fred.stlouisfed.org/graph/fredgraph.csv?" + urllib.parse.urlencode({"id": series_id})
    request = urllib.request.Request(url, headers={"User-Agent": "LocalQuantWorkbench/1.0"})
    try:
        with urllib.request.urlopen(request, timeout=30) as response:
            payload = response.read()
    except (urllib.error.URLError, TimeoutError) as exc:
        raise RuntimeError(f"FRED request failed: {exc}") from exc
    try:
        source = pd.read_csv(io.BytesIO(payload))
    except (pd.errors.ParserError, pd.errors.EmptyDataError) as exc:
        raise RuntimeError(f"FRED returned an unreadable CSV for {series_id}.") from exc
    value_column = next((column for column in source.columns if column.lower() == series_id.lower()), None)
    date_column = next((column for column in source.columns if column.lower() in ("observation_date", "date")), None)
    if not value_column or not date_column:
        raise RuntimeError(f"FRED returned no observations for {series_id}. Check the provider's series coverage.")
    frame = pd.DataFrame(
        {
            "date": pd.to_datetime(source[date_column], errors="coerce"),
            "value": pd.to_numeric(source[value_column], errors="coerce"),
        }
    ).dropna(subset=["date", "value"]).sort_values("date")
    frame["close"] = frame["value"]
    if frame.empty:
        raise RuntimeError(f"FRED returned no usable numeric observations for {series_id}.")
    meta = {
        "name": "S&P 500 daily price index (FRED)",
        "source": "Federal Reserve Bank of St. Louis FRED",
        "source_url": url,
        "series_url": f"https://fred.stlouisfed.org/series/{series_id}",
        "retrieved_at": pd.Timestamp.now(tz="UTC").isoformat(),
        "market": market_key,
        "market_name": MARKETS[market_key]["name"],
        "market_timezone": MARKETS[market_key]["timezone"],
        "currency": MARKETS[market_key]["currency"],
        "instrument_label": "S&P 500 price index · index level · price-only, not total return · USD index points · not directly tradable",
        "instrument_type": "Index (not directly tradable)",
        "units": "USD-denominated index points",
        "frequency": "daily sessions",
        "availability": "FRED daily close series has no historical release/vintage timestamp in this connector; trading assumes observation-date end and a close-as-open proxy.",
        "open_is_close_proxy": True,
        "earliest_source_coverage": str(frame["date"].min().date()),
        "latest_source_observation": str(frame["date"].max().date()),
    }
    return frame, meta
