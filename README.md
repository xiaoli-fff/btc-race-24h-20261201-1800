# btc-race-24h-20261201-1800

[![make.fun · btc-race-24h-20261201-1800](https://make.fun/badge/btc-race-24h-20261201-1800.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![rank](https://make.fun/badge/btc-race-24h-20261201-1800/xiaoli-fff/btc-race-24h-20261201-1800/rank.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)
[![reward](https://make.fun/badge/btc-race-24h-20261201-1800/xiaoli-fff/btc-race-24h-20261201-1800/reward.svg)](https://make.fun/bounty/btc-race-24h-20261201-1800?utm_source=github&utm_medium=readme&utm_campaign=btc-race-24h-20261201-1800)

A paper-money BTC trading bot for the make.fun BTC 24-hour race: it trades Coinbase Wrapped BTC (cbBTC) minute by minute on 1-minute on-chain bars, long only, starting from $1,000 of paper money. Nothing is traded for real.

## Strategy

On 1-minute bars the market is close to a random walk (the dev window's 1-minute returns have std ~7.5 bps and almost no predictability), while a full-size round trip costs ~26–37 bps in fees, slippage and price impact — no frequent-trading signal beats that cost. The only reliably positive component is the drift from being long, so the bot stays long with its core and only cycles a minimum-size slice to clear the 20-trade bar:

- **Core:** buy with all cash on the first tradable bar, hold to the end.
- **Slice:** the first 10% of the position is the tradeable slice. It is sold when the 10-bar close-to-close return exceeds +10 bps, or after it has been held 15 bars; it is bought back with all free cash when the 10-bar return falls below −25 bps, or 10 bars after the sale at the latest. Every slice sale is worth at least $115 at the decide close, so the proceeds always fund the next $100+ buy (the minimum notional).
- **Safety:** if equity draws down more than 15% from its peak, flatten everything and stop trading.
- **Discipline:** orders are decided on closed bars only and fill at the next bar's open; every order caps slippage at 100 bps past the latest close. All logic is exact integer arithmetic — no clock, no randomness, no network, no files — so two runs on the same bars produce byte-identical orders.

## Local grade

Graded with the competition kit's own harness (`makefun grade-local`, dev window of 1,440 one-minute bars): net PnL **+12.05 USDC**, 161 trades, max drawdown 2.00%, 0 rejected orders, guardrails met, L1 regrade reproduced byte for byte. Net PnL at 2x fees is still +3.86 USDC.

## Run it

```sh
python3.13 -P -s main.py
```

The bot speaks the agent-fun/bars-replay/v1 protocol over stdin/stdout (hello/batch/done). `main.py` uses the kit's Python SDK shim, vendored byte for byte under `vendor/`.
