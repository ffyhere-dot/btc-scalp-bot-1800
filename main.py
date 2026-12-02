# btc-scalp-bot: a 1-minute cbBTC scalp bot for make.fun btc-race-24h-20261201-1800.
#
# Strategy (long only, $1,000 paper USDC). Ported to Python from the
# TypeScript bot that raced the two earlier btc-race competitions, with one
# real change (see "What changed" below):
#   - Core: buy $600 of CBBTC in three $200 tranches: one on the first
#     tradable bar, one on each of the first two dip edges. There is no
#     time-based fallback, so if no dip edge occurs the later tranches never
#     fill. The core rides the slow drift of the window; the dev window's
#     drift is what clears the dev gate, so the core is deliberately boring.
#   - Tactical $100 slices (up to 6 at once), each a small mean-reversion /
#     momentum trade that also keeps the trade count above the race guardrail
#     (20 trades per 240 bars):
#       * dip: buy when the 5-bar return is <= -25 bps or the 15-bar return is
#         <= -30 bps (edge-triggered, so one slice per dip episode). Exit at
#         +140 bps, -40 bps, or after 90 bars. Sharp dips mean-revert over the
#         next hour on this pool, which is the only 1-minute edge that survives
#         the ~15 bps round-trip cost at $100 size.
#       * xA / xB: buy on an EMA(8)-over-EMA(21) or EMA(5)-over-EMA(15) cross up.
#         Exit at +120 bps, -50 bps, after 120 bars, or on the cross back.
#         These are frequent and slightly negative on their own; they exist to
#         keep the trade count up, and their loss is bounded by the small size.
#       * hold: buy when the 15-bar return is <= -40 bps (a hard dip) and hold
#         it to the end of the window (crash guard -200 bps). Deep dips recover
#         most strongly, so this slice is the PnL booster.
#       * pace: if the filled-trade count falls behind the 20-per-240-bars pace
#         by more than 1 trade, buy a fast slice when the close dips 5 bps below
#         EMA(5) and sell it on a 5 bps bounce above EMA(5) (or +20 / -15 bps,
#         or after 15 bars). This only fires in quiet windows, where the other
#         signals are silent, so it guards the 20-trade minimum.
#   - Every order caps slippage at 100 bps. All sizes are $100 (the minimum
#     notional), which keeps price impact near 1.6 bps a side on this pool.
#   - No wall clock, no randomness, no network, no files outside the repo:
#     every decision is a pure function of the bars seen so far, so two runs
#     on the same data produce the same orders.
#
# What changed vs the earlier 24h entry (btc-momentum-slices, TypeScript):
#   1. Rewritten in Python 3.13 against the kit's Python SDK shim
#      (vendor/makefun_bars.py) instead of the TypeScript one.
#   2. Slice take-profits raised so winners run longer in a trending window:
#      dip TP 120 -> 140 bps, cross-slice TP 100 -> 120 bps. On the new dev
#      window (2026-11-30 18:00 UTC -> 2026-12-01 18:00 UTC) this moved the
#      full-window net PnL from +$24.17 to +$24.77 at the same 97 trades and
#      the same 2.11% max drawdown, and the rolling 240-bar mean from +$3.03
#      to +$3.17. Longer TPs (160/140) scored higher on the dev window
#      (+$27.88) but collapsed the trade count to 21 — cash stranded in open
#      slices — so they were rejected: too close to the 20-trade floor.
#   3. MAX_SLICES 4 -> 6, headroom for concurrent slices (no measured effect
#      on the dev window; the cash balance, not the slot count, binds).
#
# The bot is written against the kit SDK (vendor/makefun_bars.py), which owns
# the wire protocol (agent-fun/bars-replay/v1).

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

SYMBOL = "CBBTC"
# Core position, bought in $200 tranches: one at the open, one on each of the
# first two dip edges. No time-based fallback: if no dip edge occurs the
# later tranches never fill.
CORE_TRANCHE_UNITS = 200_000_000  # $200 in micro-USDC
CORE_TRANCHES = 3
# One tactical slice, the minimum notional.
SLICE_UNITS = 100_000_000  # $100
# What a slice exit sells for: $100.10, not exactly $100. The harness
# rejects a sell whose value at the decision bar's close is under the $100
# minimum notional (below_min_notional), and the integer floor in qty_for
# makes an exact-$100 target land a hair under it (off by 1 qty unit in
# every case on the dev window). The extra $0.10 is a rounding cushion.
SLICE_SELL_UNITS = 100_100_000  # $100.10
MAX_SLICES = 6
MAX_SLIPPAGE_BPS = 100

