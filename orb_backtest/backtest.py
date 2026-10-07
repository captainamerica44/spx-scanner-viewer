"""
Step 2 of the SPX 0DTE ORB backtest: run the strategy on the saved bars.

Points only (no options pricing). Rules:
  - Opening range (OR) = high/low of the 30 one-minute bars 8:30-8:59 CT.
  - Long  trigger = OR_high + 0.25. Fills when a bar's high >= trigger.
  - Short trigger = OR_low  - 0.25. Fills when a bar's low  <= trigger.
  - Stop  = OR midpoint. Target = 30 points from entry.
  - Time stop = close of the 12:00 CT bar.
  - Long and short are independent trades; both can happen on the same day.
  - If one bar touches both stop and target, the STOP wins (conservative).

How to run
  python backtest.py

Reads  data/bars_1min.csv           (made by fetch_data.py)
Writes output/trade_log.csv         (one row per trade)
       output/summary.txt           (everything printed to the screen)
"""

import os
from datetime import time as clock

import pandas as pd

# ---------------------------------------------------------------- settings
HERE = os.path.dirname(os.path.abspath(__file__))
DATA_FILE = os.path.join(HERE, "data", "bars_1min.csv")
OUT_DIR = os.path.join(HERE, "output")

SLIPPAGE = 0.25          # points added beyond the OR for the entry trigger
TARGET_POINTS = 30.0     # profit target in SPX points
SPY_TO_SPX = 10.0        # used only when the data is SPY instead of SPX

SESSION_OPEN = clock(8, 30)     # regular session, Central Time
SESSION_LAST_BAR = clock(14, 59)
OR_LAST_BAR = clock(8, 59)      # opening range = 8:30 ... 8:59
TRADE_START = clock(9, 0)
TIME_STOP_BAR = clock(12, 0)    # exit at the close of this bar
LAST_ENTRY_BAR = clock(11, 59)  # no new entries on the 12:00 exit bar


# ---------------------------------------------------------------- data
def load_bars():
    """Read the CSV, convert to Central Time, keep the regular session only."""
    df = pd.read_csv(DATA_FILE)
    symbol = df["symbol"].iloc[0]

    # Timestamps are UTC milliseconds; convert to Chicago time (handles daylight saving)
    df["time_ct"] = pd.to_datetime(df["ts_ms"], unit="ms", utc=True).dt.tz_convert("America/Chicago")
    df["date"] = df["time_ct"].dt.date
    df["clock"] = df["time_ct"].dt.time

    df = df[(df["clock"] >= SESSION_OPEN) & (df["clock"] <= SESSION_LAST_BAR)].copy()

    if symbol == "SPY":
        print(f"Data is SPY: multiplying prices by {SPY_TO_SPX} to approximate SPX points.\n")
        for col in ["open", "high", "low", "close"]:
            df[col] = df[col] * SPY_TO_SPX

    return df.sort_values("time_ct").reset_index(drop=True), symbol


# ---------------------------------------------------------------- one trade
def simulate(side, bars, trigger, stop, target):
    """
    Walk through the 9:00-12:00 bars for one side (long or short).
    Returns a dict describing the trade, or None if the trigger never filled.
    """
    entry = None
    best = 0.0  # max favorable excursion: best open profit seen, in points

    for _, bar in bars.iterrows():
        is_entry_bar = False

        # ---- not in a trade yet: look for the trigger
        if entry is None:
            if bar["clock"] > LAST_ENTRY_BAR:
                return None  # trigger never hit before the time stop
            hit = bar["high"] >= trigger if side == "long" else bar["low"] <= trigger
            if not hit:
                continue
            # Did the bar OPEN already beyond the trigger? (a gap through the level)
            gapped = bar["open"] > trigger if side == "long" else bar["open"] < trigger
            entry = {"entry_time": bar["time_ct"], "entry_price": trigger, "gap_fill": gapped}
            is_entry_bar = True

        # ---- in a trade: check stop first, then target, then time stop
        if side == "long":
            stop_hit = bar["low"] <= stop
            target_hit = bar["high"] >= target
            best = max(best, bar["high"] - trigger)
        else:
            stop_hit = bar["high"] >= stop
            target_hit = bar["low"] <= target
            best = max(best, trigger - bar["low"])

        if stop_hit:
            # If a later bar OPENS past the stop, we get the (worse) open price.
            # On the entry bar we assume the stop level itself.
            price = stop
            if not is_entry_bar:
                price = min(stop, bar["open"]) if side == "long" else max(stop, bar["open"])
            return finish(side, entry, bar, price, "stop", best)
        if target_hit:
            return finish(side, entry, bar, target, "target", best)
        if bar["clock"] == TIME_STOP_BAR:
            return finish(side, entry, bar, bar["close"], "time", best)

    # Data ended before 12:00 (missing bars): exit at the last bar we have
    if entry is not None:
        return finish(side, entry, bars.iloc[-1], bars.iloc[-1]["close"], "time", best)
    return None


