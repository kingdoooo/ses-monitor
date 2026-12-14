# SES deliverability runbook

For marketing and engineering: when bounces, complaints or open rates look wrong, first identify the problem, then act. Data comes from this account's SES events and Virtual Deliverability Manager (VDM). Dates are UTC. Sections 1-7 explain the data, section 8 is what to do when an alarm fires, section 9 is prevention, section 10 is practices from real use, section 11 lists sources.

## 1. The two limits

| Metric | Formula | SES review starts | SES may pause sending | This solution alarms by default |
|---|---|---|---|---|
| Bounce rate | hard bounces / sends | >= 5% | >= 10% | >= 4% |
| Complaint rate | complaints / mail sent to domains that send complaint feedback to SES | >= 0.1% | >= 0.5% | >= 0.08% |

- This solution's alarm lines are the base stack parameters `BounceRateThreshold` / `ComplaintRateThreshold`; the table shows the defaults, which a deployment may have changed. The deployed parameter values are what counts.
- Neither rate uses a fixed time period. SES uses a "representative volume" of your mail, which differs per account and changes with your sending pattern.
- You can still send while under review, but must fix the cause within the review period, or sending may be paused. The CloudWatch metrics `Reputation.BounceRate` / `Reputation.ComplaintRate` are per Region, and this solution is deployed once per Region.
- **Not counted**: mailbox simulator bounces and complaints; messages blocked by this account's suppression list and never sent (`OnAccountSuppressionList`). **Counted**: messages blocked by the SES global suppression list (`Suppressed`), like any other hard bounce.
- Check account status in the SES console -> Reputation metrics (Healthy, Under review, Sending paused, ...) or `EnforcementStatus` from the SES API v2 `GetAccount`. Do not use `SendingEnabled`: it is your own on/off switch and does not change when SES pauses you. SES does **not** emit an EventBridge event for an account-level pause; it adds an "SES sending paused" event to the AWS Health Dashboard and opens a Support case.

## 2. Bounce types

| Type / subtype | Meaning | Action |
|---|---|---|
| Permanent / General | General hard bounce | Remove the address |
| Permanent / NoEmail | Address does not exist | Remove; if many appear in one batch, check where the list came from |
| Permanent / Suppressed | On the SES global suppression list: the address recently hard-bounced for some SES customer (kept up to 14 days); SES did not send | **Counts toward bounce rate**; remove |
| Permanent / OnAccountSuppressionList | On this account's suppression list; SES did not send | Does not count toward bounce rate; remove once confirmed invalid |
| Transient / MailboxFull | Mailbox full | Retry later |
| Transient / MessageTooLarge | Message too large | Shrink the message or attachments |
| Transient / ContentRejected | Content rejected | Check content, links and domain reputation |
| Transient / AttachmentRejected | Attachment rejected | Remove or change the attachment |
| Transient / General | General soft bounce | Watch; if one ISP spikes, read the diagnostic codes |
| Undetermined / Undetermined | SES could not determine the reason | Read the diagnostic code and recipient domain |

On a soft bounce SES keeps retrying for a period of time; if a retry succeeds, the message is delivered. Meanwhile it emits `DeliveryDelay` events whose `expirationTime` is when SES stops retrying; if the message is still not delivered by then, it becomes a bounce. Common `delayType` values:

| `delayType` | Meaning |
|---|---|
| IPFailure | The sending IP is blocked or throttled by the receiver |
| SpamDetected | The receiver detected a large amount of unsolicited mail from your account |
| MailboxFull | Recipient mailbox full |
| RecipientServerError / TransientCommunicationFailure | Temporary receiver issue / temporary SMTP communication failure |
| SendingDeferral | SES deferred the message internally |
| InternalFailure / General / Undetermined | SES internal issue / generic failure / unknown |

## 3. Common diagnostic codes

The diagnostic code is the receiving server's own response. The leading three digits are the SMTP status: 5xx is permanent, 4xx is temporary.

