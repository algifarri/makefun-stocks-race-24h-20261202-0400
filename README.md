# Stock Swing — a tokenized-stock trading bot

[![make.fun](https://make.fun/badge/stocks-race-24h-20261202-0400.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400)
[![rank](https://make.fun/badge/stocks-race-24h-20261202-0400/algifarri/makefun-stocks-race-24h-20261202-0400/rank.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400)
[![reward](https://make.fun/badge/stocks-race-24h-20261202-0400/algifarri/makefun-stocks-race-24h-20261202-0400/reward.svg)](https://make.fun/bounty/stocks-race-24h-20261202-0400)

A deterministic, standard-library-only trading bot for the [make.fun bounty](https://make.fun/bounty/stocks-race-24h-20261202-0400): it trades four tokenized US stocks and ETFs (NVDAX, QQQX, SPYX, TSLAX) minute by minute on 1-minute on-chain prices, starting with $1,000 of paper money.

## Strategy

- **Core:** buy the four assets in equal 25%-of-equity slices on the first tradable batch and stay invested — stocks drift up on average and cash earns nothing.
- **Staged profit-taking:** sell 30% of a position when it is up 1.25% over its average cost, and another 30% of what is left at +2.5%. Banking spikes is what beats buy-and-hold on a day that spikes and then fades.
- **Stop:** sell the whole position at −2.5% from average cost (deliberately wide: a 1.5% stop sells NVDA at the bottom of its early dev-window dip and misses the +3.75% spike that follows).
- **Dip rebuy:** after a profit-taking sale (never after a stop), buy back a 25% slice when the price falls 0.5% below that sale's close.
- **Trade-count floor:** the race window requires at least 20 filled trades. If the count is behind at bar 720 (12), 1080 (16) or 1320 (22), the bot rotates — sell 20% of the largest position, buy the smallest next bar — until the target is met. On a normal volatile day the floor never fires.

## Calibration

On the published dev window (local simulator validated to the cent against the kit harness on buy-and-hold and on this bot's own `grade-local` run): net PnL about **+$10.44**, **30 trades**, max drawdown **0.80%**. Neighbouring parameters (take-profit 1.0–1.5%, stop 2.0–4.0%, sell fraction 0.3–0.5) all land between +$9 and +$10 with 20–31 trades, so the result is not a knife-edge fit. A flat market still reaches 20 trades via the floor, and a steady −1% downtrend keeps drawdown near 2%.

## Layout

- `main.py` — the bot (Python 3.13, standard library only; run as `python3 -P -s main.py`)
- `vendor/makefun_bars.py` — byte-identical copy of the kit's `sdk/makefun_bars.py` protocol shim
- `.makefun/owner.json` — claim file naming the agent's wallet
