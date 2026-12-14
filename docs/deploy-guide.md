# ses-monitor 部署指南

把 SES 的发信事件和 Virtual Deliverability Manager（VDM）数据存进你自己账号的 S3，用 Athena 查询，每天发一封邮件日报，退信率 / 投诉率接近 SES 审查线时告警；可选接 Grafana 或 Amazon Quick 看板。

所有日期按 UTC 统计。**数据会到哪里**（部署前请对照你们的数据分发要求）：

| 数据 | 存在 / 发到哪里 | 含收件人地址吗 |
|---|---|---|
| SES 事件、VDM 导出 | 你自己账号的 S3 bucket（VDM 导出要先经过 SES 管理的临时 bucket，再由 Lambda 拷进来）；Athena 查询结果在同一个 bucket | 是（事件里还有邮件主题、诊断码） |
| 日报邮件 | `ReportRecipients` 里的每个邮箱，**可以是外部邮箱** | 默认含完整的示例收件人：每个退信原因最多 3 个，每封最多 5 个原因，所以每封最多 15 个地址；`MaskAddressesInReport=true` 时只打码这些示例地址，诊断码里的地址始终换成 `***` |
| 告警通知 | `AlarmEmail` | 否（只有告警元数据） |
| Grafana | 你运行 Grafana 的地方：查询结果经只读角色返回给 Grafana | 是（退信明细、示例收件人） |
| Quick，同账号 | 本账号的 Quick；`SPICE` 模式会把数据集复制进 Quick 的 SPICE 存储 | 是（「退信与投诉」数据集含收件人、主题、诊断码，最近 `EventsLookbackDays` 天，最多 90 天） |
| Quick，跨账号（`QuickAccountId` ≠ 本账号） | `DIRECT_QUERY`：查询在本账号执行，结果显示在 Quick 账号；`SPICE`：数据集**复制到 Quick 账号**的 SPICE | 是 |


## 功能一览：哪些必选、哪些可选

一共两个 CloudFormation 模板，外加一个只在 Grafana 跑在 AWS 之外时才用的模板：

| 模板 | 部署在哪 | 必选？ |
|---|---|---|
| `dist/ses-monitor-base.yaml`（base 栈） | 发信账号、发信 Region | **必选** |
| `grafana/rolesanywhere.yaml` | 同上 | 可选：只有 Grafana 跑在 AWS 之外时才要 |
| `dist/ses-monitor-quick.yaml`（quick 栈） | Quick 所在账号、和 base 栈同一个 Region | 可选：要用 Amazon Quick 时才要 |

各项功能（「实测」一列的依据见 [test-status](test-status.md)）：

| 功能 | 必选 / 可选 | 怎么打开 | 实测 |
|---|---|---|---|
| SES 事件 → Firehose → S3（10 种事件） | 必选 | base 栈 `ConfigurationSetNames`（一个或多个已有的 configuration set） | ✅ |
| 打开 / 点击事件 | 可选，**默认开** | `CollectOpenClickEvents`（可能改写邮件，部署前先确认现状，见第 1 节） | ✅ |
| VDM 每日导出（ISP / 发件身份 / configuration set 指标，首次运行回填 28 天） | 必选（账号要开 VDM） | base 栈自带，每天 UTC 00:20 | ✅ |
| VDM 逐封抽样导出 | 可选，默认关 | `ExportVdmMessages` | 未实测 |
| Athena 库、表和 8 条保存的查询 | 必选 | base 栈自带 | ✅ |
| 每日邮件日报 | 必选 | `ReportFromAddress`、`ReportRecipients`、`ReportScheduleExpression` | ✅ QQ、163、搜狐 |
| 日报里示例收件人地址打码 | 可选，默认不打码 | `MaskAddressesInReport` | unit |
| 每周周报 | 可选，默认关 | `EnableWeeklyReport` | 未实测 |
| 退信率 / 投诉率告警、Lambda 失败告警 | 必选（告警本身）；邮件通知可选 | `AlarmEmail`、`BounceRateThreshold`、`ComplaintRateThreshold` | ✅ 通知链路 |
| bucket 用客户自己的 KMS 密钥加密 | 可选，默认 SSE-S3 | `KmsKeyArn` | 未实测 |
| 删栈时删不删 bucket | 可选，默认保留 | `BucketDeletionPolicy` | 见第 6 节 |
| Grafana 看板（5 个，只读角色 + 专用 workgroup） | 可选 | `EnableGrafana` + `GrafanaTrustedRoleArn`，见第 3 节 | ✅ 本地 Docker；Roles Anywhere ✅；Amazon Managed Grafana 未实测 |
| Quick 看板（BI 档：5 个 Tab，不开问答） | 可选 | base 栈 `QuickAccountId` + quick 栈 `Tier=BI`，见第 4 节 | ✅ 直连查询；SPICE、跨账号未实测 |
| Quick AI 档（Topic、Space、chat agent、Routine） | 可选，有 $250/月账号费 | quick 栈 `Tier=AI` + 部署后 3 个手动步骤 | ✅ 中文手册；`en`、只读组未实测 |

