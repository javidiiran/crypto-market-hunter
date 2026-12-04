"""Order-book snapshot collection."""
from collector.market_data import KrakenFuturesClient
from database.db import Database


def collect_orderbook(client: KrakenFuturesClient, db: Database, symbol: str) -> bool:
    try:
        payload = client.get_orderbook(symbol)
        db.save_raw("orderbook", symbol, payload)
        db.save_orderbook(symbol, payload)
        return True
    except Exception as exc:
        db.save_error("orderbook", symbol, str(exc))
        return False
