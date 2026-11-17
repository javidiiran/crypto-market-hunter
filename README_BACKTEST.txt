SCANNER 9 - BTC 15m BACKTEST

Files:
- backtest.py: independent historical replay engine
- requirements.txt: Python dependencies

Run:
  python -m pip install -r requirements.txt
  python backtest.py

Optional output folder:
  python backtest.py --out results

The script automatically selects a tradable BTC Kraken Futures contract, fetches
30 days of 15-minute candles plus 300 warm-up candles, then replays every candle
chronologically. It creates backtest_report.xlsx and backtest_trades.csv.

Locked model:
- SQZMOM 15m + Pure Momentum 15m, using Scanner 9 indicator rules
- $100 initial balance, 20x leverage, 10% of free balance margin per entry
- Stop = lowest low / highest high of the last 10 closed candles at signal close
- Target = 4R; entry at next candle open
- Estimated fee 0.05% each side; adverse slippage 0.02% each side
- Concurrent trades are independent; reserved margin is removed from free balance
- If SL and TP are both touched in one candle, SL is assumed first
- Open trades at period end remain open and are reported separately
- Liquidation is NOT simulated; this report models stop/target execution only

No live scanner file, Telegram, state.json, altcoin ranking, or GitHub workflow
is imported, modified, or required.