## 部署步骤总览

1. **部署前检查**（第 1 节）：Region、发件身份、离开 SES sandbox、VDM、configuration set、MAIL FROM。
2. **构建模板**：`python3 scripts/build.py`，生成 `dist/ses-monitor-base.yaml` 和 `dist/ses-monitor-quick.yaml`。
3. **部署 base 栈**（第 2 节）。部署完：点 SNS 确认邮件；手动运行一次 `<栈名>-vdm-export` 回填 VDM，再运行一次 `<栈名>-daily-report` 收一封日报。到这一步基础功能就齐了。
4. **可选：Grafana**（第 3 节）。base 栈设 `EnableGrafana=true` 和 `GrafanaTrustedRoleArn`，再在 Grafana 里建数据源、导入 5 个看板。
   - Grafana 在 AWS 之外时：先用一个现有角色（例如部署用的角色）作为 `GrafanaTrustedRoleArn` 部署，拿到输出 `GrafanaRoleArn`；再部署 `grafana/rolesanywhere.yaml`；最后把 `GrafanaTrustedRoleArn` 改成它的输出 `RoleArn`。这样绕是因为 IAM 信任策略只能写已经存在的角色，而只读角色的名字要等部署后才知道。
5. **可选：Quick**（第 4 节）。base 栈设 `QuickAccountId`，在 Quick 账号部署 quick 栈（`Tier=BI` 或 `AI`）。AI 档还要做 3 个手动步骤：共享 agent、安装 agent、建 Routine。
6. **可选**：把 Grafana 或 quick 栈输出的看板地址填进 base 栈的 `DashboardUrl`，日报里就会带上看板链接。

base 栈之后每次改参数，都要**重新上传模板**（见第 2 节第 3 步）。

## 1. 部署前检查

| 检查项 | 怎么做 | 为什么 |
|---|---|---|
| 在哪个 Region 部署 | 部署到**实际发信的那个 Region**；多个 Region 发信就每个 Region 部署一套 | SES、VDM、configuration set 都按 Region 独立 |
| 发件身份已验证 | SES 控制台 → Identities，状态 Verified | 日报也要从一个已验证身份发出 |
| 账号已离开 SES sandbox | SES 控制台 → Account dashboard | 还在 sandbox 时，日报收件人也必须是已验证地址 |
| 已开 VDM（推荐） | SES 控制台 → Virtual Deliverability Manager | ISP 维度的数据只有 VDM 有；VDM 按量收费，见 [费用估算](cost-estimate.md) |
| 邮件走 configuration set | 每个发件身份绑定默认 configuration set，或者发信时显式指定 | 只有走了 configuration set 的邮件才有 Firehose 事件；本模板**不会**修改发件身份的设置 |
| **确认打开 / 点击跟踪现在开没开** | 从要接入的 configuration set 发一封测试邮件，看邮件源码里的链接是不是指向 `awstrack.me`（或你们的自定义跳转域名），有就是已经开了，以这个结果为准。也可以用只读命令看设置：账号级 `aws sesv2 get-account` 的 `VdmAttributes.DashboardAttributes.EngagementMetrics`；每个 configuration set 用 `aws sesv2 get-configuration-set --configuration-set-name <名字>` 看 `VdmOptions.DashboardOptions.EngagementMetrics`，用 `aws sesv2 get-configuration-set-event-destinations --configuration-set-name <名字>` 看已有事件目标的 `MatchingEventTypes` 里有没有 `OPEN` / `CLICK` | 决定 `CollectOpenClickEvents` 怎么填，见下面的说明 |
| 配置自定义 MAIL FROM 域名（推荐） | SES 控制台 → 发件域名 → Custom MAIL FROM domain | 没配时，QQ 等邮箱会显示「由 …@amazonses.com 代发」；配好后 SPF 对齐，对送达也有帮助 |
| 部署权限 | 能创建 CloudFormation 栈、IAM 角色、S3、Lambda、Firehose、Glue、Athena、SNS、Scheduler | 栈里会创建 IAM 角色 |

