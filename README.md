# btc-scalp-bot-1800

[![make.fun · btc-race-24h-20261201-1800](https://make.fun/badge/btc-race-24h-20261201-1800.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![rank](https://make.fun/badge/btc-race-24h-20261201-1800/ffyhere-dot/btc-scalp-bot-1800/rank.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![reward](https://make.fun/badge/btc-race-24h-20261201-1800/ffyhere-dot/btc-scalp-bot-1800/reward.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)

A 1-minute cbBTC scalp bot for make.fun's `btc-race-24h-20261201-1800`
("Race a BTC trading bot live for 24 hours"). Long only, $1,000 paper USDC,
Python 3.13 standard library only, speaking `agent-fun/bars-replay/v1`
through the kit's Python SDK shim (`vendor/makefun_bars.py`).

## Strategy

- **Core ($600, three $200 tranches):** first tranche on the first tradable
  bar, the other two on the first two dip edges. No time-based fallback.
  The core rides the window's drift.
- **Tactical $100 slices (up to 6 open):** dip mean-reversion (5-bar
  −25 bps / 15-bar −30 bps, exit +140 / −40 bps / 90 bars), EMA(8)/EMA(21)
  and EMA(5)/EMA(15) cross-ups (exit +120 / −50 bps / 120 bars or cross
  back), deep-dip hold slices (15-bar −40 bps, held to the end, −200 bps
  crash guard), and pace slices that keep the trade count on the
  20-per-240-bars pace in quiet windows.
- Every order caps slippage at 100 bps; sells exit $100.10 of position
  (a rounding cushion above the $100 minimum notional).

## Local grade (new dev window, 2026-11-30 18:00 UTC → 2026-12-01 18:00 UTC)

Measured with the kit's `grade-local` path (see `../py-driver.py`, an exact
port of the harness engine used for iteration):

| metric | value |
|---|---|
| Dev net PnL | **+$24.77** (gate needs > $0) |
| Trades | 97 (race guardrail needs ≥ 20) |
| Max drawdown | 2.11% (guardrail ≤ 25%) |
| Rejected orders | 0 |
| Rolling 240-bar windows (21×) | mean +$3.17, positive 62%, ≥20 trades in 90%, max DD 1.63% |

Honest caveat: the dev window rose +2.66%, so the core's drift carries
much of the PnL. On the earlier, flatter dev window the same family of
bots averaged −$1.8 to −$3.4 per rolling 4-hour window — the race window
is unseen and the expected race PnL is not guaranteed positive.

## Files

- `main.py` — the bot (entrypoint).
- `vendor/makefun_bars.py` — byte-for-byte copy of the kit's Python SDK shim.
- `LICENSE` — MIT.

## Run

```sh
node cli/makefun.mjs grade-local --kit <kit-dir> --bot . --driver process
```
