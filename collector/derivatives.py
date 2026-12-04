"""Funding and open-interest snapshots, sourced from public tickers."""
from database.db import Database


def collect_derivatives_snapshot(db: Database, tickers: list[dict]) -> None:
    # save_tickers stores openInterest, fundingRate and fundingRatePrediction
    # as typed columns as well as preserving the complete original payload.
    db.save_raw("derivatives_ticker_fields", None, {
        "captured_count": len(tickers),
        "fields": ["openInterest", "fundingRate", "fundingRatePrediction"],
    })
