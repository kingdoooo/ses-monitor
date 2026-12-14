# 月费估算

> 按**日发 5 万封（月 150 万封）**、单 Region 估算，价格取自 2026-12-11 的 AWS 公开价格页（Firehose 用的是 us-east-1 示例价，其他 Region 以价格页为准）。**不含 SES 发信本身的费用。** 实际费用以 AWS Pricing Calculator 和账单为准。

## 基础档（所有客户）

| 项目 | 计算 | 约每月 |
|---|---|---|
| VDM（SES deliverability） | 按量 $0.07 / 千封 × 1,500 千封；**已购买 SES Essentials / Pro / Enterprise 套餐的客户已包含** | $105（套餐客户 $0） |
| Firehose 摄入 | 每封约 3 个事件（Send、Delivery、部分 Open / Click）= 450 万条；每条按 5KB 计费 ≈ 21.5 GB × $0.029 | $0.6 |
| S3 存储 | GZIP 后约 1 GB / 月，保留 400 天约 13 GB × $0.023 | $0.3 |
| Athena | 日报每天扫描不到 1 GB；Athena 按扫描量 $5 / TB，单条查询最少按 10 MB 计 | < $1 |
| Lambda、EventBridge Scheduler、CloudWatch Logs | 每天几次调用 | < $1 |
| CloudWatch 告警 | 4 个 × $0.10 | $0.4 |
| SNS 邮件通知 | 免费额度内 | $0 |
| **合计** | | **约 $3（已有 SES 套餐）/ 约 $108（VDM 按量）** |

VDM 是这套方案里最贵的一项，也是 ISP 维度数据的唯一来源。不开 VDM 时，事件管道、Athena 和告警照常工作，但 VDM 导出会失败并触发导出告警，日报和看板里 VDM 那部分没有数据（未实测）。

## 可选：Grafana

| 方式 | 计费 | 例子 |
|---|---|---|
| Amazon Managed Grafana | 每个活跃编辑者 / 管理员 $9，每个活跃查看者 $5（按工作区按月） | 1 编辑 + 5 查看 = $34 |
| 已有的自建 Grafana | 只有 Athena 查询费 | 约 $0 |

## 可选：Amazon Quick

| 档位 | 计费 | 例子 |
|---|---|---|
| Quick-BI（只有看板） | Author $24、Reader $3（每人每月）；SPICE 每个 Author 含 10 GB（主 Region），超出 $0.38 / GB·月。不开 Pro 用户、Topic 问答、看板问答时**没有** $250 账号费 | 1 Author + 5 Reader = $39 |
| Quick-AI（Topic + Space + agent） | Quick 套餐 Essentials $3 / Professional $20 / Enterprise $40（每人每月），**另加每账号每月 $250**；超出套餐的 agent 时长 $3 / 小时 | 1 Enterprise + 5 Professional = $390 |

- 数据集是按天预聚合的，本方案的 SPICE 用量远小于 1 GB。
- Quick 的主 Region 和 SES 所在 Region 不同时，SES 所在 Region 默认没有 SPICE 容量，要先购买（1 GB 一个月 $0.38），或者改用直连查询。
- Quick 的 Enterprise 试用：30 天、最多 25 人、免基础费，**到期后自动转为 Enterprise 付费**，演示前要先定好到期前取消。

## 来源

- [Amazon SES pricing](https://aws.amazon.com/ses/pricing/) — VDM 每千封 $0.07（0–1000 万封 / 月），套餐包含 VDM
- [Amazon Data Firehose pricing](https://aws.amazon.com/firehose/pricing/) — Direct PUT 按 5KB 向上取整、首 500 TB $0.029 / GB（示例）
- [Amazon Managed Grafana pricing](https://aws.amazon.com/grafana/pricing/)
- [Amazon Quick pricing](https://aws.amazon.com/quick/pricing/)、[Quick Sight pricing](https://aws.amazon.com/quick/quicksight/pricing/)
