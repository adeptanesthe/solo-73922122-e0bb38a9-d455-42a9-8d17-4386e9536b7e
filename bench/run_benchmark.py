"""优化前后单仓结算索引访问量基准对比。

运行：
    python3 -I bench/run_benchmark.py            # 控制台表格
    python3 -I bench/run_benchmark.py --json     # 机器可读结果

指标定义
========
* 新引擎（fee-tick 点更新 Fenwick）：一次结算对每个 token 做两次前缀和，
  ``nodes_visited`` 为实际触达的 BIT 索引项数，复杂度 O(log F)。
* 旧引擎（开仓边界差分 Fenwick）：一次结算逐段扫描仓位覆盖的每个压缩段，
  每段再做一次前缀查询；``segments_scanned`` 是扫描段数（随窄仓边界线性
  增长，含从未入账的空段），``nodes_visited`` 是其中 BIT 节点访问总数。
两个引擎的逐笔实付与期末精确余额在 tests/test_fee_index_equivalence.py
中已做全量差分比对，本脚本对每个场景再断言一次结果一致。
"""

from __future__ import annotations

import argparse
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from app.engine import PoolReplayEngine as NewEngine  # noqa: E402
from bench.engine_legacy import PoolReplayEngine as LegacyEngine  # noqa: E402
from bench.scenarios import (  # noqa: E402
    dense_overlap_scenario,
    sparse_wide_scenario,
)

HANDLER_NAMES = ("open", "modify", "close", "transfer", "claim", "fee")


def _step_with_settle_stats(engine_cls, events):
    """逐条回放，记录每次触发单仓结算的事件对应的索引访问量。

    open/modify/close/transfer/claim 都会调用 _settle（claim 只结一个 token，
    其余结两个 token）。fee 事件不结算仓位，不计入单仓结算指标。
    """
    engine = engine_cls(events)
    handlers = {name: getattr(engine, f"_handle_{name}") for name in HANDLER_NAMES}
    per_event: list[dict] = []
    for seq, ev in enumerate(events):
        if not isinstance(ev, dict) or ev.get("type") not in handlers:
            continue
        etype = ev["type"]
        engine.reset_fee_counters()
        try:
            handlers[etype](ev)
            accepted = True
        except Exception:  # 被拒绝事件同样不结算，但保留记录
            accepted = False
        stat = {
            "seq": seq,
            "type": etype,
            "accepted": accepted,
            "nodes_visited": engine.fee_index_nodes_visited(),
        }
        if hasattr(engine, "fee_segments_scanned"):
            stat["segments_scanned"] = engine.fee_segments_scanned()
        per_event.append(stat)
    return engine, per_event


def _settle_events(per_event):
    """过滤出真正触发单仓结算的事件（fee 不结算仓位）。"""
    return [s for s in per_event if s["type"] != "fee" and s["accepted"]]


def _summarize(label, events, engine_cls, target_pids=()):
    engine, per_event = _step_with_settle_stats(engine_cls, events)
    settles = _settle_events(per_event)
    nodes = [s["nodes_visited"] for s in settles]
    target_set = set(target_pids)
    target_stats = []
    for stat in per_event:
        ev = events[stat["seq"]]
        if ev.get("position_id") in target_set and stat["type"] != "fee":
            target_stats.append({
                "seq": stat["seq"],
                "position_id": ev["position_id"],
                "type": stat["type"],
                "nodes_visited": stat["nodes_visited"],
                "segments_scanned": stat.get("segments_scanned"),
            })
    summary = {
        "label": label,
        "engine": "new_fee_tick_fenwick" if engine_cls is NewEngine
        else "legacy_segment_scan",
        "events": len(events),
        "positions": len(engine.positions),
        "liq_coords": len(engine.coords),
        "fee_coords": len(
            engine.fee_ticks if hasattr(engine, "fee_ticks") else engine.coords
        ),
        "settle_calls": len(settles),
        "settle_nodes_max": max(nodes, default=0),
        "settle_nodes_avg": round(sum(nodes) / len(nodes), 2) if nodes else 0,
        "settle_nodes_total": sum(nodes),
        "target_settles": target_stats,
    }
    if hasattr(engine, "fee_segments_scanned"):
        segs = [s["segments_scanned"] for s in settles]
        summary["settle_segments_max"] = max(segs, default=0)
        summary["settle_segments_avg"] = (
            round(sum(segs) / len(segs), 2) if segs else 0
        )
        summary["settle_segments_total"] = sum(segs)
    # 完整回放用于结果一致性断言
    full = engine_cls(events).replay()
    return summary, full, per_event


