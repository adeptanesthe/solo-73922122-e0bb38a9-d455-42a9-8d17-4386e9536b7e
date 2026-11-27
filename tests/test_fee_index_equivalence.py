"""新旧引擎差分等价测试 + 手续费索引复杂度测试。

* 对同一批流水（固定种子随机流 + 两个基准场景）比较两条引擎的完整回放输出，
  逐笔 accepted/rejected、claim 实付、期末仓位、分数余额、汇总必须完全一致；
* 校验新手续费索引空间只随不同 fee tick 数增长；
* 校验单仓结算访问的索引项数随 fee 档位数次线性（O(log F)）增长，
  且不随开仓边界（窄仓密度）增长。
"""

from __future__ import annotations

import math
from fractions import Fraction

import pytest

from app.engine import PoolReplayEngine
from bench.engine_legacy import PoolReplayEngine as LegacyEngine
from bench.scenarios import (
    dense_overlap_scenario,
    generate_events,
    sparse_wide_scenario,
)


def _normalize(result):
    """JSON 友好的规范化结构，便于逐字段比较。"""
    return {
        "event_count": result["event_count"],
        "accepted_count": result["accepted_count"],
        "rejected_count": result["rejected_count"],
        "results": [
            {
                "seq": r["seq"],
                "status": r["status"],
                "event": r["event"],
                "error_code": r.get("error_code"),
                "error": r.get("error"),
                "amount_paid": r.get("amount_paid"),
                "remaining_unclaimed": (
                    r.get("remaining_unclaimed") or {}
                ).get("fraction"),
                "fee_growth_delta": r.get("fee_growth_delta"),
                "active_liquidity": r.get("active_liquidity"),
                "previous_owner": r.get("previous_owner"),
            }
            for r in result["results"]
        ],
        "final_positions": [
            {
                "position_id": p["position_id"],
                "owner": p["owner"],
                "tick_lower": p["tick_lower"],
                "tick_upper": p["tick_upper"],
                "liquidity": p["liquidity"],
                "unclaimed": {
                    t: p["unclaimed"][t]["fraction"] for t in ("token0", "token1")
                },
                "fee_growth_inside_last": dict(p["fee_growth_inside_last"]),
            }
            for p in result["final_positions"]
        ],
        "summary": {
            "charged_total": dict(result["summary"]["charged_total"]),
            "paid_total": dict(result["summary"]["paid_total"]),
            "unclaimed_total": {
                t: result["summary"]["unclaimed_total"][t]["fraction"]
                for t in ("token0", "token1")
            },
            "positions_count": result["summary"]["positions_count"],
            "active_positions": result["summary"]["active_positions"],
        },
    }


@pytest.mark.parametrize("seed", [1, 7, 42, 20261127])
@pytest.mark.parametrize("n_events", [300, 1500])
def test_random_streams_identical_output(seed, n_events):
    events = generate_events(seed=seed, n_events=n_events)
    new_out = _normalize(PoolReplayEngine(events).replay())
    old_out = _normalize(LegacyEngine(events).replay())
    assert new_out == old_out


@pytest.mark.parametrize("n_narrow", [50, 200, 800])
def test_sparse_wide_scenario_identical(n_narrow):
    events = sparse_wide_scenario(n_narrow=n_narrow)
    new_out = _normalize(PoolReplayEngine(events).replay())
    old_out = _normalize(LegacyEngine(events).replay())
    assert new_out == old_out


@pytest.mark.parametrize("n_positions,n_fee_ticks", [(50, 100), (200, 400)])
def test_dense_overlap_scenario_identical(n_positions, n_fee_ticks):
    events = dense_overlap_scenario(n_positions, n_fee_ticks)
    new_out = _normalize(PoolReplayEngine(events).replay())
    old_out = _normalize(LegacyEngine(events).replay())
    assert new_out == old_out


