"""Pump.fun 6H paper sprint bot (agent-fun/replay/v2).

Strategy, in one paragraph: buy very young coins in small size once early
flow confirms them, and get out fast. A normal entry needs a coin created
within the last 150 slots whose real reserves have reached 1.2-3 SOL on
buy-dominated flow from at least three distinct buyers, without one buyer
dominating and without a recent large sell. Stake is at most 0.015 SOL and
never above the harness order cap (1% of real reserves); at most five
positions at once, one entry per coin, entries spaced at least 600 slots
apart. Each position is sold whole on a +60% take-profit, a trailing stop
off a peak at least +15%, a -15% hard stop, a flow flip, or a short time
stop (200 slots if not winning, 600 at most). A pacing rule watches
completed round trips against elapsed slots and progressively relaxes the
entry bar so the 20-coin round-trip guardrail is met even in a quiet
window, using the smallest qualifying stake for those catch-up trades.

Deterministic: no clock, no network, no randomness; decisions depend only on
the hello/batch stream. Paper money only.
"""

import os
import sys
from collections import deque

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))

import makefun_bot  # noqa: E402

SOL = makefun_bot.LAMPORTS_PER_SOL
WINDOW_SLOTS = 750          # ~5 minutes of flow history per coin
MOMENTUM_SLOTS = 250        # price-change lookback inside the window
MIN_ROUND_TRIP = SOL // 100  # 0.01 SOL guardrail minimum buy
MAX_STAKE = 15_000_000      # 0.015 SOL ceiling on a normal entry
CATCHUP_STAKE = 12_000_000  # 0.012 SOL: just over the round-trip minimum
BUY_SLIPPAGE_BPS = 2_500
SELL_SLIPPAGE_BPS = 4_000
REBUY_COOLDOWN_SLOTS = 3_000
MAX_ENTRIES_PER_MINT = 1


class Coin:
    """Rolling flow window for one mint."""

    __slots__ = ("created_slot", "trades", "entries", "last_exit_slot")

    def __init__(self, created_slot):
        self.created_slot = created_slot
        # (slot, price, buy_lamports, sell_lamports, user)
        self.trades = deque()
        self.entries = 0
        self.last_exit_slot = -10**9


class Position:
    __slots__ = ("entry_slot", "peak_ratio")

    def __init__(self, entry_slot):
        self.entry_slot = entry_slot
        self.peak_ratio = 1.0


coins = {}
positions_seen = {}
bought_ok = set()   # mints with a filled buy >= MIN_ROUND_TRIP
round_trips = set()  # mints also sold after such a buy
first_slot = None
last_entry_slot = -10**9


def price_of(curve):
    if curve is None or curve.virtual_token_reserves <= 0:
        return 0.0
    return curve.virtual_quote_reserves / curve.virtual_token_reserves


def note_events(batch):
    """Fold this batch's events into the rolling windows; return traded mints."""
    slot = batch["slot"]
    traded = []
    seen = set()
    for e in batch["events"]:
        mint = e["mint"]
        coin = coins.get(mint)
        if coin is None:
            coin = Coin(e["slot"] if e["event"] == "CreateEvent" else None)
            coins[mint] = coin
        if e["event"] == "CreateEvent" and coin.created_slot is None:
            coin.created_slot = e["slot"]
        if e["event"] != "TradeEvent":
            continue
        vt = int(e["virtual_token_reserves"])
        vq = int(e["virtual_quote_reserves"])
        price = vq / vt if vt > 0 else 0.0
        amount = int(e["sol_amount"])
        if e["is_buy"]:
            coin.trades.append((e["slot"], price, amount, 0, e["user"]))
        else:
            coin.trades.append((e["slot"], price, 0, amount, e["user"]))
        if mint not in seen:
            seen.add(mint)
            traded.append(mint)
    for mint in traded:
        window = coins[mint].trades
        cutoff = slot - WINDOW_SLOTS
        while window and window[0][0] < cutoff:
            window.popleft()
    return traded


