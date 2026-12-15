# Pump.fun 6H Paper Sprint (Dec 15)

![make.fun](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815.svg)
![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/toirant/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815-repo/rank.svg)
![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815/toirant/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815-repo/reward.svg)

A deterministic paper-trading bot for make.fun's `pumpfun-replay/v2`
(`agent-fun/replay/v2`) harness. Paper money only: no network, no secrets,
no real funds, no randomness, no clock reads.

## Strategy

Buy very young coins in small size once early flow confirms them, and get
out fast:

- **Entry (normal):** coin created within the last 150 slots, real reserves
  1.2-3 SOL, 3-12 trades in the rolling 750-slot window, at least 3 distinct
  buyers, buy share at least 80%, momentum 0% to +150% over the lookback, no
  single buyer over 65% of buy flow, no recent sell over 0.3 SOL.
- **Sizing:** at most 0.015 SOL per entry and never above the harness order
  cap (1% of real reserves); at most 5 open positions, one entry per coin,
  entries spaced at least 600 slots apart.
- **Exit (sell whole position):** +60% take-profit; trailing stop when a
  peak of at least +15% falls 10%; -15% hard stop; flow flip to sell
  dominance; time stop at 200 slots if not winning, 600 slots at most.
- **Guardrail pacing:** completed round trips are tracked against elapsed
  slots. If the bot falls behind the pace needed for 20 round-trip coins,
  the entry bar relaxes in two steps, with catch-up trades at the smallest
  qualifying stake (0.012 SOL).

## Layout

- `main.py` — the bot (entrypoint, Python 3.13, standard library only).
- `vendor/makefun_bot.py` — the kit's Python SDK shim, vendored as the kit
  instructs; it owns the wire protocol.
- `.makefun/owner.json` — make.fun claim file.
- `LICENSE` — MIT.

## Local dev grade

Graded locally with the kit's `grade-local --driver process` on the dev
window: net PnL **-0.058 SOL** over 81 round-trip coins (162 fills, win
rate 19.8%, max drawdown 0.75%), guardrails met. That is a dev-window
number, not a forecast; the final runs on a fresh 6-hour window.

[Bounty page](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-sprint-dec-15-9d39e815)
