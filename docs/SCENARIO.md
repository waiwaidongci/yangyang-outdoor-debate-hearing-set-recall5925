# 社区户外听审会的收听接收器与底座组合的操作演示

在工程根目录对新库运行 `python3 -m service --db state/demo.sqlite3 demo`。输出逐步列出结构化响应。使用 `python3 -m service actions` 获取其余操作，`recall-hearing-pairs` 是一个可单独调用的业务入口。按下表准备前置状态后，再执行该动作。

| 步骤 | 动作 | 核对字段或状态 |
| --- | --- | --- |
| 1 | `stage-hearing-inventory` | `accepted` |
| 2 | `publish-hearing-inventory` | `version` |
| 3 | `measure-hearing-kit-stock` | `revision`、`incident_count` |
| 4 | `recall-hearing-pairs` | `status`、`revision` |
| 5 | `measure-hearing-kit-stock` | `revision`、`opened` |
| 6 | `diagnose-incidents` | `incident_count` |
| 7 | `release-hearing-set` | HTTP 409 |
| 8 | `recall-hearing-pairs` | `status`、`options` |
| 9 | `measure-hearing-kit-stock` | `revision`、`closed` |
| 10 | `compare-invariant-residuals` | `changed_rule_count` |
| 11 | `recall-hearing-pairs` | `status`、`revision` |
| 12 | `release-hearing-set` | `status`、`revision` |
| 13 | `inspect-release` | `current_validity` |

## 联检抽签样例

收场接收器联检使用独立的 `fixtures/joint-draw.json`，对新库运行：

```sh
python3 -m service --db state/joint-demo.sqlite3 demo --scenario fixtures/joint-draw.json
```

该序列提交四台待检机与三个出厂批次（两台同批、另两台各一批），依次核对：`plan-joint-draw`
给出 `max_guaranteed_reds=6` 与 0–12 档成本表；`create-joint-draw` 落定实际签本
（1–6 号为同批两台、7–12 号为两个单批各一台）；`draw-joint-slip` 登记摸签；
`register-lamp-records` 一次补录十二签灯色（1–6 红、7–12 绿，对应第一个批次整批坏）；
`review-batch-inbound` 判定该批 `confirmed_bad`、其余两批可入库。随后第二个场次只登记
7–12 号绿灯，唯一嫌疑批次被判为 `unverified`（尚未验过）。五台机器无法把 24 次露面
平均分给五台，`create-joint-draw` 按 422 拒绝并提示“这场开不了签”。HTTP 调用样例见
[examples/joint-draw.http](../examples/joint-draw.http)，字段契约见 [API.md](API.md#联检抽签joint-draw)。
