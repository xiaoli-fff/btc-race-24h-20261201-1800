"""btc-race-24h-20261201-1800: buy CBBTC with all cash, hold the core, trade the first 10% slice.

Strategy (agent-fun/bars-replay/v1, Python 3.13 stdlib only, exact integer arithmetic):

- Buy with all cash on the first tradable bar and hold the core to the end.
- The first 10% of the position is the tradeable slice. Sell the slice when the
  10-bar close-to-close return exceeds +10 bps, or after it has been held 15 bars.
- Buy the slice back with min(free cash, the sold quantity valued at the latest
  close) when the 10-bar return falls below -25 bps, or 10 bars after the sale
  at the latest. Every slice sale is sized so its gross is at least the slice
  floor at the decide close, so the proceeds always fund the next $100+ buy.
- Safety: if equity draws down more than 15% from its peak, flatten everything
  and stop trading.

Orders are decided on closed bars only and fill at the next bar's open; every
order caps max_slippage_bps at 100 past the latest close. All bps comparisons
use exact integer cross-multiplication (never truncated floats). Deterministic:
no clock, randomness, network, files or environment.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"
MAX_SLIPPAGE_BPS = 100
BPS = 10_000

RALLY_BPS = 10          # sell the slice when the 10-bar return exceeds this
DIP_BPS = -25           # buy it back when the 10-bar return falls below this
LOOKBACK_BARS = 10      # close-to-close window, in bars
HOLD_BARS = 15          # sell the slice after it has been held this long
REBUY_BARS = 10         # buy it back at the latest this many bars after the sale
STOP_BPS = 1500         # flatten and stop when equity is down this much from peak
# Slice floor in quote units ($114.91): the $115 floor net of the ~8 bps
# round-trip cost allowance (4 bps fee + 2 bps slippage + ~2 bps impact), so a
# slice sale's gross is sized to fund the next $100+ buy after costs.
SLICE_FLOOR_QUOTE = 114_910_000


def qty_for_value(target_quote_units, price):
    """Smallest base quantity whose value at `price` is at least `target_quote_units`.

    value(qty, price) = qty * price * 10**6 // 10**13 (the shim's truncation), so
    the smallest such qty is the exact-integer ceiling of
    target * 10**13 / (price * 10**6).
    """
    return (target_quote_units * 10**13 + price * 10**6 - 1) // (price * 10**6)


def crossed(close, ref, bps, rising):
    """Whether the close-to-close return from `ref` to `close` crossed `bps`.

    Exact integer cross-multiplication, never a truncated float: the return is
    (close - ref) / ref, so it is above `bps` when
    (close - ref) * 10000 > bps * ref, and below `bps` (a dip, `bps` negative)
    when (close - ref) * 10000 < bps * ref. `rising` picks which side to test.
    """
    if rising:
        return (close - ref) * BPS > bps * ref
    return (close - ref) * BPS < bps * ref


class SliceTrader:
    """One symbol, one slice: the whole strategy's state."""

    def __init__(self):
        self.closes = []          # closes seen so far, oldest first
        self.bought = False       # the initial all-cash buy has been placed
        self.slice_out = False    # the slice is currently sold (awaiting buyback)
        self.slice_since = None   # seq the current slice was acquired (fill sighted)
        self.sale_seq = None      # seq the slice sale was sighted (fill)
        self.sold_qty = 0         # base quantity of the slice currently out
        self.peak = None          # highest equity seen, in quote units
        self.stopped = False      # the 15% stop fired; no more trading

    def on_batch(self, state, batch):
        if self.stopped or state.warming_up:
            return []
        close = state.close(SYMBOL)
        if close is None:
            return []
        self.closes.append(close)

        # Safety: flatten everything and stop on a >15% drawdown from peak.
        if self.peak is None or state.equity > self.peak:
            self.peak = state.equity
        if (self.peak - state.equity) * BPS > STOP_BPS * self.peak:
            self.stopped = True
            holding = state.positions.get(SYMBOL)
            if holding is not None and holding.qty > 0:
                return [{"side": "sell", "symbol": SYMBOL, "qty": holding.qty,
                         "max_slippage_bps": MAX_SLIPPAGE_BPS}]
            return []

        holding = state.positions.get(SYMBOL)
        qty = holding.qty if holding is not None else 0

        # First tradable bar: buy with all cash.
        if not self.bought:
            if state.cash > 0:
                self.bought = True
                self.slice_since = state.seq + 1
                return [{"side": "buy", "symbol": SYMBOL,
                         "notional_quote_units": state.cash,
                         "max_slippage_bps": MAX_SLIPPAGE_BPS}]
            return []

        if qty <= 0 or len(self.closes) < LOOKBACK_BARS + 1:
            return []

        ref = self.closes[-(LOOKBACK_BARS + 1)]
        if not self.slice_out:
            held = state.seq - self.slice_since if self.slice_since is not None else 0
            rally = crossed(close, ref, RALLY_BPS, True)
            if rally or held >= HOLD_BARS:
                q = max(qty // 10, qty_for_value(SLICE_FLOOR_QUOTE, close))
                if q > qty:
                    q = qty
                if q <= 0:
                    return []
                self.slice_out = True
                self.sold_qty = q
                self.sale_seq = state.seq + 1
                return [{"side": "sell", "symbol": SYMBOL, "qty": q,
                         "max_slippage_bps": MAX_SLIPPAGE_BPS}]
            return []

        since_sale = state.seq - self.sale_seq if self.sale_seq is not None else 0
        dip = crossed(close, ref, DIP_BPS, False)
        if dip or since_sale >= REBUY_BARS:
            if state.cash > 0:
                self.slice_out = False
                self.slice_since = state.seq + 1
                notional = min(state.cash, state.value(SYMBOL, self.sold_qty))
                return [{"side": "buy", "symbol": SYMBOL,
                         "notional_quote_units": notional,
                         "max_slippage_bps": MAX_SLIPPAGE_BPS}]
        return []


_TRADER = SliceTrader()


def on_batch(state, batch):
    return _TRADER.on_batch(state, batch)


makefun_bars.run(on_batch)
