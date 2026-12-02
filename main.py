# SPDX-License-Identifier: MIT
"""Tokenized-stock swing bot for make.fun stocks-race-24h-20261202-0400.

Strategy (long only, deterministic, integer arithmetic throughout, no clock,
no network, no randomness):

- Core: on the first tradable batch, buy the four xStocks (NVDAX, QQQX, SPYX,
  TSLAX) in equal 25%-of-equity slices and hold them. Stocks drift up on
  average and cash earns nothing, so the core stays invested.
- Staged profit-taking per position, measured against the position's average
  cost (fees included, as the harness reports it): sell 30% of the position
  when it is up 1.25%, sell another 30% of what is left when it is up 2.5%.
  Banking spikes is what beats buy-and-hold on a day that spikes and fades.
- Stop: sell the whole position when it is down 2.5% from its average cost.
  Deliberately wide: a 1.5% stop proved too tight in calibration — on the dev
  window NVDA dips about 1.6% under its cost basis early on, so a 1.5% stop
  sells it at the bottom and misses the +3.75% spike that follows (that
  variant grades at -$13.14 instead of +$10.44). The stop is catastrophe
  cover, not a routine exit.
- Dip rebuy: after a profit-taking sale (never after a stop), buy back a
  25%-of-equity slice when the price has fallen 0.5% below that sale's close.
- Trade-count floor: the race window requires at least 20 filled trades.
  If the filled-trade count is behind at bar 720 (12), 1080 (16) or 1320
  (22), rotate: sell 20% of the largest position, then buy the smallest
  position with the proceeds on the next bar, until the target is met.
  On a normal volatile day the floor never fires; on a dead-flat day it
  still gets the bot over the 20-trade bar for roughly $2 of churn.

Calibration on the published dev window (local simulator validated to the
cent against the kit harness on buy-and-hold and on this bot's own
grade-local run, then confirmed with grade-local): net PnL about +$10.44,
30 trades, max drawdown 0.80%. Neighbouring parameters (take-profit
1.0-1.5%, stop 2.0-4.0%, sell fraction 0.3-0.5) all land between +$9 and
+$10 with 20-31 trades, so the result is not a knife-edge fit; sub-windows
starting 4 hours in also clear +$11. A flat market still reaches 20 trades
via the floor, and a steady -1% downtrend keeps drawdown near 2%.
"""

import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bars

# Basis points: 10_000 bps = 100%.
TP1_BPS = 125      # first take-profit: +1.25% over average cost
TP2_BPS = 250      # second take-profit: +2.50% over average cost
STOP_BPS = 250     # stop-loss: -2.50% under average cost
SELL_FRAC_NUM = 3  # sell 30% of the position at each take-profit
SELL_FRAC_DEN = 10
REBUY_NUM = 995    # rebuy when close <= 99.5% of the last sale's close
REBUY_DEN = 1000
CORE_NUM = 1       # core / rebuy slice: 25% of equity
CORE_DEN = 4
ROT_FRAC_NUM = 1   # rotation sells 20% of the largest position
ROT_FRAC_DEN = 5
ROT_BUY_NUM = 1    # rotation buy: 20% of equity, capped by 90% of cash
ROT_BUY_DEN = 5
MAX_SLIPPAGE_BPS = 10_000  # wide open, like the kit baselines
MIN_ROT_BUY_QUOTE = 10_000_000  # $10: a rotation buy below this is skipped
# (scored-bar, minimum filled trades by then)
CHECKPOINTS = ((720, 12), (1080, 16), (1320, 22))

SYMBOLS = []
STATE = {}


def _init(state):
    global SYMBOLS
    SYMBOLS = [s["symbol"] for s in state.hello["symbols"]]
    for sym in SYMBOLS:
        STATE[sym] = {
            "tp1_done": False,
            "last_sale_close": None,  # raw close int at the last sale
            "last_sale_reason": None,  # "tp", "sl" or "rot"
        }
    STATE["core_bought"] = False
    STATE["filled_trades"] = 0
    STATE["pending_buy"] = None
    STATE["rotations_left"] = 0


def _buy(state, symbol, notional, cash_left):
    """A buy order dict, or None when it cannot be placed within the caps."""
    if state.close(symbol) is None:
        return None
    room = state.weight_room(symbol)
    amount = min(notional, room, cash_left)
    if amount < int(state.hello["fees"]["min_notional_quote_units"]):
        return None
    return {"side": "buy", "symbol": symbol,
            "notional_quote_units": amount,
            "max_slippage_bps": MAX_SLIPPAGE_BPS}


