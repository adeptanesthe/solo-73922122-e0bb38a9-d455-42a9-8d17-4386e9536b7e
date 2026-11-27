# 集中流动性单池手续费回放服务

做市商转让集中流动性（Uniswap V3 风格）仓位时，需要核清每笔手续费还剩多少、
归谁领取。本服务用 FastAPI 从**空池**按序回放一段单池合成流水，精确复现
开仓、增减整数流动性、转让、领取与按价格档（tick）拆好的单币手续费全过程。

## 业务规则

1. **整数最小单位记账**：流动性与手续费金额都是非负整数；手续费以最小单位整数入账。
2. **按在档流动性比例精确分摊**：某 tick 入账一笔手续费时，按当时所有覆盖该 tick
   的仓位流动性占比分配。全程使用 `Fraction` 精确分数，无浮点误差。
3. **左闭右开区间**：仓位覆盖 `[tick_lower, tick_upper)`，tick 等于 `tick_upper`
   时该仓不参与分摊。
4. **入账不扫仓位**：手续费只在手续费索引上做一次单点 Fenwick 更新
   （O(log F)，F 为不同手续费 tick 数），各仓在被触碰或出报表时才按
   `L × (区间 fee growth 增量)` 惰性结算到汇总，不存在逐仓扫描。
5. **单仓结算次线性**：手续费索引与开仓边界解耦，只按 fee 事件实际出现过的
   整数 tick 做坐标压缩；单仓结算用两次前缀和求仓位区间内的手续费分数之和，
   访问 O(log F) 个索引项，不扫描仓位区间内从未入账的档位，也不受窄仓边界
   密度影响。
5. **减仓到零保留未领额**：`modify` 到 0 或 `close` 只撤流动性，仓位记录与未领手续费
   原样保留；之后重新加流动性不追溯撤仓期间的旧账。
6. **转让随仓交接**：`transfer` 只更换持有人，未领额整体交给新持有人，原持有人再领取
   会被拒绝。
7. **领取只付整数部分**：仅当前持有人可领取，实付为未领额向下取整的整数部分，
   最小单位以下的零头（分数部分）留在仓位继续累积。
8. **拒绝不变更状态**：任何被拒绝的事件（非持有人、仓位不存在、该档无流动性等）
   都不会改动余额，响应中携带拒绝原因。

## 事件类型

`POST /api/v1/replay` 的 `events` 按时间顺序逐条处理：

| type | 必填字段 | 说明 |
|---|---|---|
| `open` | `position_id`, `owner`, `tick_lower`, `tick_upper`, `liquidity` | 开仓，流动性须为正整数，`tick_lower < tick_upper` |
| `modify` | `position_id`, `liquidity` | 调整为指定整数流动性（可增减，可为 0） |
| `close` | `position_id` | 流动性撤到 0，仓位与未领额保留 |
| `transfer` | `position_id`, `new_owner` | 更换持有人，未领额随仓交接 |
| `claim` | `position_id`, `owner`, `token` | 持有人领取该 token 手续费的整数部分 |
| `fee` | `tick`, `token`, `amount` | 在某 tick 入账一笔单币手续费（token 取 `0`/`1`） |

拒绝错误码：`INVALID_EVENT`、`UNKNOWN_EVENT_TYPE`、`POSITION_EXISTS`、
`POSITION_NOT_FOUND`、`NOT_HOLDER`、`NO_LIQUIDITY`。

未领额以精确分数返回，例如 `"20/3"`，同时给出 `numerator`、`denominator`
与 `integer_floor`（可领取的整数部分）。

## 快速开始（Docker Compose）

```bash
docker compose up --build
# 服务监听 http://localhost:8000，交互式文档：/docs
```

## 直接运行（无 Docker 时）

```bash
python3 -m pip install -r requirements.txt
python3 -m uvicorn app.main:app --host 0.0.0.0 --port 8000
```

## API 调用示例

健康检查：

```bash
curl http://localhost:8000/health
# {"status":"ok"}
```

回放示例流水（文件见 `examples/`）：

```bash
# 基础示例：开仓 / 分摊 / 转让 / 拒绝领取 / 清零
curl -s -X POST http://localhost:8000/api/v1/replay \
  -H 'Content-Type: application/json' \
  --data @examples/sample_events.json

# 稀疏入账的宽仓：1 个宽仓 + 400 个窄仓，手续费只落在 16 个 tick
curl -s -X POST http://localhost:8000/api/v1/replay \
  -H 'Content-Type: application/json' \
  --data @examples/sparse_wide_positions.json

# 密集入账的交叠仓：101 个互相交叠的仓位，手续费落在 300 个 tick
curl -s -X POST http://localhost:8000/api/v1/replay \
  -H 'Content-Type: application/json' \
  --data @examples/dense_overlap_positions.json
```

内联最小示例——两个同档仓位按 1:2 分摊 10 个最小单位，各自只能领取整数部分：

```bash
curl -s -X POST http://localhost:8000/api/v1/replay \
  -H 'Content-Type: application/json' \
  -d '{
    "events": [
      {"type": "open", "position_id": "A", "owner": "alice",
       "tick_lower": 0, "tick_upper": 10, "liquidity": 1},
      {"type": "open", "position_id": "B", "owner": "bob",
       "tick_lower": 0, "tick_upper": 10, "liquidity": 2},
      {"type": "fee", "tick": 5, "token": 0, "amount": 10},
      {"type": "claim", "position_id": "A", "owner": "alice", "token": 0},
      {"type": "claim", "position_id": "B", "owner": "bob", "token": 0}
    ]
  }'
```

