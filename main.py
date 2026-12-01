"""BTC 4h scalp-race bot: core-long + small slice cycling.

Speaks agent-fun/bars-replay/v1 over stdin/stdout (Python 3.13, stdlib only,
via the kit's vendored shim). All arithmetic is exact integer arithmetic on
the wire units, so two runs on the same bars produce byte-identical replies:
no clock, no randomness, no network, no files, no environment.

Why this shape: on 1-minute bars the market is close to a random walk (the
dev window's 1-minute returns have std ~7.5 bps and almost no predictability),
while a full-size round trip costs ~26-37 bps in fees, slippage and price
impact. No frequent-trading signal beats that cost. The only reliably
positive component is the drift from being long, so the bot stays long with
its core and only cycles a minimum-size slice to clear the 20-trade bar:

- Core: buy with all cash on the first tradable bar, hold to the end.
- Slice: the first 10% of the position is the tradeable slice. It is sold
  when the 10-bar close-to-close return exceeds +10 bps, or after it has
  been held 15 bars; it is bought back with all free cash when the 10-bar
  return falls below -25 bps, or 10 bars after the sale at the latest.
  Every slice sale is worth at least $115 at the decide close, so the
  proceeds always fund the next $100+ buy (the minimum notional).
- Safety: if equity draws down more than 15% from its peak, flatten
  everything and stop trading.
- Every order caps slippage at 100 bps past the latest close.
"""
import os
import sys
from dataclasses import dataclass

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

SYMBOL = "CBBTC"


@dataclass(frozen=True)
class StrategyConfig:
    """All tunable strategy parameters in one place (bps: 10000 = 100%)."""
    lookback_bars: int = 10       # bars for the close-to-close signal return
    dip_bps: int = 25             # buy the slice back when return < -25 bps
    rally_bps: int = 10           # sell the slice when return > +10 bps
    max_hold_bars: int = 15       # sell the slice after holding it this long
    rebuy_after_bars: int = 10    # buy the slice back at most this long after a sale
    slice_bps: int = 1000         # the slice is 10% of the position
    sell_floor_usdc: int = 115    # slice sales are never worth less than this
    min_notional_units: int = 100_000_000  # $100 in quote units (6 decimals)
    max_slippage_bps: int = 100
    flatten_dd_bps: int = 1500    # flatten all if equity is 15% below its peak


CONFIG = StrategyConfig()


def is_dip(close, ref, cfg=CONFIG):
    """True when the lookback return is below -dip_bps (exact integers: the
    comparison is cross-multiplied, never a truncated bps value, so a return
    of -25.0001 bps still counts as a dip and +10.0001 bps as a rally)."""
    return (close - ref) * 10000 < -cfg.dip_bps * ref


def is_rally(close, ref, cfg=CONFIG):
    """True when the lookback return is above +rally_bps (exact integers)."""
    return (close - ref) * 10000 > cfg.rally_bps * ref


def qty_for_usd(usd, close, qty_scale, price_scale, quote_scale):
    """Raw qty units worth `usd` USDC at price `close` (ceiling)."""
    num = usd * 1_000_000 * 10 ** (qty_scale + price_scale)
    den = close * 10 ** quote_scale
    return (num + den - 1) // den


