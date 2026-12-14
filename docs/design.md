# ses-monitor 设计决策

> 来源：2026-12-11 的设计讨论，以及 VDM 导出与 Athena 查询的实测。
> 这份文档是实现的依据；改动设计时先改这里。

## 目标与使用者

- 给 SES 客户一套可一键部署的「送达监控」：SES 事件 + VDM 数据落 S3，Athena 可查，每日邮件日报，实时告警，可选 Grafana / Quick 看板。
- 使用者：运营 / 营销看趋势（看板、日报）；研发 / 运维排障（Athena 保存的查询，带日期参数）。
- 时效：天级。实时部分只有 CloudWatch 告警。
- 先在 sandbox（个人 sandbox 账号 / us-west-2）做 PoC，再把同一份模板交给客户部署到客户账号。

## 交付物

| 文件 | 部署在哪 | 内容 |
|---|---|---|
| `templates/ses-monitor-base.yaml` | SES 发信账号 | 数据管道、Athena、导出 Lambda、日报、告警；可选 Grafana 只读角色、Quick 数据访问角色 |
| `templates/ses-monitor-quick.yaml` | Quick 所在账号（可与 SES 账号相同） | Quick Sight 数据源、SPICE 数据集、看板；AI 档加 TopicV2、Space、Agent |

- 单文件 CloudFormation（YAML），控制台上传即可部署；Lambda 源码在 `src/`，由 `scripts/build.py` 内联进 `dist/` 下的模板。
- 模板里的描述、参数说明用英文（AWS 资源名称和描述只用 ASCII）。例外：Athena 保存的查询的名称和说明用中文（使用者直接在控制台里看，2026-12-13 用户要求），日报里的链接文字也是中文。部署指南、运维手册用中文，运维手册中英各一份（按 `RunbookLanguage` 写进 agent 指令）。
- 部署指南附按档位的月费估算（按日发 5 万封）。

## 档位（部署时选）

| 档位 | 内容 | 备注 |
|---|---|---|
| 基础档 | 管道 + Athena + 日报 + 告警 | 所有客户都部署 |
| + Grafana | 只读角色 + 打标签的 workgroup + 看板 JSON | AMG / AWS 上自建（实例或任务角色）/ AWS 外用 Roles Anywhere（可选模板 `grafana/rolesanywhere.yaml`，2026-12-12 实测）；不提供长期 Access Key |
| + Quick-BI | 数据源、数据集、看板 | 显式关闭看板问答（`DataQAEnabledOption`），不建 Topic，避免 $250 基础费 |
| + Quick-AI | Quick-BI + TopicV2 + Space + Agent（PUBLISHED） | 有 $250/月基础费；Routine 在 chat 里让 agent 建；运维手册内置在 agent 指令里（往 Space 传文件要 Quick Index）；agent 部署后要手动共享给 owner 并安装。2026-12-12 实现并在 sandbox 验收 |

Quick 是推荐升级，不是前提：开通 Quick 是账号级决定（一账号一订阅、身份方式不可改），模板不替客户做。

## 数据管道（base）

- **S3**：一个 bucket，SSE-S3（可选 KMS key ARN），Block Public Access 全开，拒绝非 TLS；`DeletionPolicy` 由参数决定保留或删除。生命周期：原始事件和 VDM 文件 `RetentionDays`（默认 400）天后删除；Athena 查询结果 7 天后删除。
- **前缀**（各占一个顶层前缀，表的 LOCATION 互不包含）：
  - `ses-events/dt=YYYY-MM-DD/`：Firehose 事件（GZIP JSON Lines）
  - `ses-events-errors/!{firehose:error-output-type}/dt=YYYY-MM-DD/`
  - `ses-vdm/metrics/{isp,identity,configuration-set}/dt=YYYY-MM-DD/data.csv`
  - `ses-vdm/messages/dt=YYYY-MM-DD/data.json`（JSON Lines；默认不导出）
  - `athena-results/`
