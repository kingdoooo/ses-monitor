# SES 送达运维手册

给运营和研发看：看到退信、投诉、打开率异常时，先判断是什么问题，再决定怎么处理。数据来自本账号的 SES 事件和 Virtual Deliverability Manager（VDM），日期按 UTC。第 1–7 节用来看懂数据，第 8 节讲告警响了怎么办，第 9 节讲怎么预防，第 10 节是来自实际使用的经验做法，第 11 节是来源。

## 1. 两条红线

| 指标 | 算法 | SES 开始审查账号 | SES 可能暂停发信 | 本方案默认告警 |
|---|---|---|---|---|
| 退信率 | 硬退信 / 发送 | ≥ 5% | ≥ 10% | ≥ 4% |
| 投诉率 | 投诉 / 发往会回传投诉反馈的域名的邮件 | ≥ 0.1% | ≥ 0.5% | ≥ 0.08% |

- 本方案的告警线由 base 栈参数 `BounceRateThreshold` / `ComplaintRateThreshold` 决定，表里是默认值，部署时可能改过；以部署时填的参数为准。
- 两个比率都不按固定时间段算，而是按一段「代表性发送量」来算，发送量不同的账号，这段量的大小也不同。
- 审查期间仍可发信，但要在审查期内解决问题，否则可能被暂停。CloudWatch 里的 `Reputation.BounceRate` / `Reputation.ComplaintRate` 是按 Region 的指标，本方案也是每个 Region 部署一套。
- **不计入**：邮箱模拟器的退信和投诉；被本账号抑制列表拦下、SES 没有发出的邮件（`OnAccountSuppressionList`）。**计入**：被 SES 全局抑制列表拦下的邮件（`Suppressed`），和普通硬退信一样算。
- 账号状态看 SES 控制台 → Reputation metrics（Healthy、Under review、Sending paused 等），或 SES API v2 `GetAccount` 返回的 `EnforcementStatus`。不要看 `SendingEnabled`，那是你自己开关的发信开关，SES 暂停你时它不会变。账号被暂停时 SES **不发** EventBridge 事件，但会在 AWS Health Dashboard 出现「SES sending paused」，并开一个 Support 案例。

## 2. 退信类型

| 类型 / 子类型 | 意思 | 怎么做 |
|---|---|---|
| Permanent / General | 一般性硬退信 | 从名单里删除这个地址 |
| Permanent / NoEmail | 地址不存在 | 删除；同一批名单大量出现时，检查名单来源和采集方式 |
| Permanent / Suppressed | 在 SES 全局抑制列表里：这个地址最近在某个 SES 客户那里硬退信过（最多保留 14 天），SES 没有发出 | **计入退信率**；删除 |
| Permanent / OnAccountSuppressionList | 在本账号的抑制列表里，SES 没有发出 | 不计入退信率；确认地址无效后从名单删除 |
| Transient / MailboxFull | 邮箱满 | 以后可以重试 |
| Transient / MessageTooLarge | 邮件太大 | 缩小邮件或附件 |
| Transient / ContentRejected | 内容被拒 | 检查内容、链接、域名信誉 |
| Transient / AttachmentRejected | 附件被拒 | 去掉或更换附件 |
| Transient / General | 一般性软退信 | 观察；同一个 ISP 突然增多时看诊断码 |
| Undetermined / Undetermined | SES 判断不出原因 | 看诊断码和收件域名 |

软退信时，SES 会在一段时间内反复重试，重试期间送达了就算成功。这期间会产生 `DeliveryDelay` 事件，它的 `expirationTime` 是 SES 放弃重试的时间。到期仍没送达，就会变成一条退信。`delayType` 常见的值：

| `delayType` | 意思 |
|---|---|
| IPFailure | 发信 IP 被对方拦截或限流 |
| SpamDetected | 对方认为你的账号发了大量不请自来的邮件 |
| MailboxFull | 收件人邮箱满 |
| RecipientServerError / TransientCommunicationFailure | 对方服务器临时故障 / 通信临时失败 |
| SendingDeferral | SES 自己推迟发送 |
| InternalFailure / General / Undetermined | SES 内部问题 / 一般性失败 / 原因不明 |

## 3. 常见诊断码

诊断码（`diagnosticCode`）是对方邮件服务器的原话，前面的三位数是 SMTP 状态码：5xx 是永久失败，4xx 是临时失败。