| Code contains | Usually means | Action |
|---|---|---|
| `550 5.1.1`, `user unknown`, `mailbox not found` | Address does not exist | Remove; many of these means poor list quality |
| `552`, `mailbox full`, `quota` | Mailbox full | Soft bounce, retry later |
| `554 5.7.1`, `blocked`, `spam`, `policy` | Blocked by the receiver's anti-spam policy | Check SPF / DKIM / DMARC, sending rate and content; if only one ISP, contact its sender support |
| `421`, `try again later`, `rate limited` | Receiver is throttling | Slow down, send in batches |
| `5.7.26`, `DMARC`, `unauthenticated` | Authentication failed | Check SPF, DKIM, DMARC records and alignment (section 9) |

## 4. Complaint feedback types

| `complaintFeedbackType` | Meaning |
|---|---|
| abuse | Recipient marked it as spam (most common) |
| fraud | Considered fraud or phishing |
| auth-failure | Authentication failure report |
| virus | Virus found |
| not-spam | Receiver says it is not spam (corrects an earlier classification) |
| other | Anything else |

When complaints rise: confirm recipients opted in; make the unsubscribe link obvious in marketing mail and add one-click unsubscribe (section 9); send less often; stop mailing long-inactive addresses. Most ISPs redact the complainer's address, so SES lists the recipients who may have complained. Not every ISP sends complaints back to SES, so the complaint rate only reflects the ISPs that do. **Gmail does not send complaint events to SES** (to protect its users' privacy), so SES complaint events and rates contain no Gmail complaints; see the Gmail spam rate in Google Postmaster Tools. Add a `Feedback-ID` header to your mail (SES supports custom values) to split complaints by campaign or business unit in Postmaster Tools.

## 5. Why open rates are inflated and unreliable

- SES records an "open" when a 1x1 transparent image is downloaded. It measures image loads, not people reading.
- **Inflated**: Apple Mail Privacy Protection downloads remote images in the background, so mail counts as opened on arrival; corporate security gateways pre-scan messages and links; some mailbox providers' image proxies are flagged as bots (in this solution's tests, QQ Mail opens were flagged as likely bots).
- **Deflated**: some clients block images by default; plain-text mail has no tracking image; long messages may be clipped before the tracking image. Put one `{{ses:openTracker}}` placeholder near the top of the body and SES places the tracking image there.
- This solution's open rate = messages sent that day and delivered with at least one open / messages delivered (by send day); several opens of one message count once. Click rate works the same way. "Bots excluded" uses `isBotEvent = 'Unlikely'` from SES events.
- **Watch trends and differences between ISPs, not absolute values.** Click rate is more reliable, but link scanners inflate it too.
- A configuration set can use your own open / click tracking domain so that links no longer show an SES domain.

## 6. Tracing one message

Athena console -> workgroup `ses-monitor` -> Saved queries (the query names are in Chinese; the number prefix identifies each one):

- With a message ID: run "05 一封邮件的全部事件" (all events of one message) and read the Send -> Delivery / Bounce / DeliveryDelay sequence and SMTP responses.
- With only a recipient address: run "06 一个收件人的全部事件" (all events of one recipient).
- Send without Delivery or Bounce: SES may still be retrying (look for DeliveryDelay and its `expirationTime`), or the receiving server has not answered.
- Delivered but the recipient says it never arrived: SES can only confirm that the receiving server accepted it; inbox or spam folder is the receiver's decision. Ask the recipient to check spam, or look at VDM inbox placement data (section 9).

## 7. Why the two data sources differ

- VDM counts all mail in the account but excludes multi-recipient mail and mailbox simulator traffic.
- SES events only cover mail sent through the connected configuration sets, are partitioned by Firehose arrival day, and can contain occasional duplicates.
- The numbers need not match; read each for its trend.

## 8. When an alarm fires

1. **Locate it**: in the report or the dashboard's "by dimension" tab, find which ISP, identity or configuration set is rising; then use sections 2-4 for the cause.
2. **Pause part of the sending if you need to stop the damage** (both affect the current Region only):
   - One configuration set: SES API v2 `PutConfigurationSetSendingOptions` (`SendingEnabled=false`); other configuration sets keep sending.
   - The whole account in this Region: SES API v2 `PutAccountSendingAttributes` (`SendingEnabled=false`).
   - To automate this, the AWS docs describe a CloudWatch alarm + Lambda that pauses sending (section 10). Turn sending back on once fixed.