def test_fee_index_space_tracks_distinct_fee_ticks_only():
    # 800 个窄仓 => 1600+ 个开仓边界，但只有 16 个不同的 fee tick
    events = sparse_wide_scenario(n_narrow=800, fee_ticks=8)
    engine = PoolReplayEngine(events)
    assert len(engine.coords) >= 1600  # 流动性坐标随开仓边界增长
    assert len(engine.fee_ticks) == 16  # 手续费索引只随不同 fee tick 增长
    for bit in engine.bit_fee:
        assert len(bit.tree) == 17  # n+1 个存储槽


def _settle_visit_count(events, target_pid, settle_event_index):
    """执行到指定结算事件（不含）后清零计数，再处理该事件，返回本次访问量。"""
    engine = PoolReplayEngine(events)
    handlers = {
        "open": engine._handle_open,
        "modify": engine._handle_modify,
        "close": engine._handle_close,
        "transfer": engine._handle_transfer,
        "claim": engine._handle_claim,
        "fee": engine._handle_fee,
    }
    for i, ev in enumerate(events):
        if i == settle_event_index:
            engine.reset_fee_counters()
            handlers[ev["type"]](ev)
            return engine.fee_index_nodes_visited()
        handlers[ev["type"]](ev)
    raise AssertionError("未找到目标结算事件")


def test_settle_visits_sublinear_in_fee_ticks():
    # 交叠仓场景：fee 档位数扩大 7 倍，单仓结算访问量只按对数级微增
    base = dense_overlap_scenario(n_positions=100, n_fee_ticks=100)
    mid = dense_overlap_scenario(n_positions=100, n_fee_ticks=300)
    huge = dense_overlap_scenario(n_positions=100, n_fee_ticks=700)

    def meas_visits(stream):
        idx = next(
            i for i, ev in enumerate(stream)
            if ev.get("type") == "claim" and ev.get("position_id") == "MEAS"
        )
        return _settle_visit_count(stream, "MEAS", idx)

    visits_base, visits_mid, visits_huge = (
        meas_visits(base), meas_visits(mid), meas_visits(huge)
    )

    # F 从 100 扩到 700（7 倍），访问量增长远小于 7 倍（对数级，允许微增）
    assert visits_huge <= visits_base + 4
    assert visits_huge < visits_base * 2
    # 且访问量本身是 O(log F) 量级，而不是 O(F)
    assert visits_huge <= 4 * math.ceil(math.log2(700 + 1))
    # 非递减：压缩下标随 F 增大，popcount 不减
    assert visits_base <= visits_mid <= visits_huge


def test_fee_fenwick_range_sum_is_logarithmic():
    """直接对手续费索引做规模扫描，确定性验证 O(log F) 上界。"""
    from app.engine import FeeFenwick

    visits = {}
    for f in (64, 256, 1024, 4096):
        bit = FeeFenwick(list(range(f)))
        for t in range(0, f, 7):
            bit.point_add(t, Fraction(1, 3))
        bit.reset_counters()
        # 模拟宽仓结算：覆盖中段一半 tick 的区间求和
        bit.range_sum(f // 4, (3 * f) // 4)
        visits[f] = bit.nodes_visited
    # F 扩大 64 倍，访问量增长不超过 2 倍（log2(64)=6 个 BIT 层级的宽松上界）
    assert visits[4096] <= visits[64] * 2
    # 绝对上界：两次前缀查询，每次至多 log2(F)+1 个节点
    for f, v in visits.items():
        assert v <= 2 * (math.ceil(math.log2(f)) + 1)


def test_settle_visits_independent_of_narrow_boundaries():
    # 同样的稀疏 fee tick（16 个），窄仓密度从 100 提到 800，
    # 新引擎单仓结算访问量必须保持不变
    counts = []
    for n_narrow in (100, 200, 400, 800):
        events = sparse_wide_scenario(n_narrow=n_narrow, fee_ticks=8)
        idx = next(
            i for i, ev in enumerate(events)
            if ev.get("type") == "claim" and ev.get("position_id") == "W"
        )
        counts.append(_settle_visit_count(events, "W", idx))
    assert len(set(counts)) == 1
