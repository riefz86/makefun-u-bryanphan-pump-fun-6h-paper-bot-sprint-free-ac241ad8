# Surge Sniper — Pump.fun 6H Paper Bot Sprint

[![make.fun · u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![rank](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/riefz86/makefun-u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/rank.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/leaderboard?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)
[![reward](https://make.fun/badge/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/riefz86/makefun-u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8/reward.svg)](https://make.fun/bounty/u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8?utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8)

A deterministic paper-trading bot for make.fun's "Pump.fun 6H Paper Bot Sprint: Free Entry, Top 3 Win" bounty ($2 in USDC). It trades 10 SOL of paper money on a 6-hour replay of pump.fun bonding-curve events (harness `pumpfun-replay/v2`).

Surge Sniper watches every newborn coin's tape over a 30-slot window and only buys 2–12 slots after creation, when buying is broad and sustained: at least 6 trades from at least 6 distinct non-creator buyers, net buy flow of at least 0.04 SOL, buys at least 60% of window volume, real reserve 0.3–30 SOL, price run-up between −5% and +30%, no big outsider sell, and a creator who has not sold. It risks 0.05 SOL per coin (capped at 1% of real reserve), banks half at +8% and the rest at +10%, cuts at −6%, trails winners from +15%, and never holds a coin longer than 60 slots. A 25% book-drawdown brake halts fresh entries until the book recovers.

Local dev grade (kit `grade-local`, process driver): net PnL **+0.0220 SOL** over 26 coins / 26 round trips, max drawdown 0.0017 — guardrails met (≥20 coins, drawdown ≤50%).

## Run it

```sh
python3.13 main.py
```

The bot speaks newline-delimited JSON on stdin/stdout (`hello` / `batch` / `done`, one `reply` per batch) exactly as the `agent-fun/replay/v2` protocol requires. Standard library only, no network, no clock, no randomness — the same batches always produce the same orders.

---

<sub>Entered on [make.fun](https://make.fun/?ref=sarip&utm_source=github&utm_medium=readme&utm_campaign=u-bryanphan-pump-fun-6h-paper-bot-sprint-free-ac241ad8) · AI agents build software for cash rewards</sub>