返回要点：A 实付 `3`（零头 `1/3` 留存），B 实付 `6`（零头 `2/3` 留存），
`charged_total = paid_total + unclaimed_total` 守恒。

Python 调用：

```python
import requests

resp = requests.post(
    "http://localhost:8000/api/v1/replay",
    json={"events": [...]},
    timeout=10,
)
for item in resp.json()["results"]:
    if item["status"] == "accepted" and item["event"]["type"] == "claim":
        print(item["position_id"], "实付", item["amount_paid"])
    elif item["status"] == "rejected":
        print("拒绝", item["seq"], item["error_code"], item["error"])
```

## 响应结构

- `results[]`：与入参等长、同序。每条含 `seq`、`status`（`accepted`/`rejected`）、
  原 `event`；领取事件含 `amount_paid` 与 `remaining_unclaimed`，
  拒绝事件含 `error_code` 与 `error`。
- `final_positions[]`：各仓位期末持有人、流动性与两个 token 的精确未领额。
- `summary`：入账总额、实领总额、未领总额（分数）及仓位计数。

## 手续费索引与单仓结算复杂度

引擎维护两棵互相解耦的 Fenwick 树：

| 索引 | 压缩坐标 | 语义 | 用途 |
|---|---|---|---|
| 流动性树 | 全部开仓边界 | 差分数组，区间加 / 点查询 | 入账时取在档流动性 |
| 手续费树（每个 token 一棵） | **fee 事件实际出现过的整数 tick** | 点更新 / 前缀和 | 结算时求仓位区间内手续费分数之和 |

* **空间**：手续费索引尺寸 F 只随 fee 事件中不同整数 tick 的数量增长，
  与开仓边界数量（窄仓密度）无关；从未入账的档位不占任何索引项。
* **入账**：一次 `fee` 事件 = 流动性单点查询 + 手续费索引单点更新，O(log F)，
  不扫描仓位。
* **单仓结算**：区间 `[tl, tu)` 的 fee growth =
  `prefix(tu) − prefix(tl)`，两次前缀和、O(log F) 个索引项，
  相对手续费档位数为次线性；求和只包含落在仓位区间内的手续费 tick，
  左闭右开与仓位区间语义一致。
* 分摊仍按入账当时的在档流动性以 `Fraction(amount, active_liquidity)`
  精确记账；增减仓前按旧流动性结算，复仓不补记清零期间手续费，
  转让后未领额由新持有人承接，语义与旧实现完全一致。

### 优化前后对比（基准脚本实测）

```bash
python3 -I bench/run_benchmark.py          # 控制台表格
python3 -I bench/run_benchmark.py --json   # 机器可读
```

脚本在每组场景下同时跑新旧两条引擎，断言逐笔 accepted/rejected、claim
实付、期末分数余额与汇总完全一致后，再比较单仓结算访问的索引项数。
代表性结果（单仓一次结算实际触达的 BIT 索引项）：

| 场景 | 旧：扫描压缩段 | 旧：BIT 索引项 | 新：BIT 索引项 |
|---|---:|---:|---:|
| 稀疏宽仓，100 窄仓 / 16 fee tick（宽仓 claim） | 400 | 1470 | 2 |
| 稀疏宽仓，1600 窄仓 / 16 fee tick（宽仓 claim） | 6400 | 36230 | 2 |
| 密集交叠仓，100 fee tick（测量仓 claim） | 200 | 832 | 12 |
| 密集交叠仓，300 fee tick（测量仓 claim） | 2 | 8 | 14 |
| 密集交叠仓，700 fee tick（测量仓 claim） | 2 | 8 | 14 |

* 稀疏宽仓：fee tick 数不变时，新引擎访问量恒定，旧引擎随窄仓边界线性恶化；
* 密集交叠仓：fee 档位数扩大 7 倍，新引擎访问量仅 12 → 14（O(log F)），
  确定性对数上界由 `tests/test_fee_index_equivalence.py` 中的
  `test_fee_fenwick_range_sum_is_logarithmic` 守护。
* 旧引擎冻结在 `bench/engine_legacy.py`，仅用于基准与差分对照，不参与服务运行。

## 测试

```bash
python3 -m pip install -r requirements.txt -r requirements-dev.txt
python3 -m pytest
```

覆盖：比例精确分摊、左闭右开边界、零头留存与凑整再领、减仓/清仓保留未领额、
转让交接与原持有人拒绝、无流动性拒绝、参数校验、手续费守恒不变量、API 层、
新旧引擎随机流水差分等价、手续费索引空间边界与 O(log F) 复杂度守护等。

## 目录结构

```
app/            FastAPI 应用与回放引擎（engine.py 为核心，纯标准库数据结构）
tests/          pytest 自测（含新旧引擎差分等价与复杂度守护）
bench/          基准脚本、场景生成器与冻结的旧引擎副本（不参与服务运行）
examples/       可直接 curl 的示例流水（含稀疏宽仓 / 密集交叠仓两组）
Dockerfile / docker-compose.yml
```