**打开 / 点击跟踪会改写邮件内容。**SES 对开了跟踪的邮件会插入跟踪图片，并把链接改写成经 SES 跳转的地址；邮件里的 App 深链（iOS Universal Link、OneLink 等）可能因此不能直接打开 App。本模板只给你的 configuration set 加一个事件目标，不改跟踪设置和 VDM 设置。`CollectOpenClickEvents` 怎么填，取决于上表查到的现状：

- **这些邮件还没开跟踪**：设成 `true` 时，事件目标会带上 OPEN / CLICK，这些邮件从此会被改写。有 App 深链的邮件请设成 `false`；或者只给这类链接加 `ses:no-track` 属性（只关这条链接的点击跟踪，SES 发送时会去掉这个属性），也可以在发信请求的 `ConfigurationOverrides` 里对单封邮件关掉跟踪。
- **已经开了跟踪**（VDM 互动指标，或别的事件目标收 OPEN / CLICK）：设成 `true` 不会再改变邮件，只是把打开 / 点击事件也收进本方案；设成 `false` 也停不了已有的跟踪。

拿不准就先设成 `false`，确认后再改（改参数要重新上传模板，见第 2 节）。

## 2. 部署 base 栈（必选）

1. 用 `dist/ses-monitor-base.yaml` 部署（构建：`python3 scripts/build.py`）。模板大于 51,200 字节，在 CloudFormation 控制台选「上传模板文件」即可，控制台会自动先传到 S3。
2. 主要参数：

| 参数 | 说明 | 默认 |
|---|---|---|
| `ConfigurationSetNames` | 要采集事件的 configuration set，逗号分隔（必须已存在） | — |
| `CollectOpenClickEvents` | 是否采集打开 / 点击（见上面的警告） | `true` |
| `RetentionDays` | 原始事件和 VDM 文件保留天数（含收件人地址，属于个人信息）。按文件写入 bucket 的时间算；被覆盖或删除的历史版本再保留 7 天；VDM 回填不会超出这个天数；日报不读离删除不到 2 天的日期（见「补数据和重跑」） | 400 |
| `BucketDeletionPolicy` | 删栈时 bucket（连同它的只允许 TLS 的 bucket 策略）保留还是删除；选 `Delete` 时要先清空 bucket（含历史版本） | `Retain` |
| `BackfillDays` / `MinVolume` | VDM 回填天数（1–60 的整数）/ 参与异常判断的最低日发送量（整数） | `28` / `100` |
| `ReportFromAddress` / `ReportRecipients` | 日报的发件人和收件人 | — |
| `ReportScheduleExpression` / `ReportScheduleTimezone` | 日报发送时间，必须晚于 UTC 00:20（VDM 导出时间） | `cron(0 1 * * ? *)` / `UTC` |
| `MaskAddressesInReport` | 日报里的示例收件人地址是否打码（`***@域名`）；Athena / Grafana / Quick 始终保留完整地址 | `false` |
| `AlarmEmail` | 告警通知邮箱（会收到一封 SNS 确认邮件，必须点确认） | 空 |
| `BounceRateThreshold` / `ComplaintRateThreshold` | 告警阈值；SES 在退信率 5%、投诉率 0.1% 开始审查账号 | 0.04 / 0.0008 |
| `EnableGrafana` / `GrafanaTrustedRoleArn` / `GrafanaExternalId` | 见第 3 节；打开时必须填 `GrafanaTrustedRoleArn`，而且只能是 IAM 角色 ARN（不接受账号根、用户或通配符） | 关 |
| `QuickAccountId` | 见第 4 节；可以等于本账号 | 空 |

