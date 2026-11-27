"""新手续费索引（fee-tick 点更新 Fenwick）的边界与语义测试。"""

from __future__ import annotations

from fractions import Fraction

from app.engine import FeeFenwick, PoolReplayEngine


def test_fee_fenwick_half_open_range_semantics():
    bit = FeeFenwick([0, 5, 10])
    bit.point_add(0, Fraction(1))
    bit.point_add(5, Fraction(2))
    bit.point_add(10, Fraction(4))
    # 左闭右开：含左边界 tick，不含右边界 tick
    assert bit.range_sum(0, 10) == Fraction(3)
    assert bit.range_sum(5, 10) == Fraction(2)
    assert bit.range_sum(0, 5) == Fraction(1)
    assert bit.prefix_sum(4) == Fraction(1)
    assert bit.prefix_sum(5) == Fraction(3)
    # 查询端点无需是压缩坐标
    assert bit.range_sum(-100, 100) == Fraction(7)
    assert bit.range_sum(6, 999) == Fraction(4)
    assert bit.range_sum(-999, -1) == 0


def test_fee_fenwick_repeated_tick_accumulates():
    bit = FeeFenwick([3])
    bit.point_add(3, Fraction(1, 2))
    bit.point_add(3, Fraction(1, 3))
    assert bit.range_sum(0, 10) == Fraction(5, 6)


def test_empty_fee_fenwick_queries_return_zero():
    bit = FeeFenwick([])
    assert bit.prefix_sum(123) == 0
    assert bit.range_sum(-10, 10) == 0
    bit.reset_counters()
    assert bit.nodes_visited == 0


def test_negative_fee_ticks_and_rejected_event_leave_index_clean():
    engine = PoolReplayEngine([
        {"type": "open", "position_id": "A", "owner": "a",
         "tick_lower": -100, "tick_upper": 100, "liquidity": 2},
        {"type": "fee", "tick": -50, "token": 0, "amount": 8},
        {"type": "fee", "tick": -50, "token": 0, "amount": 4},
        {"type": "fee", "tick": 99, "token": 0, "amount": 6},
        # 右开边界之外：无流动性，拒绝且不写入索引增长
        {"type": "fee", "tick": 100, "token": 0, "amount": 99},
    ])
    result = engine.replay()
    assert result["rejected_count"] == 1
    assert result["results"][-1]["error_code"] == "NO_LIQUIDITY"
    # 预扫描坐标包含被拒 tick（空间只取决于事件里出现过的不同 tick）
    assert engine.fee_ticks == [-50, 99, 100]
    # 但被拒事件没有任何 fee growth 落库
    assert engine.bit_fee[0].range_sum(-100, 100) == Fraction(9)
    assert result["final_positions"][0]["unclaimed"]["token0"]["fraction"] == "18"


def test_zero_fee_occupies_coordinate_but_has_no_side_effect():
    engine = PoolReplayEngine([
        {"type": "open", "position_id": "A", "owner": "a",
         "tick_lower": 0, "tick_upper": 10, "liquidity": 1},
        {"type": "fee", "tick": 5, "token": 1, "amount": 0},
    ])
    result = engine.replay()
    assert result["accepted_count"] == 2
    assert engine.fee_ticks == [5]
    assert result["final_positions"][0]["unclaimed"]["token1"]["fraction"] == "0"


def test_fee_index_decoupled_from_position_boundaries():
    # 两个仓位划出 4 个开仓边界，但手续费只落在 2 个不同 tick
    events = [
        {"type": "open", "position_id": "A", "owner": "a",
         "tick_lower": 0, "tick_upper": 10, "liquidity": 1},
        {"type": "open", "position_id": "B", "owner": "b",
         "tick_lower": 10, "tick_upper": 20, "liquidity": 1},
        {"type": "fee", "tick": 3, "token": 0, "amount": 5},
        {"type": "fee", "tick": 17, "token": 0, "amount": 7},
        {"type": "fee", "tick": 3, "token": 0, "amount": 2},
    ]
    engine = PoolReplayEngine(events)
    assert engine.coords == [0, 10, 20]
    assert engine.fee_ticks == [3, 17]
    result = engine.replay()
    by_id = {p["position_id"]: p for p in result["final_positions"]}
    assert by_id["A"]["unclaimed"]["token0"]["fraction"] == "7"
    assert by_id["B"]["unclaimed"]["token0"]["fraction"] == "7"


def test_invalid_fee_tick_types_excluded_from_coordinates():
    engine = PoolReplayEngine([
        {"type": "open", "position_id": "A", "owner": "a",
         "tick_lower": 0, "tick_upper": 10, "liquidity": 1},
        {"type": "fee", "tick": True, "token": 0, "amount": 1},
        {"type": "fee", "tick": "5", "token": 0, "amount": 1},
        {"type": "fee", "tick": 5, "token": 0, "amount": 3},
    ])
    result = engine.replay()
    # 两个非法 tick 事件被拒，只有整数 5 进入手续费坐标
    assert engine.fee_ticks == [5]
    assert result["rejected_count"] == 2
    assert result["final_positions"][0]["unclaimed"]["token0"]["fraction"] == "3"