- **SES 事件**：参数填一个或多个已有 configuration set，`Fn::ForEach` 给每个加 Firehose 事件目标，10 种事件全收；不改发件身份的默认 configuration set。SES→Firehose 角色带 `aws:SourceAccount` / `aws:SourceArn`。
- **VDM 导出 Lambda**：每天 UTC 00:20，06:20 再补导一次；串行建导出任务（同类任务并发会报 `LimitExceededException`）；每次检查最近 `BackfillDays`（默认 28）天缺哪天就补哪天，首次运行即回填；Messages 导出默认关闭（日发过万时只是 1 万条随机抽样，逐封明细以 Firehose 事件为准）。
- **Athena**：Glue 表 `ses_events` / `vdm_metrics` / `vdm_messages`，partition projection 按 `dt`；workgroup 结果在 `athena-results/`；保存的查询用 `?` 位置参数让控制台弹窗填日期。
- **时区**：全部 UTC，各处标明。日报的发送时间可以按客户时区设（EventBridge Scheduler 时区）。

## 日报（base）

- 每天一封（可选周一加周报，默认关）；不调 LLM。
- 发件人 `ReportFromAddress`（本账号本 Region 已验证身份）、收件人 `ReportRecipients`；走专用 configuration set（不跟踪打开 / 点击，不接 Firehose），日报不混进事件统计（VDM 仍会算进去，可忽略）。
- 结构：一句话结论 → 异常（超阈值或超过自身前 7 天均值 2 倍）→ 最近 28 天趋势（表格 + Unicode 迷你图）→ ISP / 发件身份 / configuration set Top 10（昨天 vs 前 7 天）→ 退信原因 Top 5（Firehose `diagnosticCode`）→ 探索工具链接。每节标数据来源。
- HTML 表格 + CSS 条形图，不放图片（Gmail / Outlook 不显示 inline SVG；PNG 要画图库，模板就不能单文件）。
- 外部数据（主题、诊断码、域名）写进 HTML 前必须转义。
- 退信原因按「诊断码模式」归并（地址替换为 `***`）统计收件人数，附最多 3 个完整示例收件人；收件人地址默认不打码（2026-12-11 用户确认：排查要用），可选参数 `MaskAddressesInReport`。

## 告警（base）

- CloudWatch `AWS/SES` `Reputation.BounceRate` ≥ 4%、`Reputation.ComplaintRate` ≥ 0.08%（SES 审查线 5% / 0.1% 的 80%），参数可改；Lambda 失败也告警；SNS 邮件通知 `AlarmEmail`。

## 看板（Grafana 与 Quick 同样 5 个 Tab）

> 2026-12-11 改版：参考 Quick 官方示例（Automotive、Insurance、IoT、Healthcare）。原则：**每个 Tab 只回答一个问题，同一个指标只出现在一个 Tab**（日期控件除外）；数据来源和口径集中在「说明」页，不在每个视图重复写。

| Tab | 回答什么 | 内容 |
|---|---|---|
| 1 总览 | 整体健康吗，要不要现在处理？ | 左侧洞察栏：所选期间发送总量、退信率最高的一天；退信率 / 投诉率超过告警线、审查线的天数。KPI：发送量、送达率（昨天，与前一天比，带迷你趋势）。仪表盘：所选期间退信率、投诉率（弧线中点 = SES 审查线，超线变色）。每日发送量柱状图；退信率、投诉率趋势（告警线、审查线，标最高点） |
| 2 分维度 | 问题出在哪个 ISP / 发件身份 / configuration set？ | 三个维度各一张「退信率上升最多」小表（昨天比前一天，按变化排序）；维度单选（单选按钮）后的排名表（发送量数据条；退信率、投诉率用形状 + 颜色的状态图标）；发送量前 10 × 周的退信率透视表（底色深浅表示高低） |
| 3 退信与投诉 | 为什么退信、影响了谁？ | 退信子类型环形图（中间是总数，最多 5 类 + 其他）；诊断码模式（点一行筛选明细）；退信收件域名 Top 10；投诉（反馈类型 × 域名）；逐个收件人的明细。这一页不放时间序列（「什么时候」看总览） |
| 4 互动 | 收件人有没有在看？ | 打开率、点击率（剔除疑似机器）、只有机器打开的邮件占比（被打开的邮件里没有一次真人打开的比例）；打开率、点击率「剔除机器 vs 原始」趋势（两条线都来自 SES 事件，同一批邮件）；按收件域名的表；打开率局限说明（Apple Mail 隐私保护预加载、安全网关扫描、图片拦截） |
| 5 说明 | 这些数字怎么来的？ | 谁看哪页、数据来源和覆盖范围、指标公式、UTC、刷新时间、阈值、排障入口 |