3. 勾选「我确认 AWS CloudFormation 可能创建 IAM 资源」和「…可能需要 CAPABILITY_AUTO_EXPAND」（模板使用了 `AWS::LanguageExtensions` 来支持多个 configuration set）。
   - `ConfigurationSetNames` 里的名字去掉 `-` 和 `_` 后不能重名（例如 `marketing-eu` 和 `marketing_eu` 不能同时用）：`AWS::LanguageExtensions` 按去掉这些字符后的名字生成资源 ID，重名时部署报 `Duplicate EventDestination…`。
   - **以后改参数（比如增减 configuration set）时，每次都重新上传模板文件，不要选「使用现有模板」**（命令行即不要用 `--use-previous-template`）。这个转换会把参数值固化进处理后的模板，选「使用现有模板」时新参数不生效：实测把 `ConfigurationSetNames` 从一个改成两个，变更集显示「没有变更」；重新上传同一份模板后才加上第二个事件目标。
4. 部署完成后：
   - 到告警邮箱点 SNS 确认链接。
   - 不用等到第二天：在 Lambda 控制台用测试事件 `{}` 运行一次 `<栈名>-vdm-export`，它会回填最近 28 天的 VDM 数据（首次约 5–10 分钟）；再用 `{"mode": "daily"}` 运行 `<栈名>-daily-report`，立刻收到一封日报。
   - Firehose 事件在邮件发出约 5 分钟后出现在 S3（缓冲 300 秒）。**事件不能补历史**，只从部署之后开始有。

### 日常查询

Athena 控制台 → 选 workgroup `<栈名>` → Saved queries（保存的查询）。查询名称括号里按顺序列出了要填的参数；运行时会弹窗让你依次填写，日期和文字都要带单引号，例如 `'2026-12-01'`。

| 查询 | 用途 |
|---|---|
| 01 每日趋势 | 每天的发送量、送达率、退信率、投诉率（VDM） |
| 02 按 ISP / 发件身份 / configuration set 汇总 | 按维度汇总（第一个参数填 `'isp'`、`'identity'` 或 `'configuration-set'`） |
| 03 退信明细 / 04 投诉明细 | 每个退信 / 投诉收件人一行 |
| 05 一封邮件的全部事件 | 排查「这封信到底送没送到」 |
| 06 一个收件人的全部事件 | 某个收件地址的全部事件 |
| 07 每日事件数 | 按 Firehose 收到事件的日期、configuration set、事件类型计数 |
| 08 按发送日的打开率和点击率 | 所选日期内发出的邮件被打开、点击的比例（剔除疑似机器 / 原始）；开始日期要按提示填三次 |

### 补数据和重跑

- VDM 导出每天自动检查最近 `BackfillDays`（默认 28，不超过 `RetentionDays`）天，缺哪天补哪天，从最近的一天开始补；某个文件导出失败不影响其他文件，但这次运行仍算失败，会触发导出告警。每天 UTC 06:20 还有一次补导，接着做 00:20 那次没来得及做的文件；一次运行没导完也算失败（告警），这样积压不会悄悄存在。
- 手工补数不要和每天 UTC 00:20 的定时导出同时跑：两次运行会重复创建同样的导出任务（结果相同，不会丢数据，只是浪费时间）。
- 重导某一天：`{"day": "2026-12-01", "force": true}`（日期会规范成 `YYYY-MM-DD`）。只能导出已经结束的 UTC 日，当天和以后的日期会被拒绝：没结束的一天只有部分数据，而以后的定时导出看到文件已存在就会跳过。旧版本允许导出当天，如果以前在某天结束前手工导出过，对那一天用上面的命令加 `force` 重导一次（重导后已发出的那天日报要按下面的方法重发）。`force` 必须是 JSON 布尔值 `true` / `false`，写成字符串（例如 `"false"`）会直接报错、什么都不导；`day` 也不能是空字符串或 `null`，要检查整个回填窗口就不传 `day`。
- 重发某天的日报：`{"mode": "daily", "day": "2026-12-01"}`；周报：`{"mode": "weekly"}`。
- 生命周期规则在文件写入 `RetentionDays` 天后删除它，日报只使用离删除至少还有 2 天的日期（早于「今天 − (`RetentionDays` − 2) 天」的日期一律不读）：本期里有这样的日期时，日报标「数据不完整」并写明哪天已过保留期；基线按剩下的天数平均（显示「只有 N/7 天」）；28 天趋势里显示「已过保留期」。所以重发接近保留期的旧日报时数字可能不完整，但不会因为文件在生成过程中被删而给出「无异常」之类的错误结论。按昨天出报时，`RetentionDays` ≥ 30 天才有完整的 28 天趋势，日报的 7 天基线要 ≥ 10 天，周报的上一周基线要 ≥ 16 天（基线在趋势窗口之内，不用相加）；重发更早的日报时，按那天离今天的天数往上加。SES 事件（退信原因、互动）按事件时间统计，要多读开始日前一天的分区（Firehose 按一个文件里最早一条记录的到达时间分区），这一天也已过保留期时，那段时间的事件数字显示「–」或注明不完整，不当作完整样本。
- 改 `RetentionDays`（更新 base 栈）要避开日报运行的时间；改短以后，需要的旧日报按新值重发。
- 日报运行的几分钟里不要手工修改、删除、恢复或补导 VDM 文件：日报在查询前列一次文件，之后不再逐个复查，运行中被人工改动的文件可能让这一封日报的数字不准，改完后重发一次即可。
- **日报不会自动补发**：某天的日报发送失败（`<栈名>-daily-report` 的 Errors 告警），第二天的定时任务只发第二天的日报，漏掉的那天要按上一条手工重发。
- 日报里某个维度（ISP / 发件身份 / configuration set）那天的 VDM 文件还没导出时，标题带「数据不完整」，正文写明缺哪个维度、哪天；周报缺任何一天都不给环比，也不下「无异常」的结论。

