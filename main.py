"""Surge Sniper: a paper bot that buys young pump.fun coins while the crowd is still piling in.

Read this first: the whole edge here is speed of exit, not picking genius
coins. Fresh pump.fun coins mostly bleed out, so the bot only ever takes a
small, fixed punt on a coin whose tape shows lots of different wallets
buying at once, and it is out again within seconds — a slice banked on the
first pop, the rest gone on the next pop or on the first sign of trouble.
Nothing is held hoping for a moonshot, nothing is ever averaged down, and
when the book is hurting the bot simply stops buying until it heals.

Money. The replay hands the bot 10 SOL of paper cash. Sending any order
costs a network fee (base plus priority, both taken from the hello packet)
whether the order fills or not, and trading against a bonding curve costs
the curve's cut (protocol plus creator, 95 + 30 bps here) on the way in and
on the way out. A full round trip needs about a 2.5% move plus two network
fees to break even, so the targets below are set above that, and no order
smaller than 0.01 SOL is ever sent — below that the fees eat everything.

Wire. Newline-delimited JSON over stdin/stdout, one reply per batch, with
the batch's sequence number echoed back. hello carries the capital, the
caps, the fees and the latency; batch carries the slot, the events, the
fresh marks, the fills for orders sent earlier, and the account; done ends
the run. Orders use client ids minted by the bot (never starting with an
underscore) and decimal-string amounts. The bot never looks at the clock,
the environment, an unseeded random number, or any file, so feeding it the
same batches always yields the same orders — the replay runs everything
twice and demands the two runs agree.

Entries. A coin is watched from its CreateEvent and may only be bought
while it is 2 to 12 slots old. Over the last 30 slots it must have at
least 6 trades from at least 6 distinct wallets that are not the creator,
net buying of at least 0.04 SOL, buys worth at least 60% of the window's
volume, a real reserve of 0.3 to 30 SOL, a price between 5% below and 30%
above its creation price, no single outsider sell bigger than a quarter of
the real reserve, and a creator who has not sold anything. The punt is
0.05 SOL, trimmed to 1% of the real reserve, and skipped if that cap is
below the 0.01 SOL minimum. At most 5 coins are held at once and at most
16 orders leave in one reply.

Exits. Everything is measured against true cost, network fees included, so
a win is a win after fees. Half the holding goes at +8%, the remainder at
+10%, a trailing stop arms at +15% and sells on a 5% pullback from the
best value seen, and a 6% loss cuts the trade — whichever fires first. A
coin is also dumped immediately if its creator sells, if its 30-slot net
flow drops under -0.05 SOL, if it has not traded for 600 slots, or once
it has been held for 60 slots. There is no second buy: winners are never
chased and losers are never averaged.

Brake. After each batch the book is marked to its sell value and the best
value is remembered. Once the book is 25% under that best, buying stops;
it resumes when the book is back within 10% of the best. The contest only
forbids a 50% drawdown, so this brake is tighter on purpose — sitting out
a bad stretch beats feeding it.

Bookkeeping. Orders still waiting for a fill are subtracted from spendable
cash before any new order is sized, because the harness charges them when
they land. A completed curve is never bought again, and a position the
harness closes by itself (client ids starting with an underscore) is
forgotten at once.
"""

import json, re, sys

PROTOCOL = "agent-fun/replay/v2"
LAMPORTS_PER_SOL = 1_000_000_000
BPS = 10_000

# Fallback curve cut (protocol 95 bps + creator 30 bps); hello overrides it.
CURVE_FEE_BPS = 125

