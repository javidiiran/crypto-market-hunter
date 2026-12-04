# Crypto Market Hunter

Independent Kraken Futures market-data collection and research project.

## Project scope

The project is divided into four independent stages:

1. **Data Collector** — capture public market data from all active Kraken Futures contracts.
2. **Market Analyzer** — calculate market-state features and label later price outcomes.
3. **Backtester** — evaluate transparent baseline rules against the stored history.
4. **Market Hunter** — rank current watchlist candidates for further research.

The current implementation includes all four stages as a research pipeline. It does **not** place orders, send trading instructions, or claim that heuristic scores are probabilities.

## Data Collector

Collected data:
- Active Kraken Futures contracts, instrument metadata, and ticker snapshots.
- Trade-price OHLC candles at 1m, 5m, 15m, and 1h resolutions.
- Periodic order-book snapshots.
- Recent public trade-history samples.
- Open interest and funding fields when supplied by tickers.
- Raw API responses and collection errors for auditing.

All timestamps are stored in UTC. SQLite uses WAL mode and idempotent keys to avoid duplicate candles and trades.

### Collection cadence and coverage

GitHub Actions starts a bounded collection session every five minutes. Each session runs for about 3 minutes with a 120-second cycle target, leaving time for database synchronization before the next scheduled start. A rotating batch is intentional: requesting every timeframe, order book, and trade history for every contract every two minutes can overload public endpoints and cause rate limiting. All active contracts are included in the rotation, but each symbol's detailed data is sampled in turn rather than fetched simultaneously.

GitHub-hosted runners are ephemeral. When the four Cloudflare R2 repository secrets are configured, each successful scheduled collection run restores the SQLite snapshot from R2 and uploads the updated database back to the same bucket. A rolling seven-day GitHub Actions artifact remains as a fallback backup. Scheduled starts are best-effort and may be delayed by GitHub; this is not a guaranteed real-time 24/7 service.

## Research pipeline

The analyzer uses 5-minute candles to calculate:
- Returns over 5m, 15m, 30m, and 1h.
- Volume ratio and volume z-score.
- RSI(14), ATR(14), ATR percentage.
- EMA(12/26), MACD histogram.
- Bollinger width, candle range, and body percentage.

Forward labels are created only after the future window exists. For each candle, the analyzer checks whether price first reaches +10% or -10% within 10h and 20h. If both barriers are touched in the same candle, the outcome is marked ambiguous rather than guessing which happened first.

The baseline backtester evaluates an explicit exploratory condition: 1h absolute move between 1% and 3%, 20-bar volume ratio at least 1.5, and MACD histogram aligned with direction. It reports resolved sample count and hit rate; overlapping observations are not independent and results are not a guarantee of future performance.

Market Hunter creates a heuristic watchlist using early momentum, abnormal volume, MACD alignment, RSI context, and ATR. The daily pattern miner searches for single- and two-condition rules associated with +10% or -10% first-touch outcomes over 10h and 20h. Candidate rules use chronological 60/20/20 train/validation/test splits: thresholds are learned on the oldest segment, selected on validation, and separately reported on the newest holdout. The Hunter can add ranking points when current features match a mined rule that also has holdout support. Scores and historical precision are research statistics, **not probabilities or confirmed signals**. Overlapping future windows and cross-symbol dependence can inflate apparent sample counts.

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

Run the research pipeline after enough history has accumulated:

\`\`\`bash
python -m analysis.analyzer
python -m analysis.pattern_miner
python -m analysis.backtester
python -m analysis.hunter
\`\`\`

Optional tuning is documented in \`config.py\`. Public endpoints require no API keys.

## GitHub Actions

- Collector schedule: every five minutes (GitHub may delay scheduled starts).
- Daily research schedule: 00:07 UTC.
- Manual run: Actions → Kraken Futures Collector and Research → Run workflow.
- Python compilation and deterministic unit tests run before collection.
- Each job is bounded and exits cleanly; it does not pretend a hosted runner can run forever.
- When configured, Cloudflare R2 is the persistent SQLite store and is synchronized after each collection run; the latest seven-day GitHub artifact is retained as a fallback.

To enable R2, create a private bucket (for example `scanner2-backups`) and add these repository Actions secrets: `CLOUDFLARE_R2_ACCOUNT_ID`, `CLOUDFLARE_R2_ACCESS_KEY_ID`, `CLOUDFLARE_R2_SECRET_ACCESS_KEY`, and `CLOUDFLARE_R2_BUCKET`.

## Database

Default path: \`data/market_hunter.sqlite3\`.

Tables include \`instruments\`, \`ticker_snapshots\`, \`candles\`, \`orderbook_snapshots\`, \`trades\`, \`raw_events\`, \`collection_errors\`, \`collector_state\`, \`analysis_features\`, \`forward_labels\`, \`backtest_runs\`, and \`hunter_candidates\`.

## Safety and scope

Research/data infrastructure only. No private API credentials, trading permissions, or order-placement code. Never commit secrets to this public repository.

## API references

- [Kraken Futures tickers](https://docs.kraken.com/api/docs/futures-api/trading/get-tickers/)
- [Kraken Futures order book](https://docs.kraken.com/api/docs/futures-api/trading/get-orderbook)
- [Kraken Futures public trade history](https://docs.kraken.com/api/docs/futures-api/trading/get-history)
- [Kraken Futures candles](https://docs.kraken.com/api/docs/futures-api/charts/candles)