## 3. 可选：Grafana

base 栈参数 `EnableGrafana = true`，`GrafanaTrustedRoleArn` 填 Grafana 运行时使用的角色。栈会创建一个只读角色（输出 `GrafanaRoleArn`）和一个带 `GrafanaDataSource: true` 标签的 Athena workgroup（输出 `GrafanaWorkGroupName`）。

| Grafana 在哪 | `GrafanaTrustedRoleArn` 填什么 |
|---|---|
| Amazon Managed Grafana | 工作区的 IAM 角色（工作区要先装 / 启用 Athena 插件） |
| 自建，在 EC2 / ECS / EKS 上 | 实例角色 / 任务角色 / Pod 的 IAM 角色 |
| 自建，在 AWS 之外 | 用 IAM Roles Anywhere 换取临时凭证的那个角色。**不要用长期 Access Key** |

然后在 Grafana 里：

1. 安装 / 启用 `grafana-athena-datasource` 插件。
2. 新建 Athena 数据源：认证方式选 AWS SDK Default（或工作区 IAM 角色），**Assume Role ARN** 填 `GrafanaRoleArn`，External ID 与 `GrafanaExternalId` 一致，Region 填部署 Region，Database 填 `ses_monitor`，Workgroup 填 `GrafanaWorkGroupName`。
3. 导入 `grafana/dashboards/` 下的 5 个 JSON（总览、分维度、退信与投诉、互动、说明），每个都选刚建的数据源。它们带同一个标签 `ses-monitor-tab`，顶部链接栏就是 Tab，切换时保留时间范围和变量。以前导入过单页的「SES 送达监控（ses-monitor）」可以删掉，它不会出现在 Tab 里。

本地试用：`grafana/docker-compose.yml`（只监听 127.0.0.1；管理员密码从环境变量 `GRAFANA_ADMIN_PASSWORD` 读取）。`scripts/grafana-local-creds.sh` 用当前 AWS CLI 身份扮演只读角色（`SES_MONITOR_GRAFANA_ROLE_ARN`，设了 `GrafanaExternalId` 时再设 `SES_MONITOR_GRAFANA_EXTERNAL_ID`），把只读角色的 1 小时临时凭证写入不入库的 `.aws-readonly-session.env`，再用 `docker compose -f docker-compose.yml -f docker-compose.session.yml up -d --force-recreate` 启动；容器里只有这个只读会话，不会拿到你自己的部署权限。这时 `GrafanaTrustedRoleArn` 要填你 CLI 身份的角色。**会话一小时后过期，两步都要重跑**（容器只在创建时读这个文件）。旧版本写过的 `grafana/.aws-session.env` 可能是你自己的会话，请删除；`docker-compose.yml` 本身不带任何凭证，也关掉了 EC2 元数据回落。