# Dip slice: 5-bar / 15-bar return thresholds (bps), take-profit / stop-loss / timeout.
DIP5_BPS = 25
DIP15_BPS = 30
DIP_TP_BPS = 140
DIP_SL_BPS = 40
DIP_TIMEOUT_BARS = 90
# Cross slices: EMA spans, take-profit / stop-loss / timeout.
XA_FAST = 8
XA_SLOW = 21
XB_FAST = 5
XB_SLOW = 15
X_TP_BPS = 120
X_SL_BPS = 50
X_TIMEOUT_BARS = 120
# Hold slice: 15-bar dip that buys and holds to the end (crash guard only).
HOLD_DIP_BPS = 40
HOLD_SL_BPS = 200
# Pace guardrail: 20 trades per 240 bars, catch up when behind by more than this.
PACE_TARGET = 20
PACE_WINDOW = 240
PACE_SLACK = 1
# Pace slice: buy 5 bps below EMA(5), sell 5 bps above it (or TP/SL/timeout).
PACE_BAND_BPS = 5
PACE_TP_BPS = 20
PACE_SL_BPS = 15
PACE_TIMEOUT_BARS = 15


class Ema:
    """One EMA: the closes seen until it starts, then its value."""

    def __init__(self, span):
        self.span = span
        self.warm = []
        self.value = None

    def step(self, close):
        if self.value is not None:
            self.value += (2 / (self.span + 1)) * (close - self.value)
            return
        self.warm.append(close)
        if len(self.warm) == self.span:
            self.value = sum(self.warm) / self.span


class Slice:
    """One open tactical slice."""

    def __init__(self, kind, entry, i):
        self.kind = kind
        # Close (USDC, float) of the bar the slice was decided on.
        self.entry = entry
        # Batch index (absolute) the slice was decided on.
        self.i = i


closes = []
emas = {span: Ema(span) for span in (XA_FAST, XA_SLOW, XB_FAST, XB_SLOW)}
prev_gap = {}
prev_dip = False
core_bought = False
core_tranches = 0
pending_core_qty_before = None
slices = []
trades_sent = 0
start_seq = None


def cross(fast, slow):
    """Cross up / down of EMA(fast) over EMA(slow) on this bar; updates the stored gap."""
    f = emas[fast]
    s = emas[slow]
    if f.value is None or s.value is None:
        return False, False
    gap = f.value - s.value
    key = (fast, slow)
    prev = prev_gap.get(key)
    prev_gap[key] = gap
    up = prev is not None and gap > 0 and prev <= 0
    down = prev is not None and gap < 0 and prev >= 0
    return up, down


def qty_for(amount, close_raw):
    """Quantity of CBBTC worth `amount` quote units at `close_raw` (a u64 price string)."""
    return (amount * 10 ** 13) // (int(close_raw) * 10 ** 6)


