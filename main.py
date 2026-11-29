import math
import os
import sys

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "vendor"))
import makefun_bars

class Lot:
    __slots__ = ("qty", "cost", "bar_index", "cycle")
    def __init__(self, qty, cost, bar_index, cycle=None):
        self.qty = qty
        self.cost = cost
        self.bar_index = bar_index
        self.cycle = cycle

class Cycle:
    def __init__(self):
        self.phase = 'buy'
        self.lots = []
        self.buy_left = 4
        self.avg_cost = None
        self.start_seq = None
        self.sell_n = 0
        self.tpa = 26
        self.tpb = 60
        self.sl = 60
        self.h = 120

closes = []
lots = []
cycles = []
trade_bars = []
prev_pos_qty = 0
last_trade_seq = -99999
pending_order = None
core_buys_done = 0
scheduled_rebuy_seq = None

def on_batch(state, batch):
    global closes, lots, cycles, trade_bars, prev_pos_qty, last_trade_seq, pending_order, core_buys_done, scheduled_rebuy_seq

    seq = state.seq
    close = state.close("CBBTC")
    if close is not None:
        closes.append(close)

    curr_pos_qty = 0
    if "CBBTC" in state.positions:
        curr_pos_qty = state.positions["CBBTC"].qty

    delta = curr_pos_qty - prev_pos_qty
    if pending_order is not None:
        if delta > 0:
            trade_bars.append(pending_order['seq'])
            ptype = pending_order['type']
            if ptype in ('core', 'roll_rebuy'):
                lot = Lot(qty=delta, cost=pending_order['cost'], bar_index=pending_order['seq'], cycle=None)
                lots.append(lot)
            elif ptype == 'cycle_buy':
                cycle = pending_order['cycle']
                lot = Lot(qty=delta, cost=pending_order['cost'], bar_index=pending_order['seq'], cycle=cycle)
                lots.append(lot)
                cycle.lots.append(lot)
                cycle.buy_left -= 1
                if len(cycle.lots) == 4:
                    cycle.phase = 'hold'
                    cycle.start_seq = pending_order['seq']
                    t_q = sum(l.qty for l in cycle.lots)
                    cycle.avg_cost = sum(l.cost * l.qty for l in cycle.lots) / t_q if t_q > 0 else pending_order['cost']
        elif delta < 0:
            trade_bars.append(pending_order['seq'])
            target_lot = pending_order.get('lot')
            if target_lot is not None:
                if target_lot in lots:
                    lots.remove(target_lot)
                cyc = target_lot.cycle
                if cyc is not None:
                    if target_lot in cyc.lots:
                        cyc.lots.remove(target_lot)
                    if cyc.phase in ('sell_half', 'sell_all'):
                        cyc.sell_n -= 1
                        if cyc.sell_n <= 0:
                            if cyc.phase == 'sell_half':
                                cyc.phase = 'hold2'
                            elif cyc.phase == 'sell_all':
                                if cyc in cycles:
                                    cycles.remove(cyc)
                if cyc is not None and cyc in cycles:
                    if cyc.phase != 'buy' and len(cyc.lots) == 0:
                        cycles.remove(cyc)
        else:
            print(f"WARNING: Order {pending_order} rejected at seq {seq}", file=sys.stderr)
            last_trade_seq = pending_order['prev_last']
        pending_order = None

    prev_pos_qty = curr_pos_qty

    if seq < 30 or state.warming_up or close is None:
        return []

    cash = state.cash
    pos_val = state.value("CBBTC", curr_pos_qty)

    for cyc in list(cycles):
        if cyc.phase in ('hold', 'hold2') and cyc.avg_cost is not None:
            chg = (close / cyc.avg_cost - 1) * 10000
            if cyc.phase == 'hold':
                if chg >= cyc.tpa:
                    cyc.phase = 'sell_half'
                    cyc.sell_n = (len(cyc.lots) + 1) // 2
                elif chg <= -cyc.sl or (seq - cyc.start_seq) >= cyc.h:
                    cyc.phase = 'sell_all'
                    cyc.sell_n = len(cyc.lots)
            elif cyc.phase == 'hold2':
                if chg >= cyc.tpb or chg <= -cyc.sl or (seq - cyc.start_seq) >= cyc.h:
                    cyc.phase = 'sell_all'
                    cyc.sell_n = len(cyc.lots)

    if seq == 30 and core_buys_done == 0:
        if cash >= 105_000_000:
            core_buys_done = 1
            pending_order = {'type': 'core', 'cost': close, 'seq': seq, 'prev_last': last_trade_seq}
            last_trade_seq = seq
            return [{"side": "buy", "symbol": "CBBTC", "notional_quote_units": 105_000_000, "max_slippage_bps": 100}]
    elif seq == 31 and core_buys_done == 1:
        if cash >= 105_000_000:
            core_buys_done = 2
            pending_order = {'type': 'core', 'cost': close, 'seq': seq, 'prev_last': last_trade_seq}
            last_trade_seq = seq
            return [{"side": "buy", "symbol": "CBBTC", "notional_quote_units": 105_000_000, "max_slippage_bps": 100}]

    for cyc in cycles:
        if cyc.phase in ('sell_half', 'sell_all') and cyc.sell_n > 0 and len(cyc.lots) > 0:
            oldest_lot = cyc.lots[0]
            if state.value("CBBTC", oldest_lot.qty) >= 100_000_000:
                pending_order = {'type': 'cycle_sell', 'lot': oldest_lot, 'cycle': cyc, 'seq': seq, 'prev_last': last_trade_seq}
                last_trade_seq = seq
                return [{"side": "sell", "symbol": "CBBTC", "qty": oldest_lot.qty, "max_slippage_bps": 100}]

    if scheduled_rebuy_seq is not None and seq >= scheduled_rebuy_seq:
        if cash >= 105_000_000 and pos_val < 980_000_000:
            scheduled_rebuy_seq = None
            pending_order = {'type': 'roll_rebuy', 'cost': close, 'seq': seq, 'prev_last': last_trade_seq}
            last_trade_seq = seq
            return [{"side": "buy", "symbol": "CBBTC", "notional_quote_units": 105_000_000, "max_slippage_bps": 100}]
        else:
            scheduled_rebuy_seq = None

    for cyc in list(cycles):
        if cyc.phase == 'buy' and cyc.buy_left > 0:
            if cash < 105_000_000 or pos_val >= 980_000_000:
                if len(cyc.lots) > 0:
                    cyc.phase = 'hold'
                    cyc.start_seq = seq
                    t_q = sum(l.qty for l in cyc.lots)
                    cyc.avg_cost = sum(l.cost * l.qty for l in cyc.lots) / t_q if t_q > 0 else close
                else:
                    cycles.remove(cyc)
                continue
            else:
                pending_order = {'type': 'cycle_buy', 'cycle': cyc, 'cost': close, 'seq': seq, 'prev_last': last_trade_seq}
                last_trade_seq = seq
                return [{"side": "buy", "symbol": "CBBTC", "notional_quote_units": 105_000_000, "max_slippage_bps": 100}]

    open_cycles_count = sum(1 for c in cycles if c.phase in ('buy', 'hold', 'hold2'))
    if open_cycles_count < 3 and cash >= 105_000_000 and pos_val < 950_000_000 and len(closes) >= 31:
        close_5 = closes[-6]
        close_30 = closes[-31]
        r5 = math.log(close / close_5) * 10000
        r30 = math.log(close / close_30) * 10000
        if r5 <= -18 and not (r30 <= -20):
            cyc = Cycle()
            cycles.append(cyc)
            return []

    if scheduled_rebuy_seq is None and len(lots) >= 2:
        recent = sum(1 for tb in trade_bars if tb > seq - 120)
        rg = 15 if recent < 10 else 25
        if (seq - last_trade_seq) >= rg:
            eligible = [l for l in lots if state.value("CBBTC", l.qty) >= 100_000_000]
            if eligible:
                eligible.sort(key=lambda l: l.bar_index)
                oldest_lot = eligible[0]
                scheduled_rebuy_seq = seq + 3
                pending_order = {'type': 'roll_sell', 'lot': oldest_lot, 'cycle': oldest_lot.cycle, 'seq': seq, 'prev_last': last_trade_seq}
                last_trade_seq = seq
                return [{"side": "sell", "symbol": "CBBTC", "qty": oldest_lot.qty, "max_slippage_bps": 100}]

    return []

if __name__ == "__main__":
    makefun_bars.run(on_batch)