| 诊断码里出现 | 通常意味着 | 处理 |
|---|---|---|
| `550 5.1.1`、`user unknown`、`mailbox not found` | 地址不存在 | 删除地址；大批出现说明名单质量差 |
| `552`、`mailbox full`、`quota` | 邮箱满 | 软退信，可稍后重试 |
| `554 5.7.1`、`blocked`、`spam`、`policy` | 被对方的反垃圾策略拦截 | 检查 SPF / DKIM / DMARC、发信频率、内容；只集中在某一家 ISP 时，联系该 ISP 的发件人支持 |
| `421`、`try again later`、`rate limited` | 对方限流 | 放慢发送速度，分批发送 |
| `5.7.26`、`DMARC`、`unauthenticated` | 认证没通过 | 检查域名的 SPF、DKIM、DMARC 记录和对齐（见第 9 节） |

## 4. 投诉反馈类型

| `complaintFeedbackType` | 意思 |
|---|---|
| abuse | 收件人标记为垃圾邮件（最常见） |
| fraud | 被认为是欺诈或钓鱼 |
| auth-failure | 认证失败报告 |
| virus | 发现病毒 |
| not-spam | 对方认为不是垃圾邮件（纠正之前的误判） |
| other | 其他 |

投诉率升高时：确认收件人是否明确同意接收；营销邮件要有醒目的退订链接，并加一键退订（见第 9 节）；降低发送频率；不要给长期不活跃的地址发信。大多数 ISP 会隐去投诉人地址，SES 给出的投诉收件人是「可能的」投诉人。不是每个 ISP 都向 SES 回传投诉，所以投诉率只反映回传投诉的那些 ISP。**Gmail 不向 SES 回传投诉事件**（为了保护用户隐私），所以 SES 的投诉事件和投诉率里没有 Gmail 用户的投诉；Gmail 的投诉率要到 Google Postmaster Tools 里看。发信时给邮件加 `Feedback-ID` 邮件头（SES 支持自定义值），Postmaster Tools 里就能按活动或业务线分开看投诉。

## 5. 打开率为什么偏高、而且不可信

- SES 用 1×1 透明图片记录「打开」：图片被下载就算一次，测的是「图片被加载」，不是「有人看了」。
- **偏高**：Apple Mail 的隐私保护会在后台预先下载邮件里的图片，邮件一到就算打开；企业安全网关会预先扫描邮件和链接；部分国内邮箱的图片代理也会被识别为机器（本方案实测 QQ 邮箱的打开事件被标为疑似机器）。
- **偏低**：有的客户端默认不加载图片；纯文本邮件没有跟踪图片；邮件过长被截断时，放在末尾的跟踪图片加载不到。可以在正文开头放 `{{ses:openTracker}}` 占位符（只能放一个），SES 会把跟踪图片放到这个位置。
- 本方案的打开率 = 当天发出、已送达的邮件里至少有一次打开的封数 ÷ 送达封数（按发送日期归属），同一封邮件打开多次只算一次；点击率同理。「剔除疑似机器」用的是 SES 事件里的 `isBotEvent = 'Unlikely'`。
- **看趋势、看不同 ISP 之间的相对差异，不看绝对值。**点击率比打开率可靠，但也会被安全网关的链接扫描抬高。
- 可以给 configuration set 配置自己的打开 / 点击跟踪域名，链接里就不会出现 SES 的域名。

## 6. 排查一封邮件

Athena 控制台 → workgroup `ses-monitor` → Saved queries（保存的查询）：

- 知道 Message ID：运行「05 一封邮件的全部事件」，看 Send → Delivery / Bounce / DeliveryDelay 的顺序和 SMTP 响应。
- 只知道收件地址：运行「06 一个收件人的全部事件」。
- 只有 Send 没有 Delivery / Bounce：邮件可能还在重试（看 DeliveryDelay 和它的 `expirationTime`），或者对方服务器长时间没有回应。
- 已送达（有 Delivery）但收件人说没收到：SES 只能确认对方服务器收下了，进收件箱还是垃圾箱由对方决定。可以让收件人查垃圾箱，或者看 VDM 的收件箱位置数据（见第 9 节）。

## 7. 两份数据为什么对不上

- VDM 统计全账号邮件，但不算多收件人邮件和邮件模拟器的流量。
- SES 事件只覆盖接入了 configuration set 的邮件，按 Firehose 收到事件的日期分区，偶尔有重复记录。
- 所以两边的数字不必相等，各自看趋势即可。

## 8. 告警响了怎么办

1. **先定位**：看日报或看板的「分维度」，是哪个 ISP、发件身份、configuration set 在涨；再看第 2–4 节判断原因。
2. **需要止血时先暂停一部分发信**（都只影响当前 Region）：
   - 只停一个 configuration set：SES API v2 `PutConfigurationSetSendingOptions`（`SendingEnabled=false`），其他 configuration set 照常发。
   - 停整个账号在这个 Region 的发信：SES API v2 `PutAccountSendingAttributes`（`SendingEnabled=false`）。
   - 想自动化，可以用 CloudWatch 告警 + Lambda 自动暂停，AWS 文档有现成步骤（见第 10 节）。问题处理完记得重新打开。