def on_batch(state, batch):
    global prev_dip, core_bought, core_tranches, pending_core_qty_before
    global trades_sent, start_seq

    bar = next((b for b in batch["bars"] if b["symbol"] == SYMBOL), None)
    # Confirm the core buy filled (positions grew since the buy was decided).
    if pending_core_qty_before is not None:
        held = state.positions.get(SYMBOL)
        if held is not None and held.qty > pending_core_qty_before:
            core_bought = True
        pending_core_qty_before = None
    if start_seq is None:
        start_seq = batch["seq"]
    # A gap minute (no bar for CBBTC): nothing new to decide on.
    if bar is None:
        return []
    if state.warming_up:
        # Still feed the indicators from warm-up bars, but send no order.
        c = int(bar["c"]) / 1e5
        closes.append(c)
        for e in emas.values():
            e.step(c)
        return []
    c = int(bar["c"]) / 1e5
    closes.append(c)
    for e in emas.values():
        e.step(c)
    n = len(closes)
    i = batch["seq"]
    orders = []

    # Core: first $200 tranche on the first tradable bar.
    if not core_bought and pending_core_qty_before is None:
        amt = CORE_TRANCHE_UNITS if CORE_TRANCHE_UNITS < state.cash else state.cash
        if amt >= 100_000_000:
            held = state.positions.get(SYMBOL)
            pending_core_qty_before = 0 if held is None else held.qty
            orders.append({"side": "buy", "symbol": SYMBOL,
                           "notional_quote_units": amt,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            core_tranches += 1
            trades_sent += 1
        return orders

    # --- signals ---
    dip_on = False
    if n > 5 and (c / closes[n - 6] - 1) * 10000 <= -DIP5_BPS:
        dip_on = True
    if n > 15 and (c / closes[n - 16] - 1) * 10000 <= -DIP15_BPS:
        dip_on = True
    dip_edge = dip_on and not prev_dip
    prev_dip = dip_on
    cross_a_up, cross_a_down = cross(XA_FAST, XA_SLOW)
    cross_b_up, cross_b_down = cross(XB_FAST, XB_SLOW)
    ema5 = emas[XB_FAST]

    # --- exits (sells first) ---
    # sold_qty tracks what this reply already sold: each exit is capped at
    # the position still held after the earlier exits of the same reply, so
    # two slices exiting on one bar can never oversell the position (the
    # harness would reject the excess as insufficient_position).
    sold_qty = 0
    still_open = []
    for sl in slices:
        gain_bps = (c / sl.entry - 1) * 10000
        exit_it = False
        if sl.kind == "dip":
            if gain_bps >= DIP_TP_BPS or gain_bps <= -DIP_SL_BPS or i - sl.i >= DIP_TIMEOUT_BARS:
                exit_it = True
        elif sl.kind == "hold":
            if gain_bps <= -HOLD_SL_BPS:
                exit_it = True
        elif sl.kind == "pace":
            if (
                (ema5.value is not None and c >= ema5.value * (1 + PACE_BAND_BPS / 10000))
                or gain_bps >= PACE_TP_BPS
                or gain_bps <= -PACE_SL_BPS
                or i - sl.i >= PACE_TIMEOUT_BARS
            ):
                exit_it = True
        else:
            if gain_bps >= X_TP_BPS or gain_bps <= -X_SL_BPS or i - sl.i >= X_TIMEOUT_BARS:
                exit_it = True
            if sl.kind == "xA" and cross_a_down:
                exit_it = True
            if sl.kind == "xB" and cross_b_down:
                exit_it = True
        if exit_it:
            held = state.positions.get(SYMBOL)
            sell_qty = qty_for(SLICE_SELL_UNITS, bar["c"])
            if held is not None:
                remaining = held.qty - sold_qty
                if sell_qty > remaining:
                    sell_qty = remaining
            if sell_qty > 0:
                orders.append({"side": "sell", "symbol": SYMBOL,
                               "qty": sell_qty,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
                sold_qty += sell_qty
                trades_sent += 1
        else:
            still_open.append(sl)
    slices[:] = still_open

    # --- core tranches: $200 on a dip edge while tranches remain; no
    # time-based fallback, so if no dip edge occurs the later tranches never
    # fill. (j = bars since the window start.)
    j = i - (start_seq if start_seq is not None else 0) - state.warmup_bars
    tranche_amt = 0
    if core_bought and core_tranches < CORE_TRANCHES:
        if dip_edge:
            amt = CORE_TRANCHE_UNITS
            if state.cash >= amt:
                held = state.positions.get(SYMBOL)
                pending_core_qty_before = 0 if held is None else held.qty
                orders.append({"side": "buy", "symbol": SYMBOL,
                               "notional_quote_units": amt,
                               "max_slippage_bps": MAX_SLIPPAGE_BPS})
                core_tranches += 1
                trades_sent += 1
                tranche_amt = amt

    # --- entries (one slice per bar, by priority) ---
    if core_bought and len(slices) < MAX_SLICES and state.cash - tranche_amt >= SLICE_UNITS:
        # Pace: trades per 240-bar window, counted from the window's first batch.
        expected = ((j + 1) * PACE_TARGET) / PACE_WINDOW
        behind = trades_sent < expected - PACE_SLACK
        if dip_edge:
            orders.append({"side": "buy", "symbol": SYMBOL,
                           "notional_quote_units": SLICE_UNITS,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            slices.append(Slice("dip", c, i))
            trades_sent += 1
        elif cross_a_up:
            orders.append({"side": "buy", "symbol": SYMBOL,
                           "notional_quote_units": SLICE_UNITS,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            slices.append(Slice("xA", c, i))
            trades_sent += 1
        elif cross_b_up:
            orders.append({"side": "buy", "symbol": SYMBOL,
                           "notional_quote_units": SLICE_UNITS,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            slices.append(Slice("xB", c, i))
            trades_sent += 1
        elif n > 15 and (c / closes[n - 16] - 1) * 10000 <= -HOLD_DIP_BPS:
            orders.append({"side": "buy", "symbol": SYMBOL,
                           "notional_quote_units": SLICE_UNITS,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            slices.append(Slice("hold", c, i))
            trades_sent += 1
        elif behind and ema5.value is not None and c <= ema5.value * (1 - PACE_BAND_BPS / 10000):
            orders.append({"side": "buy", "symbol": SYMBOL,
                           "notional_quote_units": SLICE_UNITS,
                           "max_slippage_bps": MAX_SLIPPAGE_BPS})
            slices.append(Slice("pace", c, i))
            trades_sent += 1
    return orders


makefun_bars.run(on_batch)
