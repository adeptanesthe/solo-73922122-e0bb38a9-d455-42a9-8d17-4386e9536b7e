"""确定性合成流水生成器（固定种子，供差分测试与基准脚本共用）。

生成的流水包含全部事件类型，并故意混入一定比例会被拒绝的事件
（无流动性入账、非持有人领取、未知类型等），用于验证两条引擎在
拒绝路径上也完全一致。
"""

from __future__ import annotations

import random

EVENT_TYPES = ("open", "fee", "modify", "close", "transfer", "claim")


def generate_events(
    seed: int = 20261127,
    n_events: int = 4000,
    tick_span: int = 2000,
    max_positions: int = 40,
) -> list[dict]:
    rng = random.Random(seed)
    events: list[dict] = []
    open_pids: list[str] = []

    def fresh_pid() -> str:
        return f"P{len(open_pids)}-{rng.randrange(10 ** 6)}"

    for seq in range(n_events):
        # 池子为空时优先开仓
        if not open_pids or rng.random() < 0.28:
            tl = rng.randrange(-tick_span, tick_span)
            width = rng.randrange(1, tick_span)
            pid = fresh_pid()
            events.append({
                "type": "open",
                "position_id": pid,
                "owner": f"owner-{rng.randrange(8)}",
                "tick_lower": tl,
                "tick_upper": tl + width,
                "liquidity": rng.randrange(1, 50),
            })
            open_pids.append(pid)
            continue

        kind = rng.choice(EVENT_TYPES)
        if kind == "open" and len(open_pids) < max_positions:
            tl = rng.randrange(-tick_span, tick_span)
            width = rng.randrange(1, tick_span)
            pid = fresh_pid()
            events.append({
                "type": "open",
                "position_id": pid,
                "owner": f"owner-{rng.randrange(8)}",
                "tick_lower": tl,
                "tick_upper": tl + width,
                "liquidity": rng.randrange(1, 50),
            })
            open_pids.append(pid)

        elif kind == "fee":
            # 一部分 tick 明显落在所有仓位之外，制造 NO_LIQUIDITY 拒绝
            if rng.random() < 0.1:
                tick = rng.choice([
                    rng.randrange(tick_span + 50, 2 * tick_span),
                    rng.randrange(-2 * tick_span, -tick_span - 50),
                ])
            else:
                tick = rng.randrange(-tick_span, tick_span)
            events.append({
                "type": "fee",
                "tick": tick,
                "token": rng.randrange(2),
                "amount": rng.randrange(0, 100),
            })

        elif kind == "modify":
            pid = rng.choice(open_pids)
            # 约 1/4 概率减到零，1/10 概率给一个负值触发 INVALID_EVENT
            roll = rng.random()
            if roll < 0.25:
                new_liq = 0
            elif roll < 0.35:
                new_liq = -rng.randrange(1, 5)
            else:
                new_liq = rng.randrange(1, 60)
            events.append({
                "type": "modify", "position_id": pid, "liquidity": new_liq,
            })

        elif kind == "close":
            pid = rng.choice(open_pids)
            events.append({"type": "close", "position_id": pid})

        elif kind == "transfer":
            pid = rng.choice(open_pids)
            events.append({
                "type": "transfer",
                "position_id": pid,
                "new_owner": f"owner-{rng.randrange(8)}",
            })

        else:  # claim
            pid = rng.choice(open_pids)
            # 约 1/5 概率由非持有人领取，触发 NOT_HOLDER 拒绝
            claimant = (
                f"intruder-{rng.randrange(99)}"
                if rng.random() < 0.2
                else f"owner-{rng.randrange(8)}"
            )
            events.append({
                "type": "claim",
                "position_id": pid,
                "owner": claimant,
                "token": rng.randrange(2),
            })

    # 再混入少量结构性非法事件
    events.insert(rng.randrange(len(events) + 1), {"type": "frobnicate"})
    events.insert(rng.randrange(len(events) + 1), "not-a-dict")
    events.insert(
        rng.randrange(len(events) + 1),
        {"type": "claim", "position_id": "ghost", "owner": "x", "token": 0},
    )
    return events