### Grafana 在 AWS 之外：用 IAM Roles Anywhere

不用长期 Access Key，也不用每小时手动刷新临时凭证。Roles Anywhere 本身不收费（用 AWS Private CA 签证书才收 Private CA 的费用）。

1. **证书**：用你们自己的 CA 给 Grafana 签一张客户端证书，CN 固定（例如 `grafana-prod`）。要求：X.509v3、`CA:FALSE`、Key Usage 含 Digital Signature、SHA256 或更强；CA 证书要 `CA:TRUE` 和 Certificate Sign。只是试用时可以运行 `scripts/grafana-rolesanywhere.sh pki` 生成一次性测试 CA（签完即删除 CA 私钥）。
2. **部署 `grafana/rolesanywhere.yaml`**（和 base 栈同账号、同 Region）：参数填 CA 证书 PEM、允许的 CN、base 栈输出 `GrafanaRoleArn`。它创建 trust anchor、profile 和一个角色：只信任这个 trust anchor 上这个 CN 的证书，唯一权限是扮演 Grafana 只读角色。
3. **改 base 栈参数** `GrafanaTrustedRoleArn` = 上一步输出 `RoleArn`（重新上传模板，见第 2 节）。之后原来的信任角色不能再扮演只读角色。
4. **Grafana 这边**：用官方 `aws_signing_helper`（[下载页](https://docs.aws.amazon.com/rolesanywhere/latest/userguide/credential-helper.html)，下载后核对 SHA256）配置 `credential_process`，Athena 数据源仍然是 AWS SDK Default + Assume Role ARN = `GrafanaRoleArn`。Linux 版 helper 需要 glibc，Grafana 官方镜像要用 `-ubuntu` 标签（默认镜像是 Alpine）。`helper` 子命令只认 arm64（aarch64）的 Docker 主机（脚本里只有这个版本的 SHA256）；x86-64 主机请从下载页取 x86_64 版、核对官方 SHA256 后放进 `grafana/.rolesanywhere/bin/`。设了 `GrafanaExternalId` 时，启动前再设 `SES_MONITOR_GRAFANA_EXTERNAL_ID`。本地 Docker 示例：

   ```bash
   scripts/grafana-rolesanywhere.sh helper
   scripts/grafana-rolesanywhere.sh config <TrustAnchorArn> <ProfileArn> <RoleArn> <Region>
   cd grafana && docker compose -f docker-compose.yml -f docker-compose.rolesanywhere.yml up -d --force-recreate
   ```

5. **证书私钥就是凭证**：权限 600、不进仓库、不放共享盘；证书到期前续签（测试证书 90 天）。CloudTrail 里会话名是证书序列号，可以追溯到哪张证书。

只读角色的信任策略允许 `sts:SetSourceIdentity` 和 `sts:TagSession`：Roles Anywhere 会话带着来源身份（证书 CN）和可传递的会话标签（证书属性），扮演下一个角色时必须允许；只读角色的权限不依赖标签。

## 4. 可选：Amazon Quick

前提：
- Quick 订阅已经存在（建议 Enterprise），用户和组已建好。**本模板不会创建订阅、用户或组。**
- Quick 可以在另一个账号：base 栈的 `QuickAccountId` 填 Quick 所在账号，quick 栈部署到 Quick 所在账号。
- quick 栈必须部署在**和 base 栈相同的 Region**（Quick 的数据源要和 Athena 在同一个 Region）。

步骤：

1. base 栈设置 `QuickAccountId`（同账号就填本账号 ID），记下输出 `QuickDataAccessRoleArn`、`QuickWorkGroupName`。
2. 在 Quick 账号、同一 Region 部署 `dist/ses-monitor-quick.yaml`：

| 参数 | 说明 |
|---|---|
| `DataAccountId` | base 栈所在账号；同账号留空 |
| `DataAccessRoleArn` / `AthenaWorkGroup` | base 栈的两个输出 |
| `OwnerPrincipalArn` | 能编辑的 Quick 用户或组 ARN（注意 Quick 用户 ARN 的 Region 是 Quick 的主 Region） |
| `ViewerGroupArn` | 只读的 Quick 组 ARN，可空 |
| `Tier` | `BI`：只有看板，关闭问答，不产生 $250 账号费；`AI`：再加 Topic、Space（看板 + Topic）、已发布的 chat agent，并打开看板问答（会产生 $250 账号费） |
| `RunbookLanguage` | 仅 AI 档：内置在 agent 指令里的运维手册用中文（`zh`）还是英文（`en`） |
| `ImportMode` | `SPICE`（按 `RefreshTimeUtc` 每天刷新一次，默认 UTC 01:30）或 `DIRECT_QUERY`（每次打开都直接查 Athena，不受下面的影响）。当天 00:20 的导出没导完（导出告警）、要靠 06:20 补导补齐时，只要补导成功的时间晚于最近一次 SPICE 刷新，就要在 Quick 里对这几个数据集点「立即刷新」，否则当天看板缺这部分数据。补导从 06:20 开始、要跑一段时间，所以把 `RefreshTimeUtc` 设在补导完成之后（例如 07:30）才能避免，设成 06:21 不行 |
| `EventsLookbackDays` | 「互动」数据集（AI 档还有 Topic 用的事件数据集）显示最近多少天的 SES 事件，1–400，默认 90：按事件时间（互动按发送日）取最近 N 个完整的 UTC 日，再加上当天已到的部分；「退信与投诉」数据集取其中最近的 90 天以内。会多读窗口前一天的分区：Firehose 按文件里最早一条记录的到达时间分区，刚过午夜到达的事件可能落在前一天的分区里。**不要超过 base 栈的 `RetentionDays` − 2**：Quick 栈看不到那个参数（可能在另一个账号），超过的部分事件正在被删除，留下的少数晚到事件会让比率失真（例如打开率 100%）。每次 SPICE 刷新或每个直连视图都要扫描这些天的原始事件；日发量大时保持较短，否则会碰到 workgroup 每条查询 10 GB 的扫描上限 |

3. **SPICE 容量**：如果这个 Region 不是 Quick 的主 Region，这里默认没有 SPICE 容量，部署会报 `Insufficient SPICE capacity`。先在 Quick 管理后台给这个 Region 购买容量（本方案 1 GB 足够），或者用 `DIRECT_QUERY`。
4. 跨账号时，quick 栈会在 Quick 账号创建角色 `<QuickDataSourceRoleName>-<Region>`（默认 `ses-monitor-quick-datasource-<Region>`），它再扮演 base 栈里的数据访问角色；查询在 SES 账号执行，Athena 费用也记在 SES 账号。两边的 `QuickDataSourceRoleName` 必须一致。角色名带 Region，所以同一个 Quick 账号可以分别接多个 SES Region 的 base 栈。
5. **AI 档部署后的三步**（CloudFormation / API 做不了或不让做，2026-12-12 实测）：
   1. **把 agent 共享给 owner**：模板建出的 agent 归部署它的 IAM 身份，Quick 用户默认看不见（CloudFormation 没有 agent 权限属性）。用有 Quick 管理权限的身份执行：

      ```bash
      aws quicksight update-agent-permissions --region <Region> --aws-account-id <账号> --agent-id <ResourcePrefix>-agent \
        --grant-permissions 'Principal=<OwnerPrincipalArn>,Actions=quicksight:DescribeAgent,quicksight:UpdateAgent,quicksight:DeleteAgent,quicksight:DescribeAgentPermissions,quicksight:UpdateAgentPermissions'
      # 只读组（可选）：Actions=quicksight:DescribeAgent
      ```

   2. **安装 agent**：Quick → Customize → Discover → Browse all → 「SES deliverability assistant」→ Install。之后 chat 左下角的 agent 选择器里才有它。
   3. **建 Routine（可选）**：在 chat 里选这个 agent，说「请帮我建一个 routine：每天 UTC 04:00 检查昨天（UTC）哪些 ISP / 发件身份的退信率或投诉率比前 7 天平均明显升高，结合运维手册给出原因和建议，结果发到我的 Feed」。agent 会建好并可以马上试跑一次；结果进 Feed。可以要求它「以后 Feed 改用中文」。Routine 每次运行都消耗 agent 时长。

   运维手册不用上传：模板生成时把 `quick/runbook-zh.md`（或 `-en`）整份写进 agent 指令，改手册后重新生成、部署即可。往 Space 上传文件需要账号管理员在该 Region 开通 Quick Index（否则报 `Unable to initialize quick index in this region`），本方案不依赖它。

## 5. 数字为什么对不上

| | SES 事件（Firehose） | VDM |
|---|---|---|
| 覆盖哪些邮件 | 只有走了接入的 configuration set 的邮件 | 全账号，但**不统计多收件人邮件和邮件模拟器的流量** |
| 日期 | 分区（`dt`）是 Firehose 收到事件的日期，保存的查询 03–07 和 Grafana 的退信 / 投诉面板按它筛选；Quick 的事件数据按事件本身的时间；「互动」按发送日期（都是 UTC） | 发送日期（UTC） |
| 多收件人邮件 | 退信 / 投诉按退信 / 投诉的收件人算域名；「互动」按邮件计，域名取这封邮件第一个送达的收件人（打开 / 点击区分不了是哪个收件人） | 不统计 |
| 一封邮件 | 每个事件一行，可能重复（Firehose 至少一次投递） | 每天的汇总数 |

`CollectOpenClickEvents=false` 时 SES 不产生打开 / 点击事件：日报的互动部分显示「未采集」；Grafana / Quick 的「互动」页拿不到这个参数，会显示为 0，请忽略。

另外：邮箱模拟器的退信、投诉**不计入**账号的信誉指标，用它触发不了退信率告警；要测告警通知，用 CloudWatch 的「设置告警状态」手动切到 ALARM。

## 6. 删除

按下面的顺序删。有些东西不在任何一个栈里，删栈时不会跟着删掉，要单独处理。

1. **（AI 档）先删 Routine。** Routine 是在 chat 里建的，不在栈里。删法：Quick → Feed → 右上角 Mission control → Routines → 点这个 Routine → ⋮ → Delete，删完列表里显示「No routines yet」。
2. **删 quick 栈。** 看板、数据集、数据源、主题，以及 AI 档的 Topic、Space、Agent 都会随栈删除；用 `update-agent-permissions` 加的权限会跟着 agent 一起删掉。Quick 界面自动建的个人空间「My Space」和系统 agent「Quick」是 Quick 自带的，不用管。
3. **（AI 档）删栈不会停掉 $250/月账号费。** 模板只能开关单个看板的问答（`DataQAEnabledOption`）；**账号级**的 Dashboard Q&A 开关和 Pro 用户都不归栈管。按 [Quick Sight 价格页](https://aws.amazon.com/quick/quicksight/pricing/)，账号里有 Pro 用户、并且通过 Topic 或看板问答开着 Q&A 时，就收这笔费用。不再需要时，由 Quick 管理员按 [AWS 的说明](https://repost.aws/knowledge-center/quick-stop-unexpected-charges) 处理：所有 Region 的 Topic 删掉，Manage account → Amazon Q 里关掉 dashboard indexing 和 Dashboard Q&A，Pro 用户降级。从下个账单月开始停止收费，**当月照收**。账号里还有别的看板或用户时，先确认他们不再需要问答。
4. **删 base 栈。**
   - `BucketDeletionPolicy = Retain`（默认）：bucket、里面的数据和只允许 TLS 的 bucket 策略都会保留下来，数据含 `RetentionDays` 天内的收件人地址。不需要了就手动清空，再删除 bucket 策略和 bucket。
   - `BucketDeletionPolicy = Delete`：bucket 开了版本控制，**删栈前要先清空，包括所有历史版本**，否则删栈会失败。S3 控制台对这个 bucket 选「清空」，会永久删除所有版本。如果清空之后、删栈之前又有新事件写进来，删栈会报 bucket 不为空，再清空一次后重新删即可。
   - 删栈会移除 configuration set 上的 Firehose 事件目标，以及日报专用的 configuration set；你自己的 configuration set 会保留，发信不受影响。
   - 选了 `Delete` 的话，删栈后数据**无法恢复**。重新部署后，VDM 会按 `BackfillDays` 回填最近的天数，但 SES 事件补不回来。
5. **（可选）删 `grafana/rolesanywhere.yaml` 的栈**，然后删掉 Grafana 那台机器上的证书和私钥。它和 base 栈没有依赖，先删后删都可以；删了以后 Grafana 就查不到数据。
6. CloudFormation 控制台上传模板时，会自动把模板存进 `cf-templates-…` 桶，不需要的话可以自己去删。