3. **清理名单**：删除硬退信和投诉的地址。2019-11-25 之后开通的 SES 账号，账号级抑制列表默认就会自动加入硬退信和投诉的地址；更早的账号要自己用 `PutAccountSuppressionAttributes` 打开。
4. **账号已经被审查或暂停**：按控制台 Reputation metrics 页的提示改正问题，然后申请复审，并回答 AWS 的追问。
5. **发信时报 `Throttling – Maximum sending rate exceeded`**（SMTP 返回 `454 Throttling failure`）：超过了每秒发送上限，这类错误可以重试；在程序里降速或限流。超过每日或每秒配额的邮件，SES 直接丢弃，不会替你重发。

## 9. 预防：日常要做好的几件事

Gmail、Yahoo 从 2024 年 2 月起对大量发信的发件人（每天超过 5000 封，或被很多收件人标为垃圾）提出了硬性要求，这些也是各家邮箱的通行做法：

- **域名认证**：用**已验证的域名身份**发信（只验证邮箱地址时 DKIM 对不齐，DMARC 会失败）；配置**自定义 MAIL FROM 域名**，让 SPF 也对齐；给发件域名发布 DMARC 记录，至少 `p=none`，确认所有邮件都认证通过后再改成 `quarantine` / `reject`。营销邮件和交易邮件最好用不同的子域名，互不影响。
- **一键退订**：批量邮件要带 `List-Unsubscribe` 和 `List-Unsubscribe-Post: List-Unsubscribe=One-Click` 两个邮件头（RFC 2369、RFC 8058），正文里也要有明显的退订链接，两天内处理退订。也可以用 SES 自带的订阅管理（要用 Easy DKIM）。
- **投诉率**：Gmail、Yahoo 要求投诉率低于 0.3%（Gmail 用户的投诉率可在 Google Postmaster Tools 里看）。SES 自己的审查线 0.1% 更严，以 SES 为准。
- **域名信誉**：邮箱服务商越来越按发件域名来评估信誉，不只看 IP；不同子域名各自积累信誉。所以换 IP、换 Region 发信，并不会让域名信誉重新开始。
- **名单**：不买名单；注册表单要防机器人，用确认邮件确认订阅；不要把收件人自动加进他没要的类别。
- **专用 IP**：标准专用 IP 会自动预热，预热按时间进行，最长 45 天，和发送量无关；预热完以后，每个 IP 每天给每家主要邮箱发大约 1000 封来维持信誉，增量要慢，避免突然放量被对方拦截或限流。不想自己管预热和信誉，可以用托管专用 IP（dedicated IPs managed）。
- **多 Region**：SES 的 Global endpoints 可以把发信分布在两个 Region（主备都在用，不是故障切换）。它会同步 configuration set，**但事件目标要在第二个 Region 自己加**；本方案也要在第二个 Region 再部署一套。
- **一个账号里有多个业务方或客户**：用 SES 租户（tenant）。每个租户有自己的发件身份、configuration set 和信誉指标，退信、投诉记在租户名下；可以设信誉策略（Standard、Strict、None），超标时只自动暂停这个租户，其他租户照常发。发信时用 API v2 `SendEmail` 的 `TenantName` 参数或 SMTP 邮件头 `X-SES-TENANT` 指定租户。没用租户时，至少按业务分 configuration set 和告警。
- **定期看 VDM**：VDM advisor 会检查 DKIM（是否开启、密钥是否至少 2048 位、DNS 记录是否有效）、DMARC、SPF、BIMI，以及每家 ISP 的投诉率，并给出建议。VDM 还有按 ISP 的收件箱位置数据（基于抽样、每小时更新）和黑名单监控，可以看邮件有多少进了垃圾箱。

## 10. 实践经验

下面几条来自 SES 用户的实际做法，不是 AWS 的规则，按自己的情况取舍。

