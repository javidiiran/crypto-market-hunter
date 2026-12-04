# Crypto Market Hunter

Independent Kraken Futures market-data collection and research project.

## Current stage: Phase 1 — Data Collector

This repository collects public market data only. It does **not** create trading signals, forecasts, or place orders.

### What is collected
- Active Kraken Futures contracts, instrument metadata, and ticker snapshots.
- Trade-price OHLC candles at 1m, 5m, 15m, and 1h resolutions.
- Periodic order-book snapshots.
- Recent public trade history.
- Open interest and funding fields when supplied by tickers.
- Raw API responses and collection errors for later auditing.

All timestamps are stored in UTC. SQLite uses WAL mode and idempotent keys to avoid duplicate candles and trades.

### Collection cadence and coverage
GitHub Actions starts a bounded collection session every five minutes. Each session runs for about 4 minutes and 30 seconds, with a 120-second cycle target and a rotating symbol queue. A rotating batch is intentional: requesting every timeframe, order book, and trade history for every contract every two minutes can overload public endpoints and cause rate limiting. The queue gradually covers the full active contract universe.

GitHub-hosted runners are ephemeral. The workflow restores the latest SQLite snapshot from a rolling GitHub Actions artifact, uploads the updated database, and deletes older snapshots. The artifact is retained for seven days, so the five-minute collector schedule refreshes it regularly. This is a practical starter persistence layer, **not a permanent database archive**; for long-term production research, move SQLite to durable object storage or a managed database.

### Run locally
Requires Python 3.11+.

\`\`\`bash
python -m pip install -r requirements.txt
python main.py --once
\`\`\`

Continuous local collection:

\`\`\`bash
python main.py
\`\`\`

Optional tuning is documented in \`config.py\`. Public endpoints require no API keys.

### GitHub Actions
- Scheduled workflow: every five minutes (GitHub may delay scheduled starts).
- Manual run: Actions → Kraken Futures Collector → Run workflow.
- The job is bounded and exits cleanly.
- The latest SQLite artifact is restored and replaced automatically; only the newest snapshot is retained.

### Database
Default path: \`data/market_hunter.sqlite3\`.

Tables: \`instruments\`, \`ticker_snapshots\`, \`candles\`, \`orderbook_snapshots\`, \`trades\`, \`raw_events\`, \`collection_errors\`, and \`collector_state\`.

### Safety and scope
Research/data infrastructure only. No private API credentials, trading permissions, or order-placement code. Never commit secrets to this public repository.

### API references
- [Kraken Futures tickers](https://docs.kraken.com/api/docs/futures-api/trading/get-tickers/)
- [Kraken Futures order book](https://docs.kraken.com/api/docs/futures-api/trading/get-orderbook)
- [Kraken Futures public trade history](https://docs.kraken.com/api/docs/futures-api/trading/get-history)
- [Kraken Futures candles](https://docs.kraken.com/api/docs/futures-api/charts/candles)
