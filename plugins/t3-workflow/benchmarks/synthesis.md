# 盲审综合报告

## 胜出方案

| 候选 | 理由 |
| --- | --- |
| candidate-a | 共享事务覆盖所有写入口，兼容旧版。 |

## 候选摘要

| 候选 | SHA-256 |
| --- | --- |
| candidate-a | 663f3c26adba37a8b178d18d1f94b022d81b95264a3cd4789ab7a8e18dcb1bca |
| candidate-b | 786a9e782d433d0f3ff30530fc43a74e389085ecaeb78cf27bfbcb252230c638 |
| candidate-c | 82f4c3eaf847b7f7f7f97bc9a5763767d19b5e5f6e6a1db0b7b30963343d79a4 |

## 事实核验

| ID | 候选 | 主张 | 状态 | 证据 |
| --- | --- | --- | --- | --- |
| F1 | candidate-a | 共享事务 | CONFIRMED | src/store.py:12 |
| F2 | candidate-b | 存在超时检查 | CONFIRMED | src/store.py:13 |
| F3 | candidate-c | 仅单线程写入 | REFUTED | src/store.py:14 |

## 十二维比较

| 维度 | candidate-a | candidate-b | candidate-c |
| --- | --- | --- | --- |
| architecture&#95;fit | strong — 单写入口 | acceptable — 需新增写路径 | weak — 保留双写 |
| ssot&#95;invariants | strong — 唯一真源 | acceptable — 派生结果可重建 | weak — 旧值优先级不明 |
| hidden&#95;callers | strong — 覆盖 CLI | acceptable — 漏掉 CLI | weak — 覆盖 CLI |
| migration&#95;compat | strong — 兼容旧条目 | acceptable — 需迁移 | weak — 回滚可能丢值 |
| real&#95;entrypoint&#95;tests | strong — 覆盖批量重试 | acceptable — 仅单元测试 | weak — 有迁移演练 |
| abstraction&#95;restraint | strong — 复用解析器 | acceptable — 新增队列 | weak — 引入转换层 |
| prd&#95;scope&#95;fidelity | strong — 符合验收 | acceptable — 延后导入 | weak — 未覆盖失败提示 |
| rollback&#95;viability | strong — 可回退旧版 | acceptable — 需回滚队列 | weak — 字段冲突 |
| unique&#95;risks | strong — 无重复写 | acceptable — 可检测超时 | weak — 存在覆盖风险 |
| key&#95;assumptions | strong — 已有事务 | acceptable — 依赖后台服务 | weak — 假设单线程 |
| dependency&#95;order | strong — 先读后写 | acceptable — 先部署服务 | weak — 先迁移 |
| failure&#95;recovery&#95;acceptance | strong — 重试无重复 | acceptable — 重试有时限 | weak — 部分失败需人工处理 |

## 未选方案

| 候选 | 原因 |
| --- | --- |
| candidate-b | 队列增加运维成本 |
| candidate-c | 多写者冲突 |

## 采纳项

| 来源 | 补足缺口 | 证据ID | 引文 | 与胜出架构兼容 |
| --- | --- | --- | --- | --- |
| candidate-b | 补足超时检测 | F2 | 超时检查 | true |

## 未采纳项

| 来源 | 建议 | 原因 |
| --- | --- | --- |
| candidate-c | 双写 | 违反唯一真源 |

## 待决问题

—

## 产品决策

—