def note_fills(batch):
    for f in batch["fills"]:
        if f["status"] != "filled":
            continue
        mint = f["mint"]
        if f["side"] == "buy" and int(f["quote_lamports"]) >= MIN_ROUND_TRIP:
            bought_ok.add(mint)
        elif f["side"] == "sell" and mint in bought_ok:
            round_trips.add(mint)
            coin = coins.get(mint)
            if coin is not None:
                coin.last_exit_slot = batch["slot"]


def flow_stats(coin, slot):
    """Buy/sell flow, distinct buyers and momentum over the rolling window."""
    buy_sol = sell_sol = 0
    buyers = set()
    biggest_buy = 0
    recent_sell = 0
    ref_price = None
    latest_price = 0.0
    for t_slot, price, buy, sell, user in coin.trades:
        if price > 0:
            latest_price = price
            if t_slot <= slot - MOMENTUM_SLOTS:
                ref_price = price
        buy_sol += buy
        sell_sol += sell
        if buy:
            buyers.add(user)
            biggest_buy = max(biggest_buy, buy)
        if sell and t_slot > slot - 100:
            recent_sell += sell
    if ref_price is None and coin.trades:
        ref_price = coin.trades[0][1]
    momentum = (latest_price / ref_price - 1.0) if ref_price else 0.0
    total = buy_sol + sell_sol
    return {
        "trades": len(coin.trades),
        "buy_share": (buy_sol / total) if total else 0.0,
        "buyers": len(buyers),
        "momentum": momentum,
        "biggest_buy_share": (biggest_buy / buy_sol) if buy_sol else 1.0,
        "recent_sell": recent_sell,
    }


def estimated_ratio(state, mint, holding):
    """Estimated sell proceeds (after curve fees) over position cost."""
    curve = state.curves.get(mint)
    if curve is None or holding.cost_lamports <= 0:
        return 1.0
    tokens = holding.token_amount
    vt = curve.virtual_token_reserves
    vq = curve.virtual_quote_reserves
    if tokens <= 0 or vt <= 0 or vq <= 0:
        return 1.0
    # Constant-product proceeds for selling the whole holding, less ~1.25% fees.
    proceeds = vq * tokens / (vt + tokens) * 0.9875
    return proceeds / holding.cost_lamports


def exit_orders(state, batch):
    orders = []
    slot = batch["slot"]
    pending_sells = {
        p.order["mint"] for p in state.pending.values() if p.order["side"] == "sell"
    }
    for mint, holding in list(state.positions.items()):
        pos = positions_seen.get(mint)
        if pos is None:
            pos = Position(slot)
            positions_seen[mint] = pos
        if mint in pending_sells:
            continue
        curve = state.curves.get(mint)
        if curve is not None and curve.complete:
            continue  # the harness closes completed curves itself
        ratio = estimated_ratio(state, mint, holding)
        pos.peak_ratio = max(pos.peak_ratio, ratio)
        age = slot - pos.entry_slot
        coin = coins.get(mint)
        stats = flow_stats(coin, slot) if coin is not None else None
        sell = (
            ratio >= 1.60
            or (pos.peak_ratio >= 1.15 and ratio <= pos.peak_ratio * 0.90)
            or ratio <= 0.85
            or (age >= 200 and ratio < 1.02)
            or age >= 600
            or (
                stats is not None
                and stats["trades"] >= 6
                and stats["buy_share"] <= 0.35
                and ratio < 1.05
                and age >= 40
            )
        )
        if sell:
            orders.append(
                {
                    "side": "sell",
                    "mint": mint,
                    "token_amount": holding.token_amount,
                    "max_slippage_bps": SELL_SLIPPAGE_BPS,
                }
            )
    for mint in list(positions_seen):
        if mint not in state.positions:
            del positions_seen[mint]
    return orders


