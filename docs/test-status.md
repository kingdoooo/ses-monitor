# 实测 / 未实测清单

> PoC 环境：个人 sandbox 账号，us-west-2（SES 已离开 sandbox、VDM 已开），Quick 主 Region us-east-1（Enterprise）。日期 2026-12-11。
> 证据等级：**sandbox** = 在 AWS 账号里真实运行；**unit** = 本地单元测试；**static** = 只做了 cfn-lint / cfn-guard / 代码审阅。

## 验收项

| # | 验收项 | 状态 | 证据 |
|---|---|---|---|
| 1 | 两个模板部署成功 | ✅ base 一次成功；quick 迭代 3 次后成功 | sandbox：base `CREATE_COMPLETE` 后又 `UPDATE_COMPLETE`；quick（BI、DIRECT_QUERY）`CREATE_COMPLETE` |
| 1b | 删栈删干净 | ✅（2026-12-12 / 12-13） | sandbox：按部署指南第 6 节的顺序删。① Quick 里先删 Routine（Mission control → Routines，之后显示「No routines yet」）；② `ses-monitor-quick` 约 95 秒 `DELETE_COMPLETE`，10 个资源都删了；us-west-2、us-east-1 的 Topic、看板、数据集、数据源、主题、分析都是 0，所有能连上的 Quick Region 都没有 Topic，只剩 Quick 自带的系统 agent 和个人 My Space；③ `BucketDeletionPolicy=Delete` 的 bucket 开了版本控制，先删除全部 1103 个对象版本（0 个删除标记），再删 `ses-monitor`，`DELETE_COMPLETE`、41 个资源没有失败事件；之后 bucket 404、Glue 库不存在，名字带 `ses-monitor` 的 workgroup、Lambda、日志组、Scheduler、SNS、告警、Firehose、IAM 角色都是 0，`my-first-configuration-set` 保留且没有事件目标，日报专用 configuration set 已删；④ `ses-monitor-grafana-ra` `DELETE_COMPLETE`，trust anchor、profile、角色都是 0。**删栈不会关掉账号级 Dashboard Q&A**：`DescribeDashboardsQAConfiguration` 仍为 `ENABLED`（模板只改单个看板的 `DataQAEnabledOption`），账号里还有 Pro 用户，按价格页的规则 $250/月不会因为删栈而停止，要停需要管理员关掉账号级设置（用户决定暂时不动）。CloudFormation 控制台 / 部署用的模板桶里 `ses-monitor/` 下的 23 个模板不会随栈删除 |
| 2 | 事件和 VDM 落 S3，带参数的保存查询能跑 | ✅ 事件、VDM、控制台 `?` 弹窗（2026-12-12） | sandbox：Send 42、Delivery 36、Bounce 8、Complaint 3、Open 2；VDM 回填 84 个文件（28 天 × 3 维度）+ 当天 3 个 |；控制台（2026-12-12）：打开 02，点 Run 弹出 Enter parameters，3 个参数框按 `?` 顺序；填 `'isp'`、`'2026-11-14'`、`'2026-12-11'`，Database 选 `ses_monitor` 后 Completed（扫描 111.81 KB，50 行）；表名带库名的新模板部署后，Database 下拉框停在 `default` 也 Completed
| 3 | 日报在国内邮箱显示正常 | ✅ QQ、163、搜狐；新浪不测（2026-12-12 用户决定） | sandbox：2026-12-12 09:00（北京时间）定时日报，三家截图确认表格、条形图、迷你图、中文、链接正常；163 和搜狐在「退信原因」窄列里把长词从中间断开（`Undetermine / d`、`…amazonses.c / om`），QQ 不会。第一次修法（`white-space:nowrap`）部署后重发 12/11 日报，163 仍然断开；2026-12-13 发了一封含 6 种写法的诊断邮件，只有「定宽」在两家都不断（见下方问题表），已改为按内容算列宽；2026-12-13 部署后重发 12/11 日报，163、搜狐里类型、子类型、收件人数、示例收件人都不再断开（用户截图确认）；QQ 顶部提示「部分图片内容已为你隐藏」（日报里没有图片，推测是链接或陌生发件人触发，未证实），搜狐提示含站外链接 |
| 4 | 告警通知 | ✅ 通知链路 | sandbox：SNS 订阅已确认；`SetAlarmState` → ALARM（09:43:02）→ OK（09:44:00）。模拟器退信 8 次后 `Reputation.BounceRate` 仍为 0，**模拟器触发不了真实告警** |
| 5 | Quick 看板 / Topic / agent / Routine | ✅（2026-12-12） | sandbox：BI 档打开看板时 Athena 里 48 条查询全部 SUCCEEDED；`Tier=AI` 更新 quick 栈一次成功（TopicV2、Space、Agent PUBLISHED）；问 agent「昨天哪个 ISP 退信最多？」答 2026-12-11 各 ISP（UNKNOWN_ISP 14、Tencent 3、NetEase 3、Sina 3）退信 0，并指出事件里的退信都来自模拟器，与 Athena 一致；问 550 5.1.1 怎么处理，按运维手册第 1、2、3、6 节作答并标出章节；让 agent 建 Routine（每天 UTC 04:00），试跑约 40 秒，Feed 出现「SES check for Dec 11 (UTC): no anomalies, no baseline」 |
| 6 | Grafana 出图 | ✅ | sandbox：本地 Grafana 12.3.0 + Athena 插件经只读角色跑通全部 10 条不同的查询；只监听 127.0.0.1，匿名访问 401 |
| 8 | 看板改版（5 个 Tab、深色主题，2026-12-11） | ✅ Quick、Grafana | unit：`tests/test_dashboards.py`（同一指标同一分组不跨 Tab、网格每行 36 列排满不重叠、筛选范围指向存在的视图、Grafana 5 个看板互相链接）；static：cfn-lint、botocore 参数校验；sandbox：quick 栈 `UPDATE_COMPLETE`，看板 5 个 Tab 在浏览器里逐页截图确认（主题、横幅、叙述文字、仪表盘、参考线、状态图标、环形图）；Grafana 和新 VDM 数据集的 18 条 SQL 在 Athena 全部 SUCCEEDED；本地 Grafana 12.3.0 加载 5 个看板，顶部链接栏切换正常，逐页截图确认出数 |
| 9 | cfn-guard 安全合规检查（2026-12-12） | ✅ base、quick 均 PASS | static：`scripts/guard.sh`（cfn-guard 3.4.0 + aws-guard-rules-registry `7f7340c`，`rules/aws` 全部规则）；首次 18 项违规，修 2 项、其余 16 项逐条评估后在资源 `Metadata.guard.SuppressedRules` 写明理由（见下节）；sandbox：base 栈 `UPDATE_COMPLETE`，IAM 策略模拟：Grafana / Quick 角色对 `AwsDataCatalog` 和本 workgroup allowed，对其他 catalog implicitDeny；更新后打开 Quick 看板，`ses-monitor-quick` 里 14 条查询全部 SUCCEEDED，本地 Grafana 总览出数 |
| 10 | 多个 configuration set（2026-12-12） | ✅ | sandbox：临时建 `ses-monitor-test-cs2`，`ConfigurationSetNames` 改成两个后两个 set 都有 `ses-monitor-firehose` 事件目标（10 种事件、同一个 Firehose）；经第二个 set 发一封模拟器邮件，Send、Delivery 两个事件约 5 分钟后出现在 `ses-events/dt=2026-12-12/`，`configuration_set` 列正确；改回一个 set 后变更集只有 Remove 第二个事件目标，第一个不受影响；测试 set 已删 |
| 11 | Grafana 经 IAM Roles Anywhere 取凭证（2026-12-12） | ✅ | sandbox：测试 CA（EC P-256，签完删 CA 私钥）+ 栈 `ses-monitor-grafana-ra`（trust anchor、profile、角色）；正确 CN 的证书 `CreateSession` 拿到 1 小时临时凭证，另一个 CN 的证书 403 AccessDenied；base 栈 `GrafanaTrustedRoleArn` 改为该角色后，本地 Grafana（`12.3.0-ubuntu` + `credential_process`）总览出数，`ses-monitor-grafana` 里 9 条查询全部 SUCCEEDED；Admin 直接扮演只读角色被拒（AccessDenied） |
| 7 | 文档 | ✅ | [deploy-guide](deploy-guide.md)、[cost-estimate](cost-estimate.md)、[runbook-zh](../quick/runbook-zh.md) / [runbook-en](../quick/runbook-en.md) |