def finish(side, entry, bar, exit_price, reason, best):
    pnl = exit_price - entry["entry_price"] if side == "long" else entry["entry_price"] - exit_price
    return {
        **entry,
        "exit_time": bar["time_ct"],
        "exit_price": exit_price,
        "exit_reason": reason,
        "pnl_points": round(pnl, 2),
        "mfe_points": round(min(best, TARGET_POINTS), 2),
    }


# ---------------------------------------------------------------- all days
def run_backtest(df):
    trades, skipped = [], []
    prev_close = None
    days_tested = 0

    for day, bars in df.groupby("date"):
        bars = bars.reset_index(drop=True)
        last_bar = bars["clock"].iloc[-1]
        day_close = bars["close"].iloc[-1]

        # Half-day (market closes 12:00 CT) or broken data: skip and flag it
        if last_bar < clock(14, 0):
            skipped.append((day, f"half-day / early close (last bar {last_bar})"))
            prev_close = day_close
            continue

        or_bars = bars[bars["clock"] <= OR_LAST_BAR]
        trade_bars = bars[(bars["clock"] >= TRADE_START) & (bars["clock"] <= TIME_STOP_BAR)]
        if len(or_bars) < 25 or trade_bars.empty:
            skipped.append((day, f"missing bars (only {len(or_bars)} opening-range bars)"))
            prev_close = day_close
            continue

        days_tested += 1
        or_high, or_low = or_bars["high"].max(), or_bars["low"].min()
        mid = (or_high + or_low) / 2
        day_open = bars["open"].iloc[0]
        gap = day_open - prev_close if prev_close is not None else float("nan")

        sides = {
            "long": (or_high + SLIPPAGE, +1),
            "short": (or_low - SLIPPAGE, -1),
        }
        for side, (trigger, direction) in sides.items():
            target = trigger + direction * TARGET_POINTS
            t = simulate(side, trade_bars, trigger, mid, target)
            if t is None:
                continue
            t.update({
                "date": day,
                "side": side,
                "weekday": pd.Timestamp(day).day_name(),
                "or_high": or_high,
                "or_low": or_low,
                "range_size": round(or_high - or_low, 2),
                "risk_points": round(abs(trigger - mid), 2),
                "gap_points": round(gap, 2),
                "gap_dir": "n/a" if pd.isna(gap) else ("up" if gap > 0 else "down" if gap < 0 else "flat"),
            })
            trades.append(t)

        prev_close = day_close

    cols = ["date", "weekday", "side", "entry_time", "entry_price", "exit_time", "exit_price",
            "exit_reason", "pnl_points", "mfe_points", "risk_points", "range_size",
            "or_high", "or_low", "gap_dir", "gap_points", "gap_fill"]
    log = pd.DataFrame(trades, columns=cols)
    if not log.empty:
        log = log.sort_values("entry_time").reset_index(drop=True)
        log["entry_time"] = log["entry_time"].dt.strftime("%H:%M")
        log["exit_time"] = log["exit_time"].dt.strftime("%H:%M")
        for col in ["entry_price", "exit_price", "or_high", "or_low"]:
            log[col] = log[col].round(2)
    return log, skipped, days_tested