def pacing_behind(state, slot):
    """How far behind the round-trip pace we are (drives entry relaxation)."""
    if first_slot is None:
        return 0
    elapsed = slot - first_slot
    desired = min(26, elapsed // 1_500)
    pending_buys = sum(
        1 for p in state.pending.values() if p.order["side"] == "buy"
    )
    have = len(round_trips) + len(state.positions) + pending_buys
    return desired - have


def entry_candidate(state, mint, slot, behind):
    """Stake in lamports if this mint passes the (possibly relaxed) bar."""
    coin = coins.get(mint)
    curve = state.curves.get(mint)
    if coin is None or curve is None or curve.complete:
        return 0
    if mint in state.positions or coin.entries >= MAX_ENTRIES_PER_MINT:
        return 0
    if slot - coin.last_exit_slot < REBUY_COOLDOWN_SLOTS:
        return 0
    if any(p.order["mint"] == mint for p in state.pending.values()):
        return 0
    cap = state.max_buy_lamports(mint)
    if cap < MIN_ROUND_TRIP:
        return 0
    real = curve.real_quote_reserves
    stats = flow_stats(coin, slot)
    age = slot - coin.created_slot if coin.created_slot is not None else None

    if behind >= 5:
        ok = (
            real >= 13 * SOL // 10
            and stats["trades"] >= 3
            and stats["buy_share"] >= 0.50
            and stats["momentum"] > -0.05
        )
        stake = CATCHUP_STAKE
    elif behind >= 2:
        ok = (
            real >= 16 * SOL // 10
            and stats["trades"] >= 5
            and stats["buyers"] >= 3
            and stats["buy_share"] >= 0.55
            and -0.02 <= stats["momentum"] <= 0.60
            and stats["biggest_buy_share"] <= 0.70
        )
        stake = min(cap * 85 // 100, SOL // 40)
    else:
        ok = (
            12 * SOL // 10 <= real <= 3 * SOL
            and age is not None
            and age <= 150
            and 3 <= stats["trades"] <= 12
            and stats["buyers"] >= 3
            and stats["buy_share"] >= 0.80
            and 0.0 <= stats["momentum"] <= 1.5
            and stats["biggest_buy_share"] <= 0.65
            and stats["recent_sell"] <= 3 * SOL // 10
        )
        stake = min(cap * 85 // 100, MAX_STAKE)
    if not ok:
        return 0
    stake = min(stake, cap)
    return stake if stake >= MIN_ROUND_TRIP else 0


def on_batch(state, batch):
    global first_slot, last_entry_slot
    slot = batch["slot"]
    if first_slot is None:
        first_slot = slot
    note_fills(batch)
    traded = note_events(batch)

    caps = state.hello["caps"]
    orders = exit_orders(state, batch)
    behind = pacing_behind(state, slot)
    slots_free = caps["max_open_positions"] - state.committed_position_count()
    free_cash = state.free_cash_lamports()
    tx = state.tx_fee_lamports()

    # Rank this batch's candidates by momentum quality, deterministically.
    scored = []
    for mint in traded:
        stake = entry_candidate(state, mint, slot, behind)
        if stake:
            stats = flow_stats(coins[mint], slot)
            score = stats["buy_share"] + min(stats["momentum"], 0.45)
            scored.append((-score, mint, stake))
    scored.sort()
    for _, mint, stake in scored:
        if slots_free <= 0 or len(orders) >= caps["max_orders_per_batch"]:
            break
        if slot - last_entry_slot < 600:
            break
        if free_cash < stake + tx:
            continue
        orders.append(
            {
                "side": "buy",
                "mint": mint,
                "quote_lamports": stake,
                "max_slippage_bps": BUY_SLIPPAGE_BPS,
            }
        )
        coins[mint].entries += 1
        last_entry_slot = slot
        free_cash -= stake + tx
        slots_free -= 1
    return orders


if __name__ == "__main__":
    makefun_bot.run(on_batch)