def _assert_same_result(left, right):
    """关键业务结果一致性：计数、claim 实付、期末分数余额、汇总。"""
    assert left["accepted_count"] == right["accepted_count"]
    assert left["rejected_count"] == right["rejected_count"]
    lp = [
        (p["position_id"], p["owner"], p["liquidity"],
         p["unclaimed"]["token0"]["fraction"],
         p["unclaimed"]["token1"]["fraction"])
        for p in left["final_positions"]
    ]
    rp = [
        (p["position_id"], p["owner"], p["liquidity"],
         p["unclaimed"]["token0"]["fraction"],
         p["unclaimed"]["token1"]["fraction"])
        for p in right["final_positions"]
    ]
    assert lp == rp
    for tok in ("token0", "token1"):
        assert (
            left["summary"]["charged_total"][tok]
            == right["summary"]["charged_total"][tok]
        )
        assert (
            left["summary"]["paid_total"][tok]
            == right["summary"]["paid_total"][tok]
        )
        assert (
            left["summary"]["unclaimed_total"][tok]["fraction"]
            == right["summary"]["unclaimed_total"][tok]["fraction"]
        )
    la = [
        (r["seq"], r["status"], r.get("error_code"), r.get("amount_paid"))
        for r in left["results"]
    ]
    ra = [
        (r["seq"], r["status"], r.get("error_code"), r.get("amount_paid"))
        for r in right["results"]
    ]
    assert la == ra


def run():
    parser = argparse.ArgumentParser()
    parser.add_argument("--json", action="store_true", help="输出 JSON")
    args = parser.parse_args()

    scenarios = []
    # 场景 A：稀疏入账的宽仓，窄仓密度分三档
    for n_narrow in (100, 400, 1600):
        scenarios.append((
            f"A 稀疏宽仓 (窄仓={n_narrow}, fee tick=16)",
            sparse_wide_scenario(n_narrow=n_narrow, fee_ticks=8),
            ("W",),
        ))
    # 场景 B：密集入账的交叠仓，fee 档位数分三档（规模选取保证压缩下标
    # popcount 严格递增，让 O(log F) 的访问增长形态可见）
    for n_fee in (100, 300, 700):
        scenarios.append((
            f"B 密集交叠仓 (仓位=101, fee tick={n_fee})",
            dense_overlap_scenario(n_positions=100, n_fee_ticks=n_fee),
            ("MEAS", "O0"),
        ))

    report = []
    for label, events, targets in scenarios:
        old_sum, old_full, old_events = _summarize(
            label, events, LegacyEngine, targets
        )
        new_sum, new_full, new_events = _summarize(
            label, events, NewEngine, targets
        )
        _assert_same_result(old_full, new_full)
        report.append({
            "scenario": label,
            "legacy": old_sum,
            "new": new_sum,
            "speedup_max_visit": round(
                old_sum["settle_nodes_max"] / new_sum["settle_nodes_max"], 2
            ) if new_sum["settle_nodes_max"] else None,
        })

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
        return

    for item in report:
        old, new = item["legacy"], item["new"]
        print("=" * 78)
        print(item["scenario"])
        print(
            f"  开仓边界压缩坐标数: {old['liq_coords']} | "
            f"不同 fee tick 数: {new['fee_coords']}"
        )
        print("  单仓结算索引访问（每次结算）:")
        if "settle_segments_max" in old:
            print(
                f"    [旧] 扫描压缩段: 最大 {old['settle_segments_max']} / "
                f"均值 {old['settle_segments_avg']} / "
                f"累计 {old['settle_segments_total']}"
            )
        print(
            f"    [旧] BIT 索引项: 最大 {old['settle_nodes_max']} / "
            f"均值 {old['settle_nodes_avg']} / "
            f"累计 {old['settle_nodes_total']}"
        )
        print(
            f"    [新] BIT 索引项: 最大 {new['settle_nodes_max']} / "
            f"均值 {new['settle_nodes_avg']} / "
            f"累计 {new['settle_nodes_total']}"
        )
        print("  目标仓单次结算明细:")
        for old_t, new_t in zip(old["target_settles"], new["target_settles"]):
            seg = (
                f"，扫段 {old_t['segments_scanned']}"
                if old_t.get("segments_scanned") is not None else ""
            )
            print(
                f"    seq={old_t['seq']} {old_t['position_id']} "
                f"{old_t['type']}: 旧 {old_t['nodes_visited']} 索引项{seg} "
                f"-> 新 {new_t['nodes_visited']} 索引项"
            )
        print(
            f"  最大单次访问量比值(旧/新): {item['speedup_max_visit']}x；"
            f"两引擎逐笔实付与期末余额: 一致"
        )
    print("=" * 78)


if __name__ == "__main__":
    run()
