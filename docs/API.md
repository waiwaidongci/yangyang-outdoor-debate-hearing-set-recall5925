# HTTP 接口

| 方法 | 路径 | 响应 |
| --- | --- | --- |
| GET | /health | 数据库就绪状态与 WAL 模式 |
| GET | /v1/actions | 可执行的业务动作名 |
| POST | /v1/actions/{action} | 执行 JSON 对象并返回 result 及 replayed |
| GET | /v1/audit?limit=25 | 最近已提交动作，limit 可取 1–100 |

POST 请求使用 application/json 和固定 Content-Length，最多 256 KiB。错误返回
`{"error":{"code":"…","message":"…"}}`。400 表示请求格式错误，404 表示路由或动作
不存在，409 表示状态冲突，422 表示业务参数非法，503 表示暂时不可用。

只有明确声明可重放的动作才使用 Idempotency-Key。业务读取始终重新读取状态或权限。
审计接口只返回动作、时间和输入摘要。

## 联检抽签（joint-draw）

收场联检使用固定的十二个等可能签号。场务提交本场待检机号与各自出厂批次：

```json
{
  "session": "jx-closing",
  "machines": [
    {"id": "rcv-01", "batch": "B1"},
    {"id": "rcv-02", "batch": "B1"},
    {"id": "rcv-03", "batch": "B2"},
    {"id": "rcv-04", "batch": "B3"}
  ],
  "allowed_pairs": [["rcv-01", "rcv-02"]]
}
```

`machines` 也接受 `["机号", ...]` 加顶层 `batches: {机号: 批次}` 的形状；
`allowed_pairs` 可省略（省略时任意两台不同机器都算能同架），用于表达测试架空位/
插座限制。机号与批次允许中文短标识。

| 动作 | 用途 |
| --- | --- |
| `plan-joint-draw`（别名 `preview-joint-draw` 等） | 只计算并返回整本签、0–12 档可行性与成本表，不落库；凑不出签本时返回 `status:"impossible"` 报告 |
| `create-joint-draw`（别名 `open-joint-draw`、`joint-draw` 等） | 计算、选定实际签本并持久化本场；凑不出公平签本时返回 422 `joint_draw_unavailable`，消息含“这场开不了签”；同一 `session` 同载荷重放返回原签单，换载荷返回 409 `joint_session_conflict` |
| `inspect-joint-draw`（别名 `query-joint-draw`、`joint-draw-sheet` 等） | 回读签单、每批红签数/暂扣数、已登记灯色、已摸签与剩余签号；并发查单走 WAL 短事务 |
| `draw-joint-slip`（别名 `pick-joint-slip`） | 登记摸签；不带 `slip_no` 时在剩余签号中等可能选取（可传 `seed` 复现），带 `slip_no` 为指定摸签；重复登记同一签号幂等返回 |
| `register-lamp-color`（别名 `record-lamp-color`、`register-lamp-result` 等） | 按 `slip_no` 登记实测灯色 `red`/`green`（也接受 `true/false`、`红/绿` 等写法）；同签同色幂等，异色 409 `lamp_color_conflict`；不校验时间先后，晚到记录同样计入 |
| `register-lamp-records`（别名 `record-lamp-results`） | 一次提交多条灯检记录（含晚到补录），同一事务落库 |
| `review-batch-inbound`（别名 `inspect-batch-inbound`、`batch-inbound-review`） | 按全部已登记灯色枚举“全好 / 某一批整批坏”的相容情形，给出可入库批次、嫌疑批次，以及唯一嫌疑时是 `confirmed_bad`（确定坏了）还是 `unverified`（尚未验过） |
| `list-lamp-records` / `list-joint-draws` | 灯检事件历史与本场列表 |

签单响应关键字段：

- `slips`：实际使用的十二签，每项含 `slip_no`（1–12）、`pair`、`pair_id`、`batches`
  （该签两台机器涉及的去重批次）。每台机器在 `fairness.appearance_counts` 中露面次数相同。
- `tiers`（亦名 `tier_table`/`levels`）：`tier` 为保证每个坏批至少亮红的签数档（0–12）；
  `achievable` 表示是否存在满足公平性的签本；`min_worst_withhold` 是该档下按暂扣最多的
  坏批计算、所有公平签本中最小的批次暂扣计数（每个红签分别计数，同一批次跨签可重复计）；
  `marginal_withhold` 是相对上一档的增量；`book` 是达到该档最优成本的签本。
- `batch_readbacks`：对每个假定坏批回读 `red_slip_count`、`red_slip_numbers`、
  `withhold_count` 及逐红签的 `red_slips`（含 `withheld_batches` 与 `withhold_units`）。
- `selected`：实际签本的多重集、`pareto_optimal`、候选签本数与帕累托前沿大小；
  `pareto_front` 列出全部非支配公平签本的逐批 `reds`/`withholds` 向量。选定规则为先最大化
  最难查出批次的红签下限，再最小化最坏暂扣、总暂扣与确定性的均衡/字典序 tie-break；
  任何被其他公平签本在“每批红签不少、暂扣不多且至少一处更好”支配的签本都不会被选用。

入库判定中，批次 `b` 可入库当且仅当“`b` 为整批坏”的假设与全部灯色不符；所有灯色为绿且
某批从未被已登记签位碰到时，该批状态为 `unverified`；出现红灯且唯一相容坏批时为
`confirmed_bad`；灯色与模型矛盾时 `verdict:"contradictory"` 且不放行任何批次。

`fixtures/joint-draw.json` 是可回放的端到端样例：

```sh
python3 -m service --db state/joint-demo.sqlite3 demo --scenario fixtures/joint-draw.json
```