- 只列有发送量的维度值（VDM 会列出所有已知 ISP）。
- 告警线 / 审查线固定画默认值（退信 4% / 5%，投诉 0.08% / 0.1%）；base 栈改了告警阈值时看板不跟着变，「说明」页写明。
- **Quick**：自定义深色主题（`AWS::QuickSight::Theme`，深海军蓝底、单一强调色；系列配色用 dataviz 校验过的 8 色固定顺序，红 / 黄 / 绿只用于阈值状态）；每页顶部标题横幅（标题 + 这页回答的问题），日期控件放在横幅右侧；网格布局按 36 列逐行排满，响应式宽度。不用 ML 异常检测（按指标数单独计费）。
- **Grafana**：每个 Tab 一个看板 JSON（`grafana/dashboards/`），用同一标签的看板链接串成一排，切换时保留时间范围和变量；每页只跑本页的 Athena 查询。Grafana 没有叙述文字：洞察栏改成统计面板，周透视表改成 status history 面板；「上升最多」两边都是每个维度一张小表。

## Quick（quick 模板）

- SPICE 每天刷新为默认（UTC 01:30，在导出之后），可切直连；同一 Topic 不能混用 SPICE 和直连。
- SPICE 数据集按天预聚合（发送日期 × configuration set × 事件类型 × 退信类型 × 收件域名，加 VDM 每日指标），另带最近 90 天退信 / 投诉明细；逐封查询仍去 Athena。Quick Sight 不认 struct / map / array，数据集 SQL 里展开。
- Quick 主 Region ≠ 数据 Region 时：数据源建在数据 Region，部署说明写清楚要在该 Region 购买 SPICE（或改直连）。
- 跨账号：Quick 账号的角色 A（信任 quicksight）扮演数据账号的角色 B（`ConsumerAccountRoleArn`，ExternalId = 数据源 ARN 模式 + `aws:PrincipalArn` 限定角色 A）；同账号时数据源 `RoleArn` 直接用 base 模板建的角色。查询在数据账号执行、费用记在数据账号。
- 权限参数：`OwnerPrincipalArn`（用户或组，可编辑）、`ViewerGroupArn`（组，只读）；模板不建 Quick 用户和组。
- Space（AI 档）：看板 + Topic；Agent 挂这个 Space，带自定义提示词（身份、语气、输出风格、篇幅、指令）和 3 个开场问题；运维手册整份写进 agent 指令（参数 `RunbookLanguage`），不靠 Space 文件（Space 文件需要账号在该 Region 开通 Quick Index）。
- 权限：Space 用 owner 14 个动作（含文档、文件夹，否则 owner 不能管理文档）/ viewer 4 个；TopicV2 没有权限 API，归创建者；Agent 没有 CloudFormation 权限属性，部署后用 `UpdateAgentPermissions` 共享（owner 5 个动作、viewer `DescribeAgent`），再在 Customize → Discover 里 Install。
- Routine 演示：每天 UTC 04:00 问 agent「昨天哪些 ISP / 发件身份的退信率或投诉率比前 7 天平均明显升高？结合运维手册给原因和建议」，结果到 Feed。

## PoC 与验收

- sandbox 个人 sandbox 账号 / us-west-2，同账号，用 sandbox 里已有的 Quick 账号（Enterprise）；跨账号先不测。
- 测试数据：邮箱模拟器造退信 / 投诉事件（VDM 不统计模拟器）；真实邮件发 4 个国内主流邮箱（QQ、163、新浪、搜狐）的测试地址。
- Grafana：Mac 上 Docker 跑，只绑 127.0.0.1，用临时凭证扮演只读角色。
- 日报从 sandbox 已验证域名的地址发出；告警发到测试邮箱（需点 SNS 确认）。
- 验收：
  1. 控制台上传两个文件一次部署成功；删栈能删干净（bucket 按参数保留或删除）
  2. 测试邮件后 Firehose 事件和 VDM 数据落 S3；带日期参数的保存查询跑通
  3. 日报在 QQ / 163 / 新浪 / 搜狐网页邮箱显示正常
  4. 模拟器打高退信后收到告警（若模拟器不计入 `Reputation.BounceRate`，就临时调低阈值或 `SetAlarmState` 验证通知链路）
  5. Quick 看板可见，Topic 能答「昨天哪个 ISP 退信最多」，agent 结合运维手册给建议，Routine 跑一次出现在 Feed
  6. 本地 Grafana 导入看板 JSON 后出图
  7. 部署指南、费用估算、已实测 / 未实测清单