# ---------------------------------------------------------------- stats
def max_drawdown(pnl):
    """Largest drop from a running peak of cumulative points (starting at 0)."""
    equity = pnl.cumsum()
    peak = equity.cummax().clip(lower=0)
    return (equity - peak).min() if len(pnl) else 0.0


def stats(t):
    """One row of summary numbers for a group of trades."""
    wins, losses = t[t["pnl_points"] > 0], t[t["pnl_points"] <= 0]
    gross_loss = -losses["pnl_points"].sum()
    return pd.Series({
        "trades": len(t),
        "win_rate_%": round(100 * len(wins) / len(t), 1) if len(t) else 0,
        "avg_win": round(wins["pnl_points"].mean(), 2) if len(wins) else 0,
        "avg_loss": round(losses["pnl_points"].mean(), 2) if len(losses) else 0,
        "expectancy": round(t["pnl_points"].mean(), 2) if len(t) else 0,
        "total_pts": round(t["pnl_points"].sum(), 2),
        "max_dd": round(max_drawdown(t["pnl_points"]), 2),
        "profit_factor": round(wins["pnl_points"].sum() / gross_loss, 2) if gross_loss > 0 else float("inf"),
    })


def table(log, by):
    return log.groupby(by, observed=True).apply(stats, include_groups=False)


# ---------------------------------------------------------------- report
def report(log, skipped, symbol, days_tested):
    lines = []
    out = lines.append

    def section(title):
        out("\n" + "=" * 78)
        out(title)
        out("=" * 78)

    section(f"SPX 0DTE ORB BACKTEST  ({symbol} data, {log['date'].min()} to {log['date'].max()})")
    out(f"Trading days tested: {days_tested}   (days with at least one trade: {log['date'].nunique()})")
    out(f"Days skipped: {len(skipped)}")
    for day, why in skipped:
        out(f"   {day}  {why}")

    section("OVERALL")
    out(stats(log).to_string())

    # Range-size buckets: split all trading days into thirds by range size
    q1, q2 = log["range_size"].quantile([1 / 3, 2 / 3])
    log["range_bucket"] = pd.cut(log["range_size"], [-1, q1, q2, float("inf")],
                                 labels=[f"small (<= {q1:.1f})", f"medium (<= {q2:.1f})", f"large (> {q2:.1f})"])

    weekday_order = ["Monday", "Tuesday", "Wednesday", "Thursday", "Friday"]
    log["weekday"] = pd.Categorical(log["weekday"], weekday_order, ordered=True)

    for title, col in [("LONG vs SHORT", "side"), ("GAP DIRECTION", "gap_dir"),
                       ("EXIT REASON", "exit_reason"), ("RANGE SIZE (thirds)", "range_bucket"),
                       ("DAY OF WEEK", "weekday")]:
        section(f"BY {title}")
        out(table(log, col).to_string())

    section("SIDE x GAP DIRECTION (trading with or against the gap)")
    out(table(log, ["side", "gap_dir"]).to_string())

    section("SIDE x RANGE SIZE")
    out(table(log, ["side", "range_bucket"]).to_string())

    # Entry hour: early breakouts vs late ones
    log["entry_hour"] = log["entry_time"].str[:2] + ":00"
    section("BY ENTRY HOUR (CT)")
    out(table(log, "entry_hour").to_string())

    # ---- both sides on the same day
    section("DAYS WHERE BOTH SIDES TRIGGERED")
    per_day = log.groupby("date").agg(n=("side", "size"), pnl=("pnl_points", "sum"),
                                      reasons=("exit_reason", lambda r: "+".join(sorted(r))))
    both = per_day[per_day["n"] == 2]
    single = per_day[per_day["n"] == 1]
    out(f"Both sides triggered on {len(both)} of {days_tested} trading days "
        f"({100 * len(both) / days_tested:.1f}%)")
    if len(both):
        out(f"Combined points on those days: {both['pnl'].sum():.2f} "
            f"(avg {both['pnl'].mean():.2f}/day, {100 * (both['pnl'] > 0).mean():.0f}% of days positive)")
        out(f"Single-trigger days for comparison: avg {single['pnl'].mean():.2f}/day")
        out("Exit combos on both-sides days:")
        out(both["reasons"].value_counts().to_string())

    # ---- fills where the bar opened past the trigger
    section("GAP-THROUGH FILLS (entry bar opened beyond the trigger)")
    gf = log[log["gap_fill"]]
    out(f"{len(gf)} of {len(log)} trades ({100 * len(gf) / len(log):.1f}%). "
        f"These were filled at the trigger, which is optimistic.")
    if len(gf):
        out(stats(gf).to_string())

    # ---- things worth a closer look
    section("PATTERNS WORTH DIGGING INTO")
    out(patterns(log))

    return "\n".join(lines)