def sparse_wide_scenario(n_narrow: int = 400, fee_ticks: int = 8):
    """稀疏入账的宽仓 + 大量窄仓切碎同一价格区间。

    * 一个宽仓 W 覆盖 [0, 2N)；
    * N 个互不重叠的窄仓铺满宽仓内部，制造 2N 个开仓边界（旧索引的段数）；
    * 手续费只在极少数 tick 上入账（稀疏），其中一个 tick 只被宽仓覆盖。
    """
    events: list[dict] = []
    events.append({
        "type": "open", "position_id": "W", "owner": "wide",
        "tick_lower": 0, "tick_upper": 2 * n_narrow, "liquidity": 5,
    })
    for i in range(n_narrow):
        events.append({
            "type": "open", "position_id": f"N{i}", "owner": f"n{i}",
            "tick_lower": 2 * i, "tick_upper": 2 * i + 1, "liquidity": 1,
        })
    # 稀疏手续费：宽仓专属 tick（奇数 tick 不被任何窄仓覆盖）+ 少量共有 tick
    fee_events = [
        {"type": "fee", "tick": 2 * i + 1, "token": 0, "amount": 10 + i}
        for i in range(fee_ticks)
    ]
    fee_events += [
        {"type": "fee", "tick": 2 * i, "token": 1, "amount": 7 + i}
        for i in range(fee_ticks)
    ]
    # 在中间插入一次对宽仓的领取，触发一次真实的单仓结算
    mid = len(fee_events) // 2
    events.extend(fee_events[:mid])
    events.append({"type": "claim", "position_id": "W",
                   "owner": "wide", "token": 0})
    events.extend(fee_events[mid:])
    events.append({"type": "claim", "position_id": "W",
                   "owner": "wide", "token": 1})
    return events


def dense_overlap_scenario(n_positions: int = 200, n_fee_ticks: int = 400):
    """密集入账的交叠仓：大量仓位区间互相交叠，手续费档位密集。

    所有普通仓位都覆盖公共核心区，手续费 tick 数量随规模增长。
    另外设置一个测量仓 ``MEAS``，只覆盖 fee 轴的前半段 ``[0, F/2)``：
    随着 F 增长，它结算时访问的 BIT 下标随之增大，但访问项数只按
    O(log F) 次线性增长（前缀和节点数 = 下标的二进制 popcount）。
    """
    events: list[dict] = []
    for i in range(n_positions):
        events.append({
            "type": "open", "position_id": f"O{i}", "owner": f"o{i}",
            "tick_lower": -i, "tick_upper": n_fee_ticks + i,
            "liquidity": 1 + (i % 7),
        })
    # 测量仓：交叠仓群体中的一员，固定 tick 窗口 [100, 300)。
    # 手续费轴随 F 加密后，窗口两端在压缩轴上的下标都随 F 单调增大，
    # 两次非平凡前缀查询的总访问项数随 F 呈 O(log F) 增长
    # （前缀和节点数 = 下标的二进制 popcount），而不是随 F 线性增长。
    events.append({
        "type": "open", "position_id": "MEAS", "owner": "meas",
        "tick_lower": 100, "tick_upper": 300, "liquidity": 3,
    })
    # 密集且可能重复的 fee tick（不同整数 tick 数 <= n_fee_ticks）。
    # 一半铺满整条手续费轴，另一半加密在 MEAS 窗内（这里窗内本身已覆盖
    # 前 F/2 个 tick，故两组 tick 合集仍为 0..F-1，重复 tick 多次入账）。
    for k in range(n_fee_ticks):
        events.append({
            "type": "fee",
            "tick": k % n_fee_ticks,
            "token": k % 2,
            "amount": 1 + (k % 13),
        })
    for k in range(n_fee_ticks):
        events.append({
            "type": "fee",
            "tick": k % max(1, n_fee_ticks // 2),
            "token": (k + 1) % 2,
            "amount": 1 + (k % 11),
        })
    # 对测量仓和一个全覆盖仓各领取一次，测量单仓结算的索引访问量
    events.append({"type": "claim", "position_id": "MEAS",
                   "owner": "meas", "token": 0})
    events.append({"type": "claim", "position_id": "O0",
                   "owner": "o0", "token": 1})
    return events