class Bot:
    """One bot instance: closes history, position bookkeeping, decisions."""

    def __init__(self, cfg=CONFIG):
        self.cfg = cfg
        self.closes = []          # closes, oldest first, as ints (price units)
        self.qty_scale = 8
        self.price_scale = 5
        self.quote_scale = 6
        self.bought_core = False
        self.slice_qty = 0        # raw qty units currently held as the slice
        self.entry_bar = -1       # bar index where the slice was bought
        self.sold_bar = -1        # bar index where the slice was sold
        self.prev_qty = 0         # position qty seen on the previous batch
        self.peak_equity = 0      # peak equity in quote units
        self.stopped = False      # True after the drawdown flatten

    def bar_index(self):
        return len(self.closes) - 1

    def slice_held_bars(self):
        return self.bar_index() - self.entry_bar

    def slice_out_bars(self):
        return self.bar_index() - self.sold_bar

    def slice_should_sell(self, close, ref):
        """The slice goes out on a rally or when it has been held too long."""
        if is_rally(close, ref, self.cfg):
            return True
        return self.entry_bar >= 0 and self.slice_held_bars() >= self.cfg.max_hold_bars

    def slice_should_buy(self, close, ref):
        """The slice comes back on a dip or, at the latest, after a wait."""
        if is_dip(close, ref, self.cfg):
            return True
        return self.sold_bar >= 0 and self.slice_out_bars() >= self.cfg.rebuy_after_bars

    def drawdown_bps(self, equity):
        if self.peak_equity <= 0:
            return 0
        return (self.peak_equity - equity) * 10000 // self.peak_equity

    def on_hello(self, state):
        symbol = state.hello["symbols"][0]
        self.qty_scale = int(symbol["qty_scale"])
        self.price_scale = int(symbol["price_scale"])
        self.quote_scale = int(state.hello["capital"]["quote_scale"])
        self.peak_equity = state.equity

    def fold_fills(self, qty_now):
        """Fold in whatever filled since the last batch, from the position delta."""
        if qty_now > self.prev_qty:
            if not self.bought_core:
                self.bought_core = True
                self.slice_qty = qty_now * self.cfg.slice_bps // 10000
                self.entry_bar = self.bar_index()
            else:
                self.slice_qty = qty_now - self.prev_qty
                self.entry_bar = self.bar_index()
        elif qty_now < self.prev_qty:
            self.slice_qty = 0
            self.sold_bar = self.bar_index()
        self.prev_qty = qty_now

    def on_batch(self, state, batch):
        cfg = self.cfg
        for bar in batch["bars"]:
            if bar["symbol"] == SYMBOL:
                self.closes.append(int(bar["c"]))
        held = state.positions.get(SYMBOL)
        qty_now = held.qty if held is not None else 0
        close = state.close(SYMBOL)
        self.fold_fills(qty_now)
        if state.equity > self.peak_equity:
            self.peak_equity = state.equity

        orders = []
        if state.warming_up or self.stopped or close is None:
            return orders

        # Drawdown safety: flatten everything and stop trading.
        if qty_now > 0 and self.drawdown_bps(state.equity) > cfg.flatten_dd_bps:
            orders.append({"side": "sell", "symbol": SYMBOL, "qty": str(qty_now),
                           "max_slippage_bps": cfg.max_slippage_bps})
            self.stopped = True
            return orders

        # Core entry: first tradable bar, all cash.
        if not self.bought_core:
            if state.cash >= cfg.min_notional_units:
                orders.append({"side": "buy", "symbol": SYMBOL,
                               "notional_quote_units": str(state.cash),
                               "max_slippage_bps": cfg.max_slippage_bps})
            return orders

        # The slice is out and cash fell under the minimum notional (a freak
        # gap between decide and fill): sell $100 of the core to top cash up,
        # so the machine can buy the slice back on the next bar.
        if self.slice_qty <= 0 and state.cash < cfg.min_notional_units and qty_now > 0:
            top_qty = qty_for_usd(100, close, self.qty_scale, self.price_scale, self.quote_scale)
            if 0 < top_qty < qty_now:
                orders.append({"side": "sell", "symbol": SYMBOL, "qty": str(top_qty),
                               "max_slippage_bps": cfg.max_slippage_bps})
            return orders

        if len(self.closes) <= cfg.lookback_bars:
            return orders
        ref = self.closes[-cfg.lookback_bars - 1]

        if self.slice_qty <= 0:
            if self.slice_should_buy(close, ref) and state.cash >= cfg.min_notional_units:
                orders.append({"side": "buy", "symbol": SYMBOL,
                               "notional_quote_units": str(state.cash),
                               "max_slippage_bps": cfg.max_slippage_bps})
        elif self.slice_should_sell(close, ref):
            sell_qty = self.slice_qty
            floor_qty = qty_for_usd(cfg.sell_floor_usdc, close,
                                    self.qty_scale, self.price_scale, self.quote_scale)
            if floor_qty > sell_qty:
                sell_qty = floor_qty
            if sell_qty > qty_now:
                sell_qty = qty_now
            if sell_qty > 0:
                orders.append({"side": "sell", "symbol": SYMBOL, "qty": str(sell_qty),
                               "max_slippage_bps": cfg.max_slippage_bps})
        return orders


def main():
    bot = Bot()
    makefun_bars.run(bot.on_batch, on_hello=bot.on_hello)


main()
