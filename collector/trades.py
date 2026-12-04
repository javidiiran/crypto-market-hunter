"""Recent public trade-history collection."""
from collector.market_data import KrakenFuturesClient
from database.db import Database


def collect_trades(client: KrakenFuturesClient, db: Database, symbol: str) -> bool:
    try:
        payload = client.get_trade_history(symbol)
        db.save_raw("history", symbol, payload)
        db.save_trades(symbol, payload)
        return True
    except Exception as exc:
        db.save_error("history", symbol, str(exc))
        return False