def _sell_qty(state, symbol, qty):
    """A sell order dict for qty raw units, or None when it is too small."""
    if qty <= 0:
        return None
    holding = state.positions.get(symbol)
    if holding is None or qty > holding.qty:
        return None
    value = state.value(symbol, qty)
    if value < int(state.hello["fees"]["min_notional_quote_units"]):
        return None
    return {"side": "sell", "symbol": symbol, "qty": qty,
            "max_slippage_bps": MAX_SLIPPAGE_BPS}


def on_batch(state, batch):
    # _init runs exactly once, on the first batch: the "core_bought" key only
    # exists after it, so membership (not a value test) is the guard.
    if "core_bought" not in STATE:
        _init(state)
    for fill in batch.get("fills", []):
        if fill.get("status") == "filled":
            STATE["filled_trades"] += 1
    if state.warming_up:
        return []
    orders = []
    cash_left = state.cash
    rel = state.seq - state.warmup_bars

    if not STATE["core_bought"]:
        for sym in SYMBOLS:
            order = _buy(state, sym, state.equity * CORE_NUM // CORE_DEN, cash_left)
            if order is not None:
                orders.append(order)
                cash_left -= order["notional_quote_units"]
        STATE["core_bought"] = True
        return orders

    # Finish a rotation started on the previous bar: buy the smallest
    # position with the proceeds of the rotation sell.
    if STATE["pending_buy"] is not None:
        sym = STATE["pending_buy"]
        STATE["pending_buy"] = None
        amount = min(state.equity * ROT_BUY_NUM // ROT_BUY_DEN,
                     state.cash * 9 // 10)
        if amount >= MIN_ROT_BUY_QUOTE:
            order = _buy(state, sym, amount, cash_left)
            if order is not None:
                orders.append(order)
                STATE[sym]["tp1_done"] = False
        return orders

    # Keep rotating while the trade-count floor says we are behind.
    if STATE["rotations_left"] > 0:
        weights = {}
        for sym in SYMBOLS:
            holding = state.positions.get(sym)
            weights[sym] = (state.value(sym, holding.qty) if holding is not None
                            else 0)
        big = max(SYMBOLS, key=lambda s: weights[s])
        small = min(SYMBOLS, key=lambda s: weights[s])
        holding = state.positions.get(big)
        if holding is not None and weights[big] * 20 > state.equity:
            qty = holding.qty * ROT_FRAC_NUM // ROT_FRAC_DEN
            order = _sell_qty(state, big, qty)
            if order is not None:
                orders.append(order)
                STATE[big]["last_sale_close"] = state.close(big)
                STATE[big]["last_sale_reason"] = "rot"
                STATE["pending_buy"] = small
                STATE["rotations_left"] -= 1
                return orders
        STATE["rotations_left"] = 0

    # Arm the rotation queue at the checkpoints when behind on trades.
    for bar, target in CHECKPOINTS:
        if rel == bar and STATE["filled_trades"] < target:
            need = target - STATE["filled_trades"]
            STATE["rotations_left"] = (need + 1) // 2

    for sym in SYMBOLS:
        close = state.close(sym)
        if close is None:
            continue
        holding = state.positions.get(sym)
        per = STATE[sym]
        if holding is not None and holding.qty > 0:
            value = state.value(sym, holding.qty)
            cost = holding.cost
            if cost <= 0:
                continue
            gain_bps = (value - cost) * 10_000 // cost
            if not per["tp1_done"] and gain_bps >= TP1_BPS:
                order = _sell_qty(state, sym,
                                  holding.qty * SELL_FRAC_NUM // SELL_FRAC_DEN)
                if order is not None:
                    orders.append(order)
                    per["last_sale_close"] = close
                    per["last_sale_reason"] = "tp"
                    per["tp1_done"] = True
            elif per["tp1_done"] and gain_bps >= TP2_BPS:
                order = _sell_qty(state, sym,
                                  holding.qty * SELL_FRAC_NUM // SELL_FRAC_DEN)
                if order is not None:
                    orders.append(order)
                    per["last_sale_close"] = close
                    per["last_sale_reason"] = "tp"
            elif gain_bps <= -STOP_BPS:
                order = _sell_qty(state, sym, holding.qty)
                if order is not None:
                    orders.append(order)
                    per["last_sale_close"] = close
                    per["last_sale_reason"] = "sl"
                    per["tp1_done"] = False
        else:
            last = per["last_sale_close"]
            if (last is not None and per["last_sale_reason"] != "sl"
                    and close * REBUY_DEN <= last * REBUY_NUM):
                order = _buy(state, sym,
                             state.equity * CORE_NUM // CORE_DEN, cash_left)
                if order is not None:
                    orders.append(order)
                    cash_left -= order["notional_quote_units"]
                    per["tp1_done"] = False
    return orders


makefun_bars.run(on_batch)