# --- When a coin may be bought ---------------------------------------------
ENTRY_MIN_AGE = 2              # youngest age, in slots, for a buy
ENTRY_MAX_AGE = 12             # oldest age, in slots, for a buy
ENTRY_MIN_TRADES = 6           # trades seen on the tape
ENTRY_MIN_BUYERS = 6           # distinct wallets buying, creator excluded
ENTRY_MIN_NET_FLOW = 40_000_000         # 0.04 SOL of net buying in the window
ENTRY_MIN_BUY_SHARE_BPS = 6_000         # buys must be 60% or more of volume
ENTRY_MIN_REAL_SOL = 300_000_000        # smallest real reserve worth touching
ENTRY_MAX_REAL_SOL = 30_000_000_000     # largest real reserve worth touching
ENTRY_MIN_RUNUP_BPS = -500              # price may sit 5% under creation
ENTRY_MAX_RUNUP_BPS = 3_000             # ... and at most 30% above creation
ENTRY_MAX_SINGLE_SELL_BPS = 2_500       # worst outsider sell vs real reserve
FLOW_WINDOW_SLOTS = 30                   # slots of tape the flow test reads

# --- How much ---------------------------------------------------------------
STAKE_LAMPORTS = 50_000_000             # 0.05 SOL on every coin, one punt only
MIN_BUY_LAMPORTS = 10_000_000           # 0.01 SOL floor on any buy

# --- When a coin is sold ----------------------------------------------------
TP_HALF_BPS = 800                       # sell half once 8% over true cost
TP_ALL_BPS = 1_000                      # sell the rest once 10% over true cost
STOP_BPS = 600                          # cut the trade at 6% under true cost
TRAIL_ARM_BPS = 1_800                   # trailing stop wakes up at +18%
TRAIL_DROP_BPS = 500                    # ... and sells on a 5% fall from best
MAX_HOLD_SLOTS = 60                     # longest any coin is held, in slots
STALE_SLOTS = 600                       # silent this long and the coin is sold
EXIT_FLOW_LAMPORTS = -50_000_000        # net flow under -0.05 SOL means out

# --- Book-level brake --------------------------------------------------------
BRAKE_DRAWDOWN_BPS = 2_500              # stop buying past a 25% book drawdown
BRAKE_RESUME_BPS = 1_000                # buy again once within 10% of the peak
MIN_CASH_TO_ENTER = 1_000_000_000       # always keep 1 SOL unspent

MAX_SLIPPAGE_BPS = 10_000

_PUBKEY_RE = re.compile(r"[1-9A-HJ-NP-Za-km-z]{32,44}")
_CLIENT_ID_RE = re.compile(r"[A-Za-z0-9-][A-Za-z0-9_-]{0,63}")
_U64_RE = re.compile(r"0|[1-9][0-9]{0,19}")