- **发信前过滤失效的收件域名**：有的收件域名硬退信很多、几乎没有送达，多半是拼错或已经失效的域名。把它们在发信前过滤掉，或者在注册时就校验。找法：看板「退信与投诉」页的「退信收件域名 Top 10」或 Athena 查询 03 看退信多的域名，再到「互动」页按收件域名的表里确认它几乎没有送达，避免误删正常域名。
- **只对出问题的那家 ISP 降速**：某一家 ISP 突然出现大量 `421` 诊断码或 `DeliveryDelay`（`IPFailure`），通常是对方在限流。只给这家降速、分批，其他 ISP 照常发。SES 没有按 ISP 限速的开关，要在发信程序里按收件域名分队列控速。
- **交易邮件和营销邮件分开**：各用一个 configuration set（量大时再各配一个专用 IP 池）和各自的子域名。这样告警、看板、暂停都能分开：营销邮件出问题时，只停营销的 configuration set（第 8 节），验证码、订单通知照常发。
- **大批量发送前先小批量试发**：先发给最近有打开或点击的收件人，看退信率、投诉率和 `DeliveryDelay` 正常，再分批放量；不要一开始就发全量名单。
- **被审查或暂停后，先解决问题，不要把同样的邮件挪到别的 Region 或账号去发**：名单和内容的问题跟着邮件走，域名信誉也不会因此重置，换地方发只会把问题带过去。

## 11. 来源

- 审查与暂停：[Sending review process FAQs](https://docs.aws.amazon.com/ses/latest/dg/faqs-enforcement.html)、[Why is my Amazon SES sending account under review or paused?](https://repost.aws/knowledge-center/ses-resolve-account-review-pause)、[Reputation metrics](https://docs.aws.amazon.com/ses/latest/dg/reputation-dashboard-dg.html)
- 抑制列表：[Account-level suppression list](https://docs.aws.amazon.com/ses/latest/dg/sending-email-suppression-list.html)、[Global suppression list](https://docs.aws.amazon.com/ses/latest/dg/sending-email-global-suppression-list.html)、[Deliverability concepts](https://docs.aws.amazon.com/ses/latest/dg/send-email-concepts-deliverability.html)
- 事件字段（DeliveryDelay 等）：[Contents of event data](https://docs.aws.amazon.com/ses/latest/dg/event-publishing-retrieving-sns-contents.html)
- 打开 / 点击跟踪：[Custom open and click tracking domains](https://docs.aws.amazon.com/ses/latest/dg/configure-custom-open-click-domains.html)
- 暂停发信：[Automatically pausing for a configuration set](https://docs.aws.amazon.com/ses/latest/dg/monitoring-sender-reputation-pausing-configuration-set.html)、[for the entire account](https://docs.aws.amazon.com/ses/latest/dg/monitoring-sender-reputation-pausing-account.html)
- 配额与限流：[Sending quota errors](https://docs.aws.amazon.com/ses/latest/dg/manage-sending-quotas-errors.html)、[Handling "Maximum sending rate exceeded"](https://aws.amazon.com/blogs/messaging-and-targeting/how-to-handle-a-throttling-maximum-sending-rate-exceeded-error/)
- Gmail / Yahoo 要求：[An Overview of Bulk Sender Changes at Yahoo/Gmail](https://aws.amazon.com/blogs/messaging-and-targeting/an-overview-of-bulk-sender-changes-at-yahoo-gmail/)、[Using one-click unsubscribe with Amazon SES](https://aws.amazon.com/blogs/messaging-and-targeting/using-one-click-unsubscribe-with-amazon-ses/)、[Subscription management](https://docs.aws.amazon.com/ses/latest/dg/sending-email-subscription-management.html)、[DMARC](https://docs.aws.amazon.com/ses/latest/dg/send-email-authentication-dmarc.html)
- 专用 IP：[Warming up dedicated IPs (standard)](https://docs.aws.amazon.com/ses/latest/dg/dedicated-ip-warming.html)
- 多 Region：[Global endpoints](https://docs.aws.amazon.com/ses/latest/dg/global-endpoints.html)
- VDM：[VDM advisor](https://docs.aws.amazon.com/ses/latest/dg/vdm-advisor.html)、[Inbox placement rates](https://docs.aws.amazon.com/ses/latest/dg/vdm-gd-inbox-placement-rates.html)
- 域名信誉：[Best practices for sending email](https://docs.aws.amazon.com/ses/latest/dg/best-practices.html)、[Choosing the Right Domain for Optimal Deliverability](https://aws.amazon.com/blogs/messaging-and-targeting/choosing-the-right-domain-for-optimal-deliverability-with-amazon-ses/)
- 租户：[Tenants](https://docs.aws.amazon.com/ses/latest/dg/tenants.html)、[Improve email deliverability with tenant management](https://aws.amazon.com/blogs/messaging-and-targeting/improve-email-deliverability-with-tenant-management-in-amazon-ses/)
- Gmail 投诉：[Understanding Google Postmaster Tools (spam complaints) for Amazon SES email senders](https://aws.amazon.com/blogs/messaging-and-targeting/understanding-google-postmaster-tools-spam-complaints-for-amazon-ses-email-senders/)

（第 1–9 节于 2026-12-13 按以上来源核对；第 10 节是经验做法，涉及 SES 行为的部分同样按以上来源核对。）
