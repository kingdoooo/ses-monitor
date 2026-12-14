# ses-monitor：Amazon SES 送达监控

把 Amazon SES 的发信事件和 Virtual Deliverability Manager（VDM）指标存进你自己账号的 S3，用 Athena 查询；每天发一封邮件日报，退信率 / 投诉率接近 SES 审查线时告警；可选接 Grafana 或 Amazon Quick 看板，Quick 还可以加一个结合运维手册回答问题的 chat agent。

- 一个必选的 CloudFormation 模板（base 栈），控制台上传即可部署；看板是可选的附加模板。
- 时效是天级（日报、看板），实时部分只有 CloudWatch 告警。全部日期按 UTC。
- 日报不调用 LLM：异常判断是固定规则，数字可复现。

> 状态：PoC。验收项已在 sandbox 账号全部通过（2026-12-13），sandbox 资源已删除。之后经过 16 轮对抗式代码审查（2026-12-14，结论 PASS），审查期间的改动只有离线测试，见[已知限制](#已知限制)。

## 功能

| 功能 | 必选 / 可选 | 说明 |
|---|---|---|
| SES 事件入库 | 必选 | 给你指定的一个或多个 configuration set 加 Firehose 事件目标，10 种事件（Send、Delivery、Bounce、Complaint、Open、Click、Reject、DeliveryDelay、RenderingFailure、Subscription）以 GZIP JSON Lines 落到 S3，按天分区 |
| 打开 / 点击事件 | 可选，默认开 | `CollectOpenClickEvents`。邮件还没开跟踪时，打开它会让 SES 改写邮件（插跟踪图片、把链接改成经 SES 跳转），App 深链可能失效；已经开了跟踪时不会再改变邮件。部署前先确认现状，见[部署前检查](#1-部署前检查) |
| VDM 每日导出 | 必选（账号要开 VDM） | 每天导出 ISP / 发件身份 / configuration set 三个维度的日指标；首次运行回填最近 28 天，之后缺哪天补哪天，每天再补导一次 |
| VDM 逐封抽样导出 | 可选，默认关 | `ExportVdmMessages`；日发过万时只是 1 万条随机抽样，逐封明细以 SES 事件为准 |
| Athena 表和保存的查询 | 必选 | Glue 表 `ses_events` / `vdm_metrics` / `vdm_messages`（分区投影），8 条带参数的保存查询，控制台弹窗填日期 |
| 每日邮件日报 | 必选 | HTML 邮件：结论、异常、28 天趋势、按维度 Top 10、退信原因 Top 5、互动；可选周报、示例地址打码 |
| 告警 | 必选（邮件通知可选） | `Reputation.BounceRate` ≥ 4%、`Reputation.ComplaintRate` ≥ 0.08%（SES 审查线 5% / 0.1% 的 80%，可改），导出 / 日报 Lambda 失败也告警，经 SNS 发邮件 |
| Grafana 看板 | 可选 | 5 个看板（总览、分维度、退信与投诉、互动、说明），只读角色 + 专用 workgroup；支持 Amazon Managed Grafana、AWS 上自建、AWS 之外经 IAM Roles Anywhere |
| Quick 看板（BI 档） | 可选 | 同样 5 个 Tab，深色主题；SPICE 每天刷新或直连 Athena；支持跨账号；不开问答，没有 $250 账号费 |
| Quick AI 档 | 可选，**有 $250/月账号费** | 加 Topic（自然语言问数）、Space、已发布的 chat agent（运维手册写进 agent 指令）、可选每日 Routine |

## 架构

```mermaid
flowchart LR
  App["发信应用"] -->|"SendEmail，走 configuration set"| SES["Amazon SES"]
  SES -->|"事件目标"| FH["Amazon Data Firehose"]
  FH --> S3E[("S3 ses-events/dt=日期/")]
  SES -.->|"VDM 指标，经导出任务"| EXP["VDM 导出 Lambda<br/>每天 UTC 00:20，06:20 补导"]
  EXP --> S3V[("S3 ses-vdm/metrics/维度/dt=日期/")]
  S3E --> ATH["Glue 表 + Athena workgroup"]
  S3V --> ATH
  ATH --> RPT["日报 Lambda<br/>EventBridge Scheduler"]
  RPT -->|"SES 发信"| MAIL["日报收件人"]
  ATH --> SQ["Athena 保存的查询"]
  ATH --> GF["Grafana<br/>只读角色"]
  ATH --> QK["Amazon Quick<br/>看板 / Topic / Agent"]
  CW["CloudWatch 告警<br/>SES 信誉指标、Lambda 错误"] --> SNS["SNS 邮件"]
```

| 部分 | 怎么做的 |
|---|---|
| 存储 | 一个 S3 bucket：Block Public Access 全开、只允许 TLS、SSE-S3（可选自带 KMS 密钥）、开版本控制。原始事件和 VDM 文件 `RetentionDays`（默认 400）天后删除，Athena 查询结果 7 天后删除 |
| SES 事件 | Firehose 缓冲 300 秒，按到达日期分区（`dt`）。不修改发件身份的默认 configuration set；只有走了接入的 configuration set 的邮件才有事件 |
| VDM 导出 | VDM 的导出任务只能写到 SES 管理的临时 bucket，Lambda 下载后拷进你的 bucket；串行建任务，有时间预算，没导完就算失败（触发告警），下一次运行接着补 |
| 日报 | 先列出已导出的 VDM 文件、再查询，VDM 数字来自一条 `GROUPING SETS` 查询（只扫描一次）；某个维度某天的文件缺失时标「数据不完整」，不下「无异常」的结论；不读快要被生命周期删除的日期；按事件时间统计的部分会多读前一天的分区（Firehose 按文件里最早一条记录的到达时间分区） |
| 告警 | CloudWatch 告警看 SES 账号级信誉指标（和 SES 审查用的是同一个指标），不依赖本方案的数据管道 |
| Grafana | base 栈建只读角色（可选 External ID）和带标签的 Athena workgroup；Grafana 用自己的角色扮演它，不需要长期 Access Key |
| Quick | quick 栈建数据源、数据集（按天预聚合，加最近 90 天退信 / 投诉明细）、看板；跨账号时 Quick 账号的角色再扮演 base 栈里的数据访问角色，查询和 Athena 费用都在 SES 账号 |

## 部署

详细步骤、全部参数和每一步的原因见 **[部署指南](docs/deploy-guide.md)**。下面是最短路径。

### 1. 部署前检查

- 部署到**实际发信的 Region**，多个 Region 发信就每个 Region 部署一套。
- 发件身份已验证，账号已离开 SES sandbox，已开 VDM（ISP 维度只有 VDM 有）。
- 要监控的邮件走 configuration set（发件身份绑默认 configuration set，或发信时指定）。
- **确认这些 configuration set 现在有没有开打开 / 点击跟踪**：从它发一封测试邮件，看源码里的链接是不是指向 `awstrack.me`（或你们的自定义跳转域名）。用命令查设置的方法见部署指南第 1 节。结果决定 `CollectOpenClickEvents` 怎么填（见下面的参数表）。
- 推荐配置自定义 MAIL FROM 域名。

### 2. 构建模板

```bash
python3 scripts/build.py   # 把 src/ 的 Lambda 内联进 dist/ses-monitor-base.yaml 和 dist/ses-monitor-quick.yaml
```

### 3. 部署 base 栈

CloudFormation 控制台 → 创建栈 → 上传 `dist/ses-monitor-base.yaml`（大于 51,200 字节，控制台会自动先传到 S3）。主要参数：

| 参数 | 填什么 |
|---|---|
| `ConfigurationSetNames` | 要采集事件的 configuration set，逗号分隔，必须已存在 |
| `ReportFromAddress` / `ReportRecipients` | 日报发件人（本账号本 Region 已验证）/ 收件人，逗号分隔 |
| `ReportScheduleExpression` / `ReportScheduleTimezone` | 日报时间，必须晚于 UTC 00:20，默认 `cron(0 1 * * ? *)` / `UTC` |
| `AlarmEmail` | 告警邮箱，部署后要点 SNS 确认链接 |
| `RetentionDays` | 原始数据保留天数（含收件人地址），默认 400；按昨天出报要有完整 28 天趋势需 ≥ 30 |
| `CollectOpenClickEvents` | 是否采集打开 / 点击，默认 `true`。还没开跟踪的邮件会因此被改写，有 App 深链的设 `false`（或给深链加 `ses:no-track`）；已经开了跟踪的不受影响，设 `false` 也停不了已有的跟踪 |

勾选「可能创建 IAM 资源」和「可能需要 CAPABILITY_AUTO_EXPAND」。**以后改参数时每次都重新上传模板，不要选「使用现有模板」**（`AWS::LanguageExtensions` 会把参数固化进处理后的模板）。

等价的命令行写法（`aws cloudformation deploy` 每次都会上传模板；sandbox 验收用的是控制台，这条命令没有实测）：

```bash
aws cloudformation deploy --stack-name ses-monitor \
  --template-file dist/ses-monitor-base.yaml --s3-bucket <放模板的 bucket> \
  --capabilities CAPABILITY_IAM CAPABILITY_AUTO_EXPAND \
  --parameter-overrides ConfigurationSetNames=<configuration set> \
    ReportFromAddress=<已验证的发件地址> ReportRecipients=<收件人> AlarmEmail=<告警邮箱>
```

### 4. 部署后

1. 到告警邮箱点 SNS 确认链接。
2. 在 Lambda 控制台用测试事件 `{}` 运行一次 `<栈名>-vdm-export`，回填最近 28 天的 VDM 数据（首次约 5–10 分钟）。
3. 用 `{"mode": "daily"}` 运行一次 `<栈名>-daily-report`，立刻收到第一封日报。
4. 发一封测试邮件，约 5 分钟后事件出现在 S3。**事件不能补历史**，只从部署之后开始有。

### 5. 可选：看板

- **Grafana**：base 栈设 `EnableGrafana=true` 和 `GrafanaTrustedRoleArn`（Grafana 运行时用的角色），在 Grafana 里建 Athena 数据源（Assume Role ARN 填输出 `GrafanaRoleArn`），导入 `grafana/dashboards/` 下的 5 个 JSON。Grafana 在 AWS 之外时，用 `grafana/rolesanywhere.yaml` 配 IAM Roles Anywhere。见部署指南第 3 节。
- **Quick**：base 栈设 `QuickAccountId`，在 Quick 所在账号、同一 Region 部署 `dist/ses-monitor-quick.yaml`，选 `Tier=BI` 或 `AI`。AI 档部署后还有 3 个手动步骤（共享 agent、安装 agent、建 Routine）。见部署指南第 4 节。
- 把看板地址填进 base 栈的 `DashboardUrl`，日报里就会带上链接。

删除的顺序和注意事项（bucket 保留还是删除、AI 档的账号级费用不会随删栈停止）见部署指南第 6 节。

## 使用

### 日报

每天一封（可选每周一封周报），内容依次是：

1. **结论**：昨天的发送量、送达率、退信率、投诉率，和前 7 天日均比。
2. **异常**：账号退信率 / 投诉率超过告警阈值；或某个 ISP / 发件身份 / configuration set 本期发送量达到 `MinVolume`、且退信率 ≥ 1%（投诉率 ≥ 0.05%）并达到自身前 7 天的 2 倍以上。没有可比基线的值会点名说明只检查了绝对阈值。
3. **最近 28 天趋势**：表格加迷你图。
4. **按 ISP / 发件身份 / configuration set Top 10**：本期 vs 前 7 天。
5. **退信原因 Top 5**：按诊断码模式归并（地址换成 `***`），附最多 3 个示例收件人（`MaskAddressesInReport=true` 时打码）。
6. **互动**：按发送日统计的打开率、点击率（剔除疑似机器的和原始的）。

标题带「数据不完整」时，正文会写明缺哪个维度、哪天（例如 VDM 那天还没导出）。日报不会自动补发，漏发的那天要手工重发。

### 收到告警或日报有异常

按[运维手册](quick/runbook-zh.md)（[English](quick/runbook-en.md)）处理：两条红线、退信类型和常见诊断码、投诉反馈类型、打开率为什么不可靠、怎么追查一封邮件。AI 档的 chat agent 也会结合这份手册回答。

### Athena 保存的查询

Athena 控制台 → workgroup `<栈名>` → Saved queries。查询名称括号里按顺序列出了要填的参数，日期和文字都带单引号，例如 `'2026-12-01'`。

| 查询 | 用途 |
|---|---|
| 01 每日趋势 | 每天的发送量、送达率、退信率、投诉率（VDM） |
| 02 按维度汇总 | 按 ISP / 发件身份 / configuration set 汇总 |
| 03 退信明细 / 04 投诉明细 | 每个退信 / 投诉收件人一行，含完整诊断码 |
| 05 一封邮件的全部事件 / 06 一个收件人的全部事件 | 排查「这封信到底送没送到」 |
| 07 每日事件数 | 按到达日期、configuration set、事件类型计数 |
| 08 按发送日的打开率和点击率 | 剔除疑似机器 / 原始 |

### 手工运行

在 Lambda 控制台用测试事件运行：

| 要做什么 | 函数 | 事件 |
|---|---|---|
| 检查并补齐最近 `BackfillDays` 天的 VDM 数据 | `<栈名>-vdm-export` | `{}` |
| 重导某一天（只接受已经结束的 UTC 日） | `<栈名>-vdm-export` | `{"day": "2026-12-01", "force": true}` |
| 重发某天的日报 | `<栈名>-daily-report` | `{"mode": "daily", "day": "2026-12-01"}` |
| 发一封周报 | `<栈名>-daily-report` | `{"mode": "weekly"}` |

手工补数不要和每天 UTC 00:20 的定时导出同时跑；日报运行的几分钟里不要手工改 VDM 文件。

### 数字为什么对不上

| | SES 事件 | VDM |
|---|---|---|
| 覆盖 | 只有走了接入的 configuration set 的邮件 | 全账号，但不统计多收件人邮件和邮箱模拟器流量 |
| 日期 | 分区是 Firehose 收到事件的日期；日报和 Quick 按事件时间，互动按发送日 | 发送日期 |

邮箱模拟器的退信、投诉不计入账号信誉指标，触发不了真实告警；要测通知链路，用 CloudWatch 的「设置告警状态」手动切到 ALARM。

## 数据与安全

| 数据 | 存在 / 发到哪里 | 含收件人地址 |
|---|---|---|
| SES 事件、VDM 导出、Athena 结果 | 你自己账号的 S3 bucket | 是（还有邮件主题、诊断码） |
| 日报 | `ReportRecipients`，可以是外部邮箱 | 默认每封最多 15 个示例地址，可打码 |
| 告警 | `AlarmEmail` | 否 |
| Grafana / Quick | 查询结果返回给看板；Quick `SPICE` 模式会复制进 SPICE（跨账号时复制到 Quick 账号） | 是 |

- 部署前请对照你们的数据分发要求，完整说明见部署指南开头。
- 看板只拿到只读权限：Grafana 和 Quick 各用一个只能读本方案数据、只能用指定 workgroup 的角色；不提供长期 Access Key。
- 本地 Grafana 只监听 127.0.0.1，容器里只有只读角色的临时会话。
- 模板经过 cfn-lint 和 cfn-guard（AWS Guard Rules Registry）检查，未采纳的规则在资源 `Metadata` 里写明了理由。

## 费用

按日发 5 万封、单 Region 估算（不含 SES 发信本身），详见[费用估算](docs/cost-estimate.md)：

| 档位 | 约每月 |
|---|---|
| 基础档（已有 SES Essentials / Pro / Enterprise 套餐，含 VDM） | $3 |
| 基础档（VDM 按量 $0.07 / 千封） | $108 |
| + 自建 Grafana | 只有 Athena 查询费 |
| + Amazon Managed Grafana（1 编辑 + 5 查看） | + $34 |
| + Quick BI 档（1 Author + 5 Reader） | + $39 |
| + Quick AI 档（1 Enterprise + 5 Professional，含 $250 账号费） | + $390 |

## 已知限制

- **SES 事件不能补历史**，只从部署之后开始有；VDM 可以按 `BackfillDays` 回填。
- 打开 / 点击跟踪会改写邮件里的链接；打开率受 Apple Mail 隐私保护、安全网关扫描影响，看趋势，不看绝对值。
- 看板上的告警线固定画默认值（4% / 0.08%），base 栈改了阈值时看板不跟着变。
- Quick 的 `EventsLookbackDays` 不要超过 base 栈的 `RetentionDays − 2`（Quick 栈看不到这个参数，只能靠文档约束）。
- Quick AI 档的账号级 Dashboard Q&A 费用不会随删栈停止，要由 Quick 管理员关闭。
- 没有在 AWS 上实测的：VDM 逐封导出、周报、自带 KMS 密钥、Amazon Managed Grafana、Quick 的 SPICE 模式和跨账号、英文运维手册；以及 2026-12-14 审查期间的改动（单条 `GROUPING SETS` 查询、保留期边界、多读前一天分区、Quick 数据集窗口、`RETENTION_DAYS` 环境变量），它们只有离线测试（DuckDB 执行真实 SQL、sqlglot 按 Trino 方言解析）。重新部署后先跑一次日报和 Quick 刷新确认。完整清单见 [test-status](docs/test-status.md)。

## 开发

```
templates/   CloudFormation 模板：ses-monitor-base.yaml（手写）、ses-monitor-quick.yaml（生成）
src/         Lambda 源码：vdm_export.py（VDM 导出）、daily_report.py（日报）
scripts/     build.py（内联 Lambda 到 dist/）、gen_quick.py + quick_dashboard.py（生成 Quick 模板）、
             gen_grafana.py（生成 Grafana 看板）、guard.sh（cfn-guard）、Grafana 本地凭证和 Roles Anywhere 脚本
grafana/     看板 JSON、数据源配置、本地 Docker Compose、rolesanywhere.yaml
quick/       运维手册（中文、英文），生成时写进 Quick agent 指令
tests/       单元测试和离线 SQL 测试
docs/        部署指南、设计、费用估算、实测清单
dist/        构建输出（不入库）
```

| 做什么 | 命令 |
|---|---|
| 构建 | `python3 scripts/build.py` |
| 生成 Quick 模板 / Grafana 看板 | `uv run --with pyyaml python scripts/gen_quick.py` / `python3 scripts/gen_grafana.py`（改了 `scripts/`、`quick/runbook-*.md` 后都要重新生成，`tests/test_generated_files.py` 会检查） |
| 测试 | `uv run --with pytest --with boto3 --with pyyaml --with duckdb python -m pytest -q tests`（DuckDB 用来离线执行日报和 Quick 的真实 SQL） |
| 模板检查 | `cfn-lint dist/*.yaml`；安全合规 `scripts/guard.sh`（需要 cfn-guard） |

改设计前先看 [docs/design.md](docs/design.md)；代码审查中每个问题的采纳 / 拒绝理由记在 [decisions.md](decisions.md)。

## 文档

| 文档 | 内容 |
|---|---|
| [docs/deploy-guide.md](docs/deploy-guide.md) | 部署指南：数据去向、全部参数、Grafana / Quick、补数据和重跑、删除 |
| [docs/design.md](docs/design.md) | 设计决策：档位、数据管道、日报、看板 |
| [docs/cost-estimate.md](docs/cost-estimate.md) | 月费估算和价格来源 |
| [docs/test-status.md](docs/test-status.md) | 实测 / 未实测清单、实测中发现的问题 |
| [quick/runbook-zh.md](quick/runbook-zh.md) / [runbook-en.md](quick/runbook-en.md) | 运维手册 |
| [decisions.md](decisions.md) | 代码审查各轮的决定 |
