# Crypto Market Hunter

Independent Kraken Futures market-data collection and research project.

## Project scope

The project is divided into four stages:

1. **Data Collector** — capture public market data from all active Kraken Futures contracts.
2. **Market Analyzer** — calculate market-state features and label later price outcomes.
3. **Backtester** — evaluate transparent baseline rules against stored history.
4. **Market Hunter** — rank current watchlist candidates for further research.

The implementation does **not** place orders or claim that heuristic scores are probabilities.

## Collection

The collector stores active Kraken Futures instruments, ticker snapshots, 1m/5m/15m/1h candles, periodic order-book snapshots, and recent public trade history. Timestamps are UTC; SQLite excludes candles that are still forming. All active contracts are rotated through in batches to respect public API limits.

GitHub Actions starts a bounded collection session every five minutes. Each run is temporary, so the latest SQLite database is restored from Google Drive (when configured), updated, and uploaded again. A rolling seven-day GitHub Actions artifact is retained as a fallback. Scheduled starts are best-effort and may be delayed by GitHub; this is not a guaranteed real-time 24/7 service.

## Research

The analyzer calculates returns, volume ratio/z-score, RSI, ATR, EMA, MACD histogram, Bollinger width, and candle range/body. Forward labels check whether +10% or -10% is reached first within 10h and 20h; same-candle two-sided touches are marked ambiguous.

The baseline backtester evaluates an exploratory condition using 1h movement, abnormal volume, and aligned MACD. The pattern miner searches candidate single- and two-feature rules with chronological train/validation/test splits and a horizon-sized embargo. Hunter scores remain heuristic research rankings, not probabilities or trading signals.

## Google Drive persistence (free account storage)

The database is stored as a private file named `market_hunter.sqlite3` in the connected user's Google Drive root. The integration uses Google OAuth refresh-token authentication and the narrow `drive.file` scope. It creates the file on the first successful upload and updates that same file on later runs.

Create a Google Cloud project, enable the Google Drive API, configure Google Auth Platform, and create an OAuth 2.0 client. The Google OAuth Playground requires a **Web application** client with this exact authorized redirect URI: \`https://developers.google.com/oauthplayground\`. In OAuth Playground settings, select **Use your own OAuth credentials**, enter that client ID and secret, and request only \`https://www.googleapis.com/auth/drive.file\`. Authorize the account that owns the Drive and exchange the code for tokens. Add the client ID, client secret, and refresh token as repository Actions secrets:

- `GOOGLE_DRIVE_CLIENT_ID`
- `GOOGLE_DRIVE_CLIENT_SECRET`
- `GOOGLE_DRIVE_REFRESH_TOKEN`

Never commit these values or paste them into public issues or source files. For an External OAuth app left in Testing, Google may expire refresh tokens after seven days; publish the consent app to Production for persistent unattended use. Google may show an unverified-app warning for a personal-use app; only proceed if the OAuth client and project are yours and the requested scope is `drive.file`.

The optional Cloudflare R2 integration remains as a fallback if its secrets are configured. GitHub artifacts are also retained for seven days.

## Run locally

Requires Python 3.11+.

```bash
python -m pip install -r requirements.txt
python main.py --once
```

Run research after sufficient history accumulates:

```bash
python -m analysis.analyzer
python -m analysis.pattern_miner
python -m analysis.backtester
python -m analysis.hunter
```

## Safety and scope

Research/data infrastructure only. No private Kraken API credentials, trading permissions, or order-placement code. Never commit secrets to this public repository.
