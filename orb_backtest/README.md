# SPX 0DTE ORB backtest (points only)

Two scripts:

| File | What it does |
|---|---|
| `fetch_data.py` | Downloads 1 year of 1-minute bars from Massive (SPX, or SPY if your plan has no indices) into `data/bars_1min.csv`. Run once. |
| `backtest.py` | Runs the strategy on that file. Writes `output/trade_log.csv` and `output/summary.txt`. Re-run as often as you like. |

```
pip install -r requirements.txt
python fetch_data.py      # asks for your Massive API key
python backtest.py
```

Settings such as the target, slippage and the SPY-to-SPX multiplier are at the top of `backtest.py`.

## Assumptions to know about
- Timestamps are converted to US Central Time. Regular session is 8:30-14:59 CT.
- Half-days (market closes at 12:00 CT) are skipped and listed in the summary.
- No new entries on the 12:00 bar itself. The latest entry is the 11:59 bar.
- The entry bar fills at the trigger even if it opened past it (counted as "gap-through fills").
- If the entry bar touches the stop, the stop is filled at the stop level. On later bars, a bar that *opens* past the stop fills at that open, which is worse.
- Stop and target touched in the same bar: the stop is taken.
- SPY fallback: prices x 10. SPX/SPY is not exactly 10, so levels are approximate. The 30-point target equals about $3.00 on SPY.
- `mfe_points` in the trade log is the best open profit a trade reached, capped at 30.