3. **Clean the list**: remove hard-bounced and complaining addresses. SES accounts created after 2019-11-25 add hard bounces and complaints to the account-level suppression list by default; older accounts must turn it on with `PutAccountSuppressionAttributes`.
4. **Account already under review or paused**: fix the issue as described on the Reputation metrics page, then request a review and answer AWS's follow-up questions.
5. **`Throttling – Maximum sending rate exceeded`** when sending (SMTP `454 Throttling failure`): you exceeded the per-second limit. The error is retriable; slow down or rate-limit in your code. Mail over the daily or per-second quota is dropped by SES and not resent for you.

## 9. Prevention: things to get right every day

Since February 2024 Gmail and Yahoo enforce requirements for bulk senders (more than 5,000 messages a day, or mail that many recipients mark as spam); they are good practice for every mailbox provider:

- **Domain authentication**: send from a **verified domain identity** (with only an email address identity, DKIM does not align and DMARC fails); set up a **custom MAIL FROM domain** so SPF aligns too; publish a DMARC record for the From domain, at least `p=none`, and move to `quarantine` / `reject` once all mail authenticates. Use separate subdomains for marketing and transactional mail.
- **One-click unsubscribe**: bulk mail needs the `List-Unsubscribe` and `List-Unsubscribe-Post: List-Unsubscribe=One-Click` headers (RFC 2369, RFC 8058) plus a visible unsubscribe link in the body; honor unsubscribes within two days. SES subscription management can do this for you (requires Easy DKIM).
- **Complaint rate**: Gmail and Yahoo require a spam rate below 0.3% (see Gmail recipients' rate in Google Postmaster Tools). The SES review line of 0.1% is stricter; follow SES.
- **Domain reputation**: mailbox providers increasingly judge reputation by sending domain, not only by IP, and each subdomain builds its own. Moving to other IPs or Regions does not give a domain a fresh start.
- **Lists**: never buy lists; protect sign-up forms from bots and confirm subscriptions by email; do not enroll recipients in categories they did not ask for.
- **Dedicated IPs**: standard dedicated IPs warm up automatically; warm-up is time-based, up to 45 days, independent of volume. After warm-up, send about 1,000 messages a day to each major mailbox provider from each IP to keep its reputation, and ramp up slowly; a sudden jump may get the IP blocked or throttled. If you do not want to manage warm-up and reputation yourself, use dedicated IPs (managed).
- **Multiple Regions**: SES Global endpoints spread sending across two Regions (active-active, not failover). They copy configuration sets, **but you must add the event destinations in the second Region yourself**; deploy this solution there as well.
- **Several business units or customers in one account**: use SES tenants. Each tenant has its own identities, configuration sets and reputation metrics, and bounces and complaints count against the tenant. A reputation policy (Standard, Strict, None) can pause only that tenant when it crosses a threshold while the others keep sending. Name the tenant with `TenantName` on the API v2 `SendEmail` call or the `X-SES-TENANT` SMTP header. Without tenants, at least give each business its own configuration set and alarms.
- **Check VDM regularly**: the VDM advisor checks DKIM (enabled, key at least 2048 bits, valid DNS records), DMARC, SPF, BIMI and per-ISP complaint rates, with recommendations. VDM also offers per-ISP inbox placement data (sampled, updated hourly) and blocklist monitoring, which show how much mail lands in spam.

## 10. Practices from real use

These come from what SES users do in practice; they are not AWS rules. Take what fits.

- **Filter dead recipient domains before sending**: some recipient domains hard-bounce a lot and almost never deliver, usually typos or domains that no longer exist. Filter them out before sending, or validate addresses at sign-up. To find them, use "Top 10 bounced recipient domains" on the dashboard's bounces and complaints tab or Athena query 03, then confirm on the engagement tab's by-domain table that the domain has almost no deliveries, so you do not drop a healthy domain.
- **Slow down only for the ISP in trouble**: a sudden burst of `421` codes or `DeliveryDelay` (`IPFailure`) at one ISP usually means it is throttling you. Slow down and batch for that ISP only and keep sending to the others. SES has no per-ISP rate setting, so queue and rate-limit by recipient domain in your sending code.
- **Separate transactional and marketing mail**: give each its own configuration set (and dedicated IP pool at high volume) and its own subdomain. Alarms, dashboards and pausing then separate too: if marketing goes wrong, pause only the marketing configuration set (section 8) while sign-in codes and order notices keep flowing.
- **Test with a small batch before a big send**: send first to recipients who opened or clicked recently, check bounce rate, complaint rate and `DeliveryDelay`, then ramp up in batches instead of mailing the whole list at once.
- **After a review or pause, fix the cause; do not move the same mail to another Region or account**: list and content problems travel with the mail and the domain's reputation does not reset, so moving only moves the problem.

## 11. Sources

- Review and pause: [Sending review process FAQs](https://docs.aws.amazon.com/ses/latest/dg/faqs-enforcement.html), [Why is my Amazon SES sending account under review or paused?](https://repost.aws/knowledge-center/ses-resolve-account-review-pause), [Reputation metrics](https://docs.aws.amazon.com/ses/latest/dg/reputation-dashboard-dg.html)
- Suppression: [Account-level suppression list](https://docs.aws.amazon.com/ses/latest/dg/sending-email-suppression-list.html), [Global suppression list](https://docs.aws.amazon.com/ses/latest/dg/sending-email-global-suppression-list.html), [Deliverability concepts](https://docs.aws.amazon.com/ses/latest/dg/send-email-concepts-deliverability.html)
- Event fields (DeliveryDelay and others): [Contents of event data](https://docs.aws.amazon.com/ses/latest/dg/event-publishing-retrieving-sns-contents.html)
- Open / click tracking: [Custom open and click tracking domains](https://docs.aws.amazon.com/ses/latest/dg/configure-custom-open-click-domains.html)
- Pausing: [Automatically pausing for a configuration set](https://docs.aws.amazon.com/ses/latest/dg/monitoring-sender-reputation-pausing-configuration-set.html), [for the entire account](https://docs.aws.amazon.com/ses/latest/dg/monitoring-sender-reputation-pausing-account.html)
- Quotas and throttling: [Sending quota errors](https://docs.aws.amazon.com/ses/latest/dg/manage-sending-quotas-errors.html), [Handling "Maximum sending rate exceeded"](https://aws.amazon.com/blogs/messaging-and-targeting/how-to-handle-a-throttling-maximum-sending-rate-exceeded-error/)
- Gmail / Yahoo requirements: [An Overview of Bulk Sender Changes at Yahoo/Gmail](https://aws.amazon.com/blogs/messaging-and-targeting/an-overview-of-bulk-sender-changes-at-yahoo-gmail/), [Using one-click unsubscribe with Amazon SES](https://aws.amazon.com/blogs/messaging-and-targeting/using-one-click-unsubscribe-with-amazon-ses/), [Subscription management](https://docs.aws.amazon.com/ses/latest/dg/sending-email-subscription-management.html), [DMARC](https://docs.aws.amazon.com/ses/latest/dg/send-email-authentication-dmarc.html)
- Dedicated IPs: [Warming up dedicated IPs (standard)](https://docs.aws.amazon.com/ses/latest/dg/dedicated-ip-warming.html)
- Multiple Regions: [Global endpoints](https://docs.aws.amazon.com/ses/latest/dg/global-endpoints.html)
- VDM: [VDM advisor](https://docs.aws.amazon.com/ses/latest/dg/vdm-advisor.html), [Inbox placement rates](https://docs.aws.amazon.com/ses/latest/dg/vdm-gd-inbox-placement-rates.html)
- Domain reputation: [Best practices for sending email](https://docs.aws.amazon.com/ses/latest/dg/best-practices.html), [Choosing the Right Domain for Optimal Deliverability](https://aws.amazon.com/blogs/messaging-and-targeting/choosing-the-right-domain-for-optimal-deliverability-with-amazon-ses/)
- Tenants: [Tenants](https://docs.aws.amazon.com/ses/latest/dg/tenants.html), [Improve email deliverability with tenant management](https://aws.amazon.com/blogs/messaging-and-targeting/improve-email-deliverability-with-tenant-management-in-amazon-ses/)
- Gmail complaints: [Understanding Google Postmaster Tools (spam complaints) for Amazon SES email senders](https://aws.amazon.com/blogs/messaging-and-targeting/understanding-google-postmaster-tools-spam-complaints-for-amazon-ses-email-senders/)

(Sections 1-9 checked against these sources on 2026-12-13; section 10 is practice, and any SES behavior it mentions was checked against the same sources.)