## 实测中发现的问题（都已处理）

| 现象 | 原因 | 处理 |
|---|---|---|
| `!GetAtt` / `DependsOn` 里引用 `Fn::ForEach` 生成的资源报 cfn-lint E3005 | `&{}` 只能用在循环内的 logical ID 上 | 所有 configuration set 共用一个 SES→Firehose 角色（信任条件限本账号 `configuration-set/*`） |
| Quick SPICE 数据集 `Insufficient SPICE capacity`（409） | 数据 Region 不是 Quick 主 Region，默认没有 SPICE 容量 | 文档写明；PoC 用 DIRECT_QUERY |
| Quick 看板：`FilterGroups scoped to multiple sheets must be scoped to ALL_VISUALS on each sheet` | 一个筛选组跨多个 sheet 时只能作用于全部视图 | 按 sheet 拆筛选组 |
| Quick 看板：`Filter must contain DefaultFilterControlConfiguration…` | 跨 sheet 的筛选要用 CrossSheet 控件 | 加 `DefaultFilterControlConfiguration`，控件改 `CrossSheet` |
| Quick 看板：`Only PrimaryValueFontSize display property can be defined when TargetValue and TrendGroup fields are empty` | 没有趋势 / 目标字段的 KPI 只能设主值字号 | 这类 KPI 只保留 `PrimaryValueFontConfiguration.FontSize` |
| Quick 看板：`INVALID_CONDITIONAL_FORMATTING_EXPRESSION … Unsupported Conditions and Operators` | 条件格式表达式不支持 `AND` | 加计算字段 `bounce_status` / `complaint_status`（0 无数据、1 正常、2 告警、3 审查线），规则写成 `{status} = n` |
| Quick 看板：「上升最多」叙述显示 This insight could not be displayed | 叙述里按下标取 `items[0..2]`，数据不足 3 项时报错 | 改成三张小表（昨天 vs 前一天，按变化排序），Grafana 同样 |
| Quick 网格行高约等于列宽（36 列时约 55px） | 原先按 1 行 ≈ 25px 估算，卡片普遍高一倍 | 横幅 2 行、KPI 4 行、图 5–7 行 |
| Grafana 统计面板显示 No data，查询其实有结果 | `reduceOptions.fields` 正则和 `byRegexp` 匹配的是显示名，`displayName` 改成中文后匹配不上 | 用 `filterFieldsByName` 变换选字段、`byName` 设单位和阈值（有单元测试） |
| Grafana 比率图纵轴到 10000% | 自动量程 | `min: 0`，`axisSoftMax` = 审查线 × 1.2 |
| Grafana Tab 栏会带上旧的单页看板 | 链接按 `ses-monitor` 标签选看板，旧看板也有这个标签 | 链接改用只有 5 个新看板才有的 `ses-monitor-tab` 标签 |
| 本地 Grafana 所有查询失败：`Value '…' at 'roleArn'` | 启动时 `SES_MONITOR_GRAFANA_ROLE_ARN` 填成了示例里的占位符 | 用 base 栈输出 `GrafanaRoleArn` 重建容器 |
| 诊断码原文里带收件人地址，按原文分组时同一种原因被拆成很多行 | 对方服务器的退信原话常带地址 | 分组键里把地址替换成 `***`，按模式归并、统计收件人数，并附最多 3 个**完整**示例收件人（日报、Grafana、Quick 一致；有单元测试）。日报打码改为可选参数 `MaskAddressesInReport`，默认不打码 |
| 日报列出发送量为 0 的 ISP | VDM 导出包含所有 ISP | 只列有发送量的（有单元测试） |
| QQ 邮箱显示「由 …@amazonses.com 代发」 | 发件域名没配自定义 MAIL FROM | 写进部署指南的部署前检查 |
| 改 `ConfigurationSetNames` 后变更集显示「没有变更」 | 用了「使用现有模板」（`UsePreviousTemplate`）；`AWS::LanguageExtensions` 把参数值固化进了处理后的模板（AWS 文档有说明） | 每次改参数都重新上传模板；部署指南已写明 |
| 控制台打开保存的查询，运行报 `TABLE_NOT_FOUND`（表在 `alb_logs_db` 里找） | 打开保存的查询不会切换编辑器的 Database 下拉框，SQL 里的表名没带库名 | 8 条查询的表名改成 `${GlueDatabase}.表名`（单元测试 `test_saved_queries.py`）；sandbox 部署后复测通过 |
| Roles Anywhere 证书拿到了会话，扮演 Grafana 只读角色时报 `not authorized to perform: sts:SetSourceIdentity`，加上后又报 `sts:TagSession` | Roles Anywhere 会话带来源身份（证书 CN）和可传递的会话标签，角色链里下一个角色的信任策略必须允许这两个动作 | 只读角色信任策略加 `sts:SetSourceIdentity`、`sts:TagSession`，Roles Anywhere 角色的权限也加上（跨账号时需要） |
| `aws_signing_helper` 在 Grafana 默认镜像里跑不了 | 默认镜像是 Alpine（musl），官方 Linux 版 helper 按 glibc 构建 | Roles Anywhere 模式用 `grafana/grafana:<版本>-ubuntu`（`docker-compose.rolesanywhere.yml`） |
| 往 Space 上传运维手册报 Access denied（`spaces/…/documents` 401） | 模板给 Space owner 的只有 5 个动作；Quick 界面自己建的 Space 给 owner 14 个（含文档、文件夹） | owner 改为同样的 14 个、viewer 4 个（`UpdateSpacePermissions` 对用户和临时组都验证过） |
| 权限修好后上传仍报 400：`Unable to initialize quick index in this region` | 往 Space 传文件需要账号管理员在该 Region 开通 Quick Index | 不再上传文件：运维手册整份写进 agent 指令（`RunbookLanguage`），并在指令里写明「手册在指令末尾，不要去 Space 找」（第一次 agent 去 Space 找文档失败、改用通用知识） |
| agent 部署后在 chat 里找不到 | agent 归部署它的 IAM 会话，权限为空；CloudFormation 没有 agent 权限属性；新 Quick 界面还要 Install | 部署指南加两步：`update-agent-permissions` 共享给 owner，Customize → Discover → Install |
| 163、搜狐把「退信原因」窄列里的长词从中间断开（`Undetermine / d`） | 两家邮箱页面会把窄单元格里的英文单词拆开；2026-12-13 诊断邮件对比 6 种写法：163 不认样式里的 `white-space:nowrap`，也不认 HTML 属性 `nowrap`；搜狐认样式 `nowrap`、不认属性 `nowrap`，而且会把 `<nobr>` 元素**连同里面的文字一起删掉** | 短列（类型、子类型、收件人数、示例收件人）保留 `nowrap`，再按最长一行算出列宽，同时写 `width` 属性和 `width` / `min-width` 样式（两家都认）；不用 `<nobr>`。单元测试 `test_short_bounce_columns_have_a_fixed_width_that_fits_the_longest_line` |
| QQ 邮箱的打开事件 `isBotEvent` 不是 `Unlikely` | 推测是 QQ 的图片代理预取（未证实） | 写进运维手册 |


