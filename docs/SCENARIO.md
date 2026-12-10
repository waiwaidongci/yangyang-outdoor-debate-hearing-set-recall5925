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