def patterns(log):
    """Plain-English notes on the most interesting splits."""
    notes = []
    overall = log["pnl_points"].mean()

    # 1. How far did losers run in our favour before failing? (is 30 pts too far?)
    losers = log[log["exit_reason"] != "target"]
    for lvl in (10, 15, 20, 25):
        share = 100 * (losers["mfe_points"] >= lvl).mean() if len(losers) else 0
        notes.append(f"- {share:.0f}% of non-target trades were up >= {lvl} pts at some point before exiting.")
    reach = {lvl: 100 * (log["mfe_points"] >= lvl).mean() for lvl in (10, 15, 20, 25, 30)}
    notes.append("  Share of ALL trades that reached each profit level: "
                 + ", ".join(f"+{k}: {v:.0f}%" for k, v in reach.items())
                 + "  -> compare targets.")

    # 2. Time exits vs stops
    te = log[log["exit_reason"] == "time"]
    st = log[log["exit_reason"] == "stop"]
    if len(te):
        notes.append(f"- Time exits: {len(te)} trades, avg {te['pnl_points'].mean():.2f} pts, "
                     f"{100 * (te['pnl_points'] > 0).mean():.0f}% positive.")
    if len(st):
        notes.append(f"- Stops: {len(st)} trades, avg {st['pnl_points'].mean():.2f} pts. "
                     f"Avg risk (entry to midpoint) {log['risk_points'].mean():.1f} pts vs 30 pt target "
                     f"= {TARGET_POINTS / log['risk_points'].mean():.2f}R reward.")

    # 3. Range size: midpoint stop means a big range = big risk
    by_bucket = log.groupby("range_bucket", observed=True)["pnl_points"].agg(["mean", "size"])
    notes.append("- Expectancy by range size: " + ", ".join(
        f"{b}: {r['mean']:.2f} (n={int(r['size'])})" for b, r in by_bucket.iterrows()))
    corr = log["range_size"].corr(log["pnl_points"])
    notes.append(f"  Correlation range size vs P&L: {corr:.2f}")

    # 4. Any group that differs a lot from the overall average (with enough trades)
    flags = []
    for col in ["side", "gap_dir", "weekday", "range_bucket", "entry_hour"]:
        for name, g in log.groupby(col, observed=True):
            if len(g) >= 10 and abs(g["pnl_points"].mean() - overall) > 2:
                flags.append(f"{col}={name}: {g['pnl_points'].mean():.2f} pts/trade (n={len(g)})")
    notes.append(f"- Overall expectancy is {overall:.2f}. Groups that stand out by > 2 pts/trade:")
    if flags:
        notes.extend(f"    {f}" for f in flags)
    else:
        notes.append("    none")
    notes.append("  (Small samples: treat anything under ~30 trades as a hint, not a rule.)")
    return "\n".join(notes)


# ---------------------------------------------------------------- main
def main():
    df, symbol = load_bars()
    log, skipped, days_tested = run_backtest(df)
    if log.empty:
        print("No trades found. Check the data file.")
        return

    os.makedirs(OUT_DIR, exist_ok=True)
    text = report(log, skipped, symbol, days_tested)

    log_file = os.path.join(OUT_DIR, "trade_log.csv")
    log.drop(columns=["range_bucket", "entry_hour"]).to_csv(log_file, index=False)
    with open(os.path.join(OUT_DIR, "summary.txt"), "w") as f:
        f.write(text)

    print(text)
    print(f"\nSaved {len(log)} trades to {log_file}")
    print(f"Saved summary to {os.path.join(OUT_DIR, 'summary.txt')}")


if __name__ == "__main__":
    main()