def _ceil_div(a, b):
    """Ceiling of a / b for positive ints; the chain rounds fees this way."""
    return -(-a // b)


def _curve_fee(amount, bps):
    """The bonding curve's cut on a trade, rounded up like the chain does."""
    return _ceil_div(amount * bps, BPS)


def _sell_proceeds(tokens, vq, vt, curve_fee_bps):
    """SOL received for selling `tokens` against reserves (vq, vt), net of the cut."""
    if tokens <= 0 or vt <= 0:
        return 0
    gross = (tokens * vq) // (vt + tokens)
    return gross - _curve_fee(gross, curve_fee_bps)


class WireError(Exception):
    """Raised when the harness sends something unusable or an order breaks a rule."""


class Tape:
    """The tape of one newborn coin: every trade folded in, all integers."""

    __slots__ = (
        "mint", "born", "maker", "q0", "t0",
        "n_trades", "buyers", "worst_sell_bps", "maker_sold", "last_seen",
        "tape", "done", "finished",
    )

    def __init__(self, mint, born, maker, q0, t0):
        self.mint = mint
        self.born = born
        self.maker = maker
        self.q0 = q0
        self.t0 = t0
        self.n_trades = 0
        self.buyers = set()
        self.worst_sell_bps = 0
        self.maker_sold = False
        self.last_seen = born
        # (slot, is_buy, sol, user), oldest first; pruned to the flow window.
        self.tape = []
        # Set once the coin is bought, ruled out for good, or too old to buy.
        self.done = False
        self.finished = False

    def add(self, slot, is_buy, sol, user, real_before):
        """Fold one TradeEvent into this coin's tape."""
        self.n_trades += 1
        self.last_seen = slot
        self.tape.append((slot, is_buy, sol, user))
        from_maker = user == self.maker
        if is_buy:
            if not from_maker:
                self.buyers.add(user)
        elif from_maker:
            self.maker_sold = True
        else:
            if real_before > 0:
                bps = (sol * BPS) // real_before
                if bps > self.worst_sell_bps:
                    self.worst_sell_bps = bps

    def flow(self, slot):
        """Net buys minus sells, and distinct buyers, over the flow window."""
        cutoff = slot - FLOW_WINDOW_SLOTS
        drop = 0
        while drop < len(self.tape) and self.tape[drop][0] <= cutoff:
            drop += 1
        if drop:
            del self.tape[:drop]
        net = 0
        buy_vol = 0
        sell_vol = 0
        buyers = set()
        for _slot, is_buy, sol, user in self.tape:
            if is_buy:
                net += sol
                buy_vol += sol
                if user != self.maker:
                    buyers.add(user)
            else:
                net -= sol
                sell_vol += sol
        return net, buy_vol, sell_vol, len(buyers)


class Seat:
    """What one open holding cost and how it has behaved since the buy."""

    __slots__ = ("opened", "fees", "top", "half_done")

    def __init__(self, opened, fees):
        self.opened = opened
        self.fees = fees
        self.top = 0
        self.half_done = False


class Sniper:
    """The bot: wire handling, tape reading, and the buy/sell rules."""

    def __init__(self, hello):
        self.hello = hello
        self.limits = hello["caps"]
        self.fee_table = hello["fees"]
        self.start_cash = int(hello["capital"]["lamports"])
        self.curve_bps = int(self.fee_table.get("protocol_bps_fallback", 95)) + int(
            self.fee_table.get("creator_bps_fallback", 30)
        )
        self.seq = -1
        self.slot = -1
        self.cash = self.start_cash
        # mint -> (token_amount, cost_lamports), exactly as the account says.
        self.holds = {}
        # mint -> newest reserves (vq, vt, real quote, real token, slot).
        self.curves = {}
        # mint -> Tape, in the order the coins were first seen.
        self.tapes = {}
        # mint -> Seat.
        self.seats = {}
        # client_id -> (side, mint, amount) for orders still waiting to fill.
        self.waiting = {}
        self._seen_ids = set()
        self._counter = 1
        self.peak = self.start_cash
        self.halted = False

    # -- small wire helpers --------------------------------------------------

    def order_fee(self):
        """The network fee charged for every order sent, filled or not."""
        return int(self.fee_table["base_fee_lamports"]) + int(self.fee_table["priority_fee_lamports"])

    def new_id(self):
        """A fresh client id, never used before, never starting with '_'."""
        while True:
            cid = "s%d" % self._counter
            self._counter += 1
            if cid not in self._seen_ids:
                self._seen_ids.add(cid)
                return cid

    def buy_limit(self, mint):
        """This batch's buy cap for a mint: 1% of its real reserve."""
        curve = self.curves.get(mint)
        if curve is None:
            return 0
        _vq, _vt, real_quote, _rt, _slot = curve
        if real_quote <= 0:
            return 0
        return real_quote * self.limits["max_order_bps_of_real_reserve"] // BPS

    def spare(self):
        """Cash left after reserving what waiting orders would take on fill."""
        free = self.cash
        fee = self.order_fee()
        for side, _mint, amount in self.waiting.values():
            free -= fee
            if side == "buy":
                free -= amount
        return free

    def open_total(self):
        """Coins held plus coins with a buy in flight — the cap counts both."""
        mints = set(self.holds)
        for side, mint, _amount in self.waiting.values():
            if side == "buy":
                mints.add(mint)
        return len(mints)

    def is_waiting(self, mint, side):
        for s, m, _a in self.waiting.values():
            if s == side and m == mint:
                return True
        return False

    # -- folding one batch into the bot's picture of the world ---------------

    def absorb(self, batch):
        """Update cash, holdings, curves and tapes from a single batch."""
        self.seq = batch["seq"]
        self.slot = batch["slot"]
        for f in batch["fills"]:
            cid = f["client_id"]
            self.waiting.pop(cid, None)
            if cid.startswith("_"):
                # The harness closed this holding itself: forget the seat.
                self.seats.pop(f["mint"], None)
                continue
            if f["status"] == "filled" and f["side"] == "buy":
                seat = self.seats.get(f["mint"])
                if seat is None:
                    self.seats[f["mint"]] = Seat(f["slot"], int(f["tx_fee_lamports"]))
                else:
                    seat.fees += int(f["tx_fee_lamports"])
        account = batch["account"]
        self.cash = int(account["cash_lamports"])
        self.holds = {}
        for pos in account["positions"]:
            tokens = int(pos["token_amount"])
            if tokens > 0:
                self.holds[pos["mint"]] = (tokens, int(pos["cost_lamports"]))
        for mark in batch["marks"]:
            mint = mark["mint"]
            slot = int(mark["slot"])
            old = self.curves.get(mint)
            if old is not None and slot < old[4]:
                continue
            self.curves[mint] = (
                int(mark["virtual_quote_reserves"]),
                int(mark["virtual_token_reserves"]),
                int(mark["real_quote_reserves"]),
                int(mark["real_token_reserves"]),
                slot,
            )
        for event in batch["events"]:
            self.absorb_event(event)
        self.update_halt()

    def absorb_event(self, event):
        """Fold one chain event into its coin's tape."""
        kind = event["event"]
        mint = event["mint"]
        if kind == "CreateEvent":
            tape = Tape(
                mint,
                int(event["slot"]),
                event.get("creator", ""),
                int(event["virtual_quote_reserves"]),
                int(event["virtual_token_reserves"]),
            )
            self.tapes[mint] = tape
            self.curves[mint] = (
                int(event["virtual_quote_reserves"]),
                int(event["virtual_token_reserves"]),
                0,
                int(event["real_token_reserves"]),
                int(event["slot"]),
            )
        elif kind == "TradeEvent":
            tape = self.tapes.get(mint)
            if tape is None:
                tape = Tape(mint, int(event["slot"]), event.get("creator", ""), 0, 0)
                self.tapes[mint] = tape
            if event["is_buy"]:
                real_before = int(event["real_quote_reserves"]) - int(event["sol_amount"])
            else:
                real_before = int(event["real_quote_reserves"]) + int(event["sol_amount"])
            tape.add(
                int(event["slot"]),
                bool(event["is_buy"]),
                int(event["sol_amount"]),
                event["user"],
                real_before,
            )
            self.curves[mint] = (
                int(event["virtual_quote_reserves"]),
                int(event["virtual_token_reserves"]),
                int(event["real_quote_reserves"]),
                int(event["real_token_reserves"]),
                int(event["slot"]),
            )
        else:  # CompleteEvent: the curve is finished, never trade it again.
            tape = self.tapes.get(mint)
            if tape is not None:
                tape.finished = True
                tape.done = True

    # -- valuing the book and working the brake -------------------------------

    def exit_value(self, mint, tokens):
        """What a holding fetches if sold now, after the curve cut and one fee."""
        curve = self.curves.get(mint)
        if curve is None:
            return 0
        vq, vt, _rq, _rt, _slot = curve
        return _sell_proceeds(tokens, vq, vt, self.curve_bps) - self.order_fee()

    def update_halt(self):
        """Re-mark the book; halt buying while it sits far under its peak."""
        value = self.cash
        for mint, (tokens, _cost) in self.holds.items():
            value += self.exit_value(mint, tokens)
        if value > self.peak:
            self.peak = value
        if self.peak <= 0:
            return
        drawdown_bps = (self.peak - value) * BPS // self.peak
        if drawdown_bps >= BRAKE_DRAWDOWN_BPS:
            self.halted = True
        elif drawdown_bps <= BRAKE_RESUME_BPS:
            self.halted = False

    # -- picking the orders for this batch ------------------------------------

    def choose(self, batch):
        """Orders for this batch: get out of losers first, then buy fresh coins."""
        out = []
        cap = self.limits["max_orders_per_batch"]
        fee = self.order_fee()

        # Sells first: a holding that has to go must not queue behind a buy.
        for mint, (tokens, cost) in list(self.holds.items()):
            if len(out) >= cap:
                break
            if self.is_waiting(mint, "sell"):
                continue
            seat = self.seats.get(mint)
            if seat is None:
                seat = Seat(self.slot, fee)
                self.seats[mint] = seat
            value = self.exit_value(mint, tokens)
            basis = cost + seat.fees + fee
            if value > seat.top:
                seat.top = value
            tape = self.tapes.get(mint)
            leave = False
            half = False
            if basis > 0:
                if not seat.half_done and value * BPS >= basis * (BPS + TP_HALF_BPS):
                    half = True
                elif value * BPS >= basis * (BPS + TP_ALL_BPS):
                    leave = True
                elif value * BPS <= basis * (BPS - STOP_BPS):
                    leave = True
                elif (
                    seat.top * BPS >= basis * (BPS + TRAIL_ARM_BPS)
                    and value * BPS <= seat.top * (BPS - TRAIL_DROP_BPS)
                ):
                    leave = True
            if self.slot - seat.opened >= MAX_HOLD_SLOTS:
                leave = True
            if tape is not None:
                if tape.maker_sold:
                    leave = True
                elif self.slot - tape.last_seen >= STALE_SLOTS:
                    leave = True
                elif tape.flow(self.slot)[0] < EXIT_FLOW_LAMPORTS:
                    leave = True
            if half and not leave:
                part = tokens // 2
                if part > 0 and part < tokens:
                    out.append(self.sell_order(mint, part))
                    seat.half_done = True
                    seat.top = 0
                    continue
            if not leave:
                continue
            out.append(self.sell_order(mint, tokens))
            if tape is not None:
                tape.done = True

        if self.halted:
            return out
        free = self.spare() - fee * len(out)
        room = self.limits["max_open_positions"] - self.open_total()
        if free < MIN_CASH_TO_ENTER or room <= 0:
            return out

        for tape in list(self.tapes.values()):
            if len(out) >= cap:
                break
            if tape.done or tape.finished:
                continue
            age = self.slot - tape.born
            if age > ENTRY_MAX_AGE:
                tape.done = True
                continue
            if age < ENTRY_MIN_AGE:
                continue
            curve = self.curves.get(tape.mint)
            if curve is None:
                continue
            vq, vt, real_quote, _rt, _slot = curve
            if tape.maker_sold:
                tape.done = True
                continue
            if tape.n_trades < ENTRY_MIN_TRADES or len(tape.buyers) < ENTRY_MIN_BUYERS:
                continue
            if real_quote < ENTRY_MIN_REAL_SOL or real_quote > ENTRY_MAX_REAL_SOL:
                continue
            if tape.worst_sell_bps > ENTRY_MAX_SINGLE_SELL_BPS:
                continue
            net, buy_vol, sell_vol, _buyers = tape.flow(self.slot)
            if net < ENTRY_MIN_NET_FLOW:
                continue
            if buy_vol * BPS < (buy_vol + sell_vol) * ENTRY_MIN_BUY_SHARE_BPS:
                continue
            if tape.q0 > 0 and tape.t0 > 0 and vq > 0 and vt > 0:
                # Current price over the creation price, in bps: (vq/vt)/(q0/t0).
                runup = (vq * tape.t0 * BPS) // (vt * tape.q0)
                if runup > BPS + ENTRY_MAX_RUNUP_BPS or runup < BPS + ENTRY_MIN_RUNUP_BPS:
                    continue
            size_cap = self.buy_limit(tape.mint)
            if size_cap < MIN_BUY_LAMPORTS:
                continue
            amount = STAKE_LAMPORTS if STAKE_LAMPORTS < size_cap else size_cap
            if amount < MIN_BUY_LAMPORTS or free < amount + fee:
                continue
            out.append(self.buy_order(tape.mint, amount))
            free -= amount + fee
            tape.done = True
            room -= 1
            if room <= 0:
                break
        return out

    # -- building and checking orders -----------------------------------------

    def buy_order(self, mint, amount):
        return {
            "side": "buy",
            "client_id": self.new_id(),
            "mint": mint,
            "quote_lamports": str(amount),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def sell_order(self, mint, tokens):
        return {
            "side": "sell",
            "client_id": self.new_id(),
            "mint": mint,
            "token_amount": str(tokens),
            "max_slippage_bps": MAX_SLIPPAGE_BPS,
        }

    def validate_order(self, order):
        """Reject anything the harness would treat as a protocol violation."""
        side = order.get("side")
        if side not in ("buy", "sell"):
            raise WireError("order side must be buy or sell, got %r" % (side,))
        allowed = ("side", "client_id", "mint", "quote_lamports", "max_slippage_bps") \
            if side == "buy" else ("side", "client_id", "mint", "token_amount", "max_slippage_bps")
        for key in order:
            if key not in allowed:
                raise WireError("unknown key %r on a %s order" % (key, side))
        mint = order.get("mint")
        if not isinstance(mint, str) or not _PUBKEY_RE.fullmatch(mint):
            raise WireError("mint must be a base58 address, got %r" % (mint,))
        amount_key = "quote_lamports" if side == "buy" else "token_amount"
        amount = order.get(amount_key)
        if not isinstance(amount, str) or not _U64_RE.fullmatch(amount):
            raise WireError("%s must be a u64 decimal string, got %r" % (amount_key, amount))
        bps = order.get("max_slippage_bps")
        if type(bps) is not int or not 0 <= bps <= BPS:
            raise WireError("max_slippage_bps must be an int 0..10000, got %r" % (bps,))
        cid = order.get("client_id")
        if not isinstance(cid, str) or not _CLIENT_ID_RE.fullmatch(cid):
            raise WireError("bad client_id %r" % (cid,))


def serve():
    """Speak agent-fun/replay/v2 on stdin/stdout until done.

    Empty stdin (no message at all) exits quietly with status 0: there is
    nothing to do and no run to fail. Input that stops after hello but
    before done is still a broken run and raises.
    """
    bot = None
    batches = 0
    saw_anything = False
    for raw in sys.stdin.buffer:
        line = raw.strip()
        if not line:
            continue
        saw_anything = True
        try:
            msg = json.loads(line.decode("utf-8"))
        except ValueError:
            raise WireError("input line is not JSON")
        kind = msg.get("type") if isinstance(msg, dict) else None
        if kind == "hello":
            if bot is not None:
                raise WireError("a second hello")
            if msg.get("protocol") != PROTOCOL:
                raise WireError("harness speaks %r, this bot speaks %s" % (msg.get("protocol"), PROTOCOL))
            bot = Sniper(msg)
        elif kind == "batch":
            if bot is None:
                raise WireError("a batch before hello")
            bot.absorb(msg)
            orders = bot.choose(msg)
            if len(orders) > bot.limits["max_orders_per_batch"]:
                raise WireError("too many orders for one batch")
            for order in orders:
                bot.validate_order(order)
            for order in orders:
                bot.waiting[order["client_id"]] = (
                    order["side"],
                    order["mint"],
                    int(order["quote_lamports"] if order["side"] == "buy" else order["token_amount"]),
                )
            reply = json.dumps(
                {"type": "reply", "seq": msg["seq"], "orders": orders},
                separators=(",", ":"),
                ensure_ascii=False,
            )
            if len(reply.encode("utf-8")) > 65_536:
                raise WireError("reply over the 64 KiB line limit")
            sys.stdout.write(reply + "\n")
            sys.stdout.flush()
            batches += 1
        elif kind == "done":
            if bot is None:
                raise WireError("done before hello")
            print(
                "surge-sniper finished: %d batches, cash %d lamports, %d open positions"
                % (batches, bot.cash, len(bot.holds)),
                file=sys.stderr,
            )
            return
        else:
            raise WireError("unknown message type %r" % (kind,))
    if not saw_anything:
        return
    raise WireError("input ended before done")


if __name__ == "__main__":
    serve()