## cfn-guard 结果（2026-12-12）

运行：`python3 scripts/build.py && scripts/guard.sh`（规则库钉在 commit `7f7340c`，首次运行下载到临时目录）。

修了的：

| 规则 | 资源 | 改动 |
|---|---|---|
| `IAM_POLICYDOCUMENT_NO_WILDCARD_RESOURCE` | `GrafanaReadRole`、`QuickDataAccessRole` | `athena:GetDataCatalog / ListDatabases / GetDatabase / ListTableMetadata / GetTableMetadata` 收窄到 `datacatalog/AwsDataCatalog`；`ListWorkGroups`、`ListDataCatalogs` 不支持资源级权限，仍是 `*` |
| `S3_BUCKET_SSL_REQUESTS_ONLY` | `DataBucketPolicy` | 条件值从字符串 `"false"` 改为布尔 `false`（IAM 行为不变，规则只认布尔） |

不适用、已抑制的（理由同时写在模板注释里）：

| 规则 | 资源 | 理由 |
|---|---|---|
| `S3_BUCKET_SERVER_SIDE_ENCRYPTION_ENABLED` | `DataBucket` | 误报：`Fn::If` 两个分支都设了 `SSEAlgorithm`，cfn-guard 读不了 `Fn::If` |
| `S3_DEFAULT_ENCRYPTION_KMS` | `DataBucket` | 默认 SSE-S3；需要 SSE-KMS 时填 `KmsKeyArn` |
| `S3_BUCKET_NO_PUBLIC_RW_ACL` | `DataBucket` | 误报：没有 `AccessControl`，`BucketOwnerEnforced` 已禁用 ACL |
| `S3_BUCKET_DEFAULT_LOCK_ENABLED` | `DataBucket` | Object Lock 会阻止按生命周期删除含收件人地址的数据，也删不了栈 |
| `S3_BUCKET_REPLICATION_ENABLED` | `DataBucket` | 按设计单 Region；要副本由客户自己决定 |
| `S3_BUCKET_LOGGING_ENABLED` | `DataBucket` | 需要另一个日志 bucket；有审计要求时用 CloudTrail S3 数据事件 |
| `SNS_ENCRYPTED_KMS` | `AlarmTopic` | CloudWatch 告警不能用 `aws/sns` 密钥发布；消息只含告警元数据 |
| `KINESIS_FIREHOSE_{REDSHIFT,SPLUNK}_…` | `EventsDeliveryStream` | 误报：只有 S3 目标 |
| `CLOUDWATCH_LOG_GROUP_ENCRYPTED` | 3 个日志组 | CloudWatch Logs 默认加密；客户托管密钥要单独写密钥策略 |
| `IAM_NO_INLINE_POLICY_CHECK` | 7 个角色 + quick 的 `CrossAccountRole` | 内联策略只属于这个角色，随栈删除 |
| `IAM_POLICYDOCUMENT_NO_WILDCARD_RESOURCE` | `ExportRole` | `ses:CreateExportJob` 没有资源类型，只能 `*` |
| `IAM_POLICYDOCUMENT_NO_WILDCARD_RESOURCE` | `GrafanaReadRole`、`QuickDataAccessRole` | 收窄后只剩 `ListWorkGroups`、`ListDataCatalogs` 是 `*`（无资源类型） |
| `LAMBDA_CONCURRENCY_CHECK` | 2 个函数 | 预留并发在并发上限为 10 的新账号上会部署失败 |
| `LAMBDA_DLQ_CHECK` | 2 个函数 | 定时任务；失败触发 `Errors` 告警。VDM 导出的下一次运行会补缺的天；**日报不会自动补发**，要手工重发那天（部署指南「补数据和重跑」） |
| `LAMBDA_INSIDE_VPC` | 2 个函数 | 只调 AWS API；放进 VPC 要 NAT 或接口终端节点 |
| `CFN_NO_EXPLICIT_RESOURCE_NAMES` | quick 的 `CrossAccountRole` | 名字必须是 `<QuickDataSourceRoleName>-<Region>`，base 栈的信任策略里写死了这个名字 |

## 未实测

- 删栈时 `BucketDeletionPolicy = Retain`（默认值）的路径：bucket 应保留下来（本次实测的是 `Delete`）
- 跨账号 Quick（`ConsumerAccountRoleArn` 路径）：需要另一个已有 Quick 订阅的账号
- Quick SPICE 模式（需要在 us-west-2 购买 SPICE 容量）
- Quick AI 档的只读组共享（`ViewerGroupArn`：Space viewer 动作集已用临时组验证可接受，agent / topic 的 viewer 访问没实测）、`RunbookLanguage=en`
- Amazon Managed Grafana 接法
- KMS 加密（`KmsKeyArn` 参数）
- 周报、日报的 Outlook / Gmail 显示
- 未开 VDM 的账号
