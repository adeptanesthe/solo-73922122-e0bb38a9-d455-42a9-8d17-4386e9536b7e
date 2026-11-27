"""生成 examples/ 下可直接 POST 的合成流水 JSON。

运行：python3 -I bench/generate_example_payloads.py
"""

from __future__ import annotations

import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from bench.scenarios import dense_overlap_scenario, sparse_wide_scenario  # noqa: E402

EXAMPLES = Path(__file__).resolve().parent.parent / "examples"


def main() -> None:
    sparse = sparse_wide_scenario(n_narrow=400, fee_ticks=8)
    dense = dense_overlap_scenario(n_positions=100, n_fee_ticks=300)
    (EXAMPLES / "sparse_wide_positions.json").write_text(
        json.dumps({"events": sparse}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    (EXAMPLES / "dense_overlap_positions.json").write_text(
        json.dumps({"events": dense}, ensure_ascii=False, indent=2) + "\n",
        encoding="utf-8",
    )
    print(f"wrote {EXAMPLES / 'sparse_wide_positions.json'} ({len(sparse)} events)")
    print(f"wrote {EXAMPLES / 'dense_overlap_positions.json'} ({len(dense)} events)")


if __name__ == "__main__":
    main()
