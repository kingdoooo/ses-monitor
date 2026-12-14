"""Generate templates/ses-monitor-quick.yaml (Amazon Quick Sight data source, datasets,
dashboard; Tier=AI adds a TopicV2, a Space with the dashboard and topic, and a published chat agent).

The template is generated because a Quick Sight dashboard Definition is long and repetitive.
Edit this script, not the YAML. Long-form intrinsics ({"Fn::Sub": ...}) keep it plain YAML.
"""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
import quick_dashboard  # noqa: E402

ROOT = pathlib.Path(__file__).resolve().parent.parent
DB = "${GlueDatabaseName}"
SINCE = "date_format(date_add('day', -{days}, current_date), '%Y-%m-%d')"
# Raw SES events: 400 days at 50k mails a day is ~13 GB of GZIP JSON, over the workgroup's 10 GB per-query cutoff
# (and every DIRECT_QUERY visual would scan it). Event-based datasets look back EventsLookbackDays instead.
EVENTS_SINCE = SINCE.format(days="${EventsLookbackDays}")
ISSUES_SINCE = SINCE.format(days="least(${EventsLookbackDays}, 90)")  # per-recipient detail: at most 90 days
# Firehose names an object by the arrival time of its EARLIEST record, so an event of the window's first day can sit
# in the partition before it: the event datasets scan one partition more and keep only the window's event days.
SCAN = "date_format(date_add('day', -({days}) - 1, current_date), '%Y-%m-%d')"
EVENTS_SCAN = SCAN.format(days="${EventsLookbackDays}")
ISSUES_SCAN = SCAN.format(days="least(${EventsLookbackDays}, 90)")
EVENT_DAY = ('substr(coalesce(bounce."timestamp", complaint."timestamp", delivery."timestamp", "open"."timestamp", '
             'click."timestamp", deliverydelay."timestamp", subscription."timestamp", mail."timestamp"), 1, 10)')

def domain_of(expr):
    """Recipient domain: after the LAST @ (a quoted local part may contain @); '(invalid)' when there is none."""
    return f"coalesce(lower(regexp_extract({expr}, '@([^@]+)$', 1)), '(invalid)')"


# The event's own recipient: bounced, complaining or delivered; the first one only (see the topic text).
EVENT_RECIPIENT = ("coalesce(element_at(bounce.bouncedrecipients, 1).emailaddress, "
                   "element_at(complaint.complainedrecipients, 1).emailaddress, "
                   "element_at(delivery.recipients, 1), element_at(mail.destination, 1))")

# Same address regex as src/daily_report.py (ADDRESS_SQL_REGEX) and scripts/gen_grafana.py.
ADDRESS_SQL_REGEX = r'("(?:[^"\\]|\\.)*"|[^\s<>"(),;:@\[\]]+)@(\[[^\]]*\]|[A-Za-z0-9.-]+)'


def sub(s):
    return {"Fn::Sub": s}


def ref(x):
    return {"Ref": x}


# ---------------- datasets ----------------
DATASETS = {
    "vdm": {
        "name": "ses-monitor VDM daily",
        "sql": f"""SELECT CAST(date_parse(dt, '%Y-%m-%d') AS timestamp) AS day, dim, dim_value,
  send_volume AS sends, delivery_volume AS delivered, permanent_bounce_volume AS hard_bounces,
  transient_bounce_volume AS soft_bounces, complaint_volume AS complaints, open_volume AS opens,
  click_volume AS clicks, delivery_open_volume AS delivered_open_tracked,
  delivery_click_volume AS delivered_click_tracked, delivery_complaint_volume AS delivered_fbl,
  sum(permanent_bounce_volume) OVER (PARTITION BY dt, dim)
    / nullif(sum(send_volume) OVER (PARTITION BY dt, dim), 0) AS day_bounce_rate,
  sum(complaint_volume) OVER (PARTITION BY dt, dim)
    / nullif(sum(delivery_complaint_volume) OVER (PARTITION BY dt, dim), 0) AS day_complaint_rate
FROM "{DB}"."vdm_metrics" WHERE dt >= {SINCE.format(days=400)}""",
        # day_*_rate: the whole day's rate within one dim (isp / identity / configuration-set), repeated on each row
        # of that day, so the dashboard can count days over a threshold without level-aware calculations.
        "columns": [("day", "DATETIME"), ("dim", "STRING"), ("dim_value", "STRING")] + [
            (c, "DECIMAL") for c in ("sends", "delivered", "hard_bounces", "soft_bounces", "complaints", "opens",
                                     "clicks", "delivered_open_tracked", "delivered_click_tracked", "delivered_fbl",
                                     "day_bounce_rate", "day_complaint_rate")],
    },
    "events": {
        "name": "ses-monitor events daily",
        "sql": f"""SELECT CAST(date_parse({EVENT_DAY}, '%Y-%m-%d') AS timestamp) AS day,
  coalesce(element_at(mail.tags['ses:configuration-set'], 1), '(none)') AS configuration_set,
  eventtype AS event_type, coalesce(bounce.bouncetype, '') AS bounce_type,
  coalesce(bounce.bouncesubtype, '') AS bounce_subtype,
  coalesce("open".isbotevent, click.isbotevent, '') AS bot,
  {domain_of(EVENT_RECIPIENT)} AS recipient_domain,
  count(*) AS events, count(DISTINCT mail.messageid) AS messages
FROM "{DB}"."ses_events" WHERE dt >= {EVENTS_SCAN} AND {EVENT_DAY} >= {EVENTS_SINCE}
GROUP BY 1, 2, 3, 4, 5, 6, 7""",
        "columns": [("day", "DATETIME"), ("configuration_set", "STRING"), ("event_type", "STRING"),
                    ("bounce_type", "STRING"), ("bounce_subtype", "STRING"), ("bot", "STRING"),
                    ("recipient_domain", "STRING"), ("events", "INTEGER"), ("messages", "INTEGER")],
    },
    "issues": {
        "name": "ses-monitor bounces and complaints (up to 90 days)",
        # DISTINCT: Firehose delivers at least once, so the same feedback for one recipient can arrive twice.
        "sql": f"""SELECT DISTINCT CAST(date_trunc('day', from_iso8601_timestamp(bounce."timestamp")) AS timestamp) AS day,
  'Bounce' AS kind, mail.messageid AS message_id, r.emailaddress AS recipient,
  {domain_of("r.emailaddress")} AS recipient_domain,
  bounce.bouncetype AS bounce_type, bounce.bouncesubtype AS bounce_subtype,
  coalesce(substr(r.diagnosticcode, 1, 200), '(none)') AS diagnostic_code,
  coalesce(substr(regexp_replace(r.diagnosticcode, '{ADDRESS_SQL_REGEX}', '***'), 1, 200), '(none)') AS diagnostic_pattern,
  '' AS feedback_type,
  coalesce(element_at(mail.tags['ses:configuration-set'], 1), '(none)') AS configuration_set,
  mail.commonheaders.subject AS subject, bounce.feedbackid AS feedback_id
FROM "{DB}"."ses_events" CROSS JOIN UNNEST(bounce.bouncedrecipients) AS t(r)
WHERE dt >= {ISSUES_SCAN} AND eventtype = 'Bounce' AND substr(bounce."timestamp", 1, 10) >= {ISSUES_SINCE}
UNION ALL
SELECT DISTINCT CAST(date_trunc('day', from_iso8601_timestamp(complaint."timestamp")) AS timestamp),
  'Complaint', mail.messageid, r.emailaddress, {domain_of("r.emailaddress")},
  '', '', '', '', coalesce(complaint.complaintfeedbacktype, '(not provided)'),
  coalesce(element_at(mail.tags['ses:configuration-set'], 1), '(none)'), mail.commonheaders.subject,
  complaint.feedbackid
FROM "{DB}"."ses_events" CROSS JOIN UNNEST(complaint.complainedrecipients) AS t(r)
WHERE dt >= {ISSUES_SCAN} AND eventtype = 'Complaint' AND substr(complaint."timestamp", 1, 10) >= {ISSUES_SINCE}""",
        "columns": [("day", "DATETIME"), ("kind", "STRING"), ("message_id", "STRING"), ("recipient", "STRING"),
                    ("recipient_domain", "STRING"), ("bounce_type", "STRING"), ("bounce_subtype", "STRING"),
                    ("diagnostic_code", "STRING"), ("diagnostic_pattern", "STRING"), ("feedback_type", "STRING"),
                    ("configuration_set", "STRING"),
                    ("subject", "STRING"), ("feedback_id", "STRING")],
    },
    "engagement": {
        "name": "ses-monitor engagement by send day",
        "sql": f"""WITH d AS (
  -- one row per message: a message can have several Delivery events (one per recipient batch)
  SELECT mail.messageid AS id, min(substr(mail."timestamp", 1, 10)) AS send_day,
         min(coalesce(element_at(mail.tags['ses:configuration-set'], 1), '(none)')) AS cs,
         min_by({domain_of("element_at(delivery.recipients, 1)")}, delivery."timestamp") AS dom
  FROM "{DB}"."ses_events" WHERE dt >= {EVENTS_SCAN} AND eventtype = 'Delivery'
  GROUP BY mail.messageid
  HAVING min(substr(mail."timestamp", 1, 10)) >= {EVENTS_SINCE}),
ev AS (
  SELECT mail.messageid AS id,
         max(if(eventtype = 'Open', 1, 0)) AS o_all,
         max(if(eventtype = 'Open' AND "open".isbotevent = 'Unlikely', 1, 0)) AS o_h,
         max(if(eventtype = 'Click', 1, 0)) AS k_all,
         max(if(eventtype = 'Click' AND click.isbotevent = 'Unlikely', 1, 0)) AS k_h
  FROM "{DB}"."ses_events" WHERE dt >= {EVENTS_SCAN} AND eventtype IN ('Open', 'Click') GROUP BY 1)
SELECT CAST(date_parse(d.send_day, '%Y-%m-%d') AS timestamp) AS day, d.cs AS configuration_set,
       d.dom AS recipient_domain, count(*) AS delivered,
       sum(coalesce(ev.o_h, 0)) AS opened_human, sum(coalesce(ev.o_all, 0)) AS opened_raw,
       sum(coalesce(ev.k_h, 0)) AS clicked_human, sum(coalesce(ev.k_all, 0)) AS clicked_raw
FROM d LEFT JOIN ev ON ev.id = d.id GROUP BY 1, 2, 3""",
        "columns": [("day", "DATETIME"), ("configuration_set", "STRING"), ("recipient_domain", "STRING"),
                    ("delivered", "INTEGER"), ("opened_human", "INTEGER"), ("opened_raw", "INTEGER"),
                    ("clicked_human", "INTEGER"), ("clicked_raw", "INTEGER")],
    },
}

DS_OWNER = ["quicksight:DescribeDataSet", "quicksight:DescribeDataSetPermissions", "quicksight:PassDataSet",
            "quicksight:DescribeIngestion", "quicksight:ListIngestions", "quicksight:UpdateDataSet",
            "quicksight:DeleteDataSet", "quicksight:CreateIngestion", "quicksight:CancelIngestion",
            "quicksight:UpdateDataSetPermissions"]
SRC_OWNER = ["quicksight:DescribeDataSource", "quicksight:DescribeDataSourcePermissions", "quicksight:PassDataSource",
             "quicksight:UpdateDataSource", "quicksight:DeleteDataSource", "quicksight:UpdateDataSourcePermissions"]
DASH_OWNER = ["quicksight:DescribeDashboard", "quicksight:ListDashboardVersions",
              "quicksight:UpdateDashboardPermissions", "quicksight:QueryDashboard", "quicksight:UpdateDashboard",
              "quicksight:DeleteDashboard", "quicksight:DescribeDashboardPermissions",
              "quicksight:UpdateDashboardPublishedVersion"]
THEME_OWNER = ["quicksight:DescribeTheme", "quicksight:DescribeThemeAlias", "quicksight:ListThemeAliases",
               "quicksight:ListThemeVersions", "quicksight:UpdateTheme", "quicksight:UpdateThemeAlias",
               "quicksight:CreateThemeAlias", "quicksight:DeleteTheme", "quicksight:DeleteThemeAlias",
               "quicksight:DescribeThemePermissions", "quicksight:UpdateThemePermissions"]
THEME_VIEWER = ["quicksight:DescribeTheme", "quicksight:DescribeThemeAlias", "quicksight:ListThemeAliases",
                "quicksight:ListThemeVersions"]
DASH_VIEWER = ["quicksight:DescribeDashboard", "quicksight:ListDashboardVersions", "quicksight:QueryDashboard"]
DS_VIEWER = ["quicksight:DescribeDataSet", "quicksight:DescribeDataSetPermissions", "quicksight:PassDataSet",
             "quicksight:DescribeIngestion", "quicksight:ListIngestions"]
# Space / agent action sets (2026-12-12): the space owner set is what the Quick UI grants on a space it creates;
# without the document / folder actions the owner cannot upload files (the runbook) and gets "Access denied".
# Both sets were accepted by UpdateSpacePermissions for a user and a group. The agent accepts only these two sets;
# CloudFormation cannot set agent permissions (no property).
SPACE_OWNER = ["quicksight:DescribeSpace", "quicksight:UpdateSpace", "quicksight:DeleteSpace",
               "quicksight:DescribeSpacePermissions", "quicksight:UpdateSpacePermissions",
               "quicksight:CreateDocument", "quicksight:GetDocument", "quicksight:ListDocument", "quicksight:DeleteDocument",
               "quicksight:CreateSpaceFolder", "quicksight:UpdateSpaceFolder", "quicksight:DeleteSpaceFolder",
               "quicksight:ListSpaceFolderMembers", "quicksight:MoveSpaceFolderMember"]
SPACE_VIEWER = ["quicksight:DescribeSpace", "quicksight:GetDocument", "quicksight:ListDocument",
                "quicksight:ListSpaceFolderMembers"]
AGENT_OWNER = ["quicksight:DescribeAgent", "quicksight:UpdateAgent", "quicksight:DeleteAgent",
               "quicksight:DescribeAgentPermissions", "quicksight:UpdateAgentPermissions"]
AGENT_VIEWER = ["quicksight:DescribeAgent"]

# ---------------- AI tier texts ----------------
TOPIC_INSTRUCTIONS = """Amazon SES sending data of this AWS account. All dates are UTC calendar days.

Datasets:
- VDM daily (vdm): one row per UTC day and dimension value, from Virtual Deliverability Manager exports.
  Column dim names the dimension: 'isp' (mailbox provider, for example Gmail, Tencent = QQ Mail, NetEase = 163/126,
  Sina, Sohu), 'identity' (sending domain or address) or 'configuration-set'. Always filter dim to exactly one value;
  never add rows of different dim values together, each dim counts the same mail again.
  sends = sent messages, delivered, hard_bounces (permanent), soft_bounces (transient), complaints,
  delivered_fbl = delivered to providers that send complaint feedback.
  Bounce rate = sum(hard_bounces) / sum(sends). Complaint rate = sum(complaints) / sum(delivered_fbl).
  Delivery rate = sum(delivered) / sum(sends). VDM does not count mailbox simulator traffic or multi-recipient mail.
- events daily (events): SES events delivered by Firehose, per UTC day of the event time (when the bounce, delivery,
  open and so on happened; Send and Reject use the send time), configuration set, event_type
  (Send, Delivery, Bounce, Complaint, Open, Click, Reject, DeliveryDelay, RenderingFailure, Subscription),
  bounce type and subtype, recipient domain (the first recipient of the event only: for bounces or complaints by
  recipient or by domain, use the issues dataset instead, it has one row per recipient). Use it for event
  counts and bounce subtypes; it only covers the configuration sets connected to ses-monitor and the last
  EventsLookbackDays days by event time. Saved Athena query 07 counts by Firehose arrival day instead, so it can
  differ by a day.
- bounces and complaints, up to 90 days (issues): one row per bounced or complaining recipient, with
  diagnostic_code (the first 200 characters of the receiving server's reply) and diagnostic_pattern (the whole reply
  with addresses replaced by ***, then cut to 200 characters; use it to group reasons). Each column drops whatever
  lies past its own 200 characters, so two replies can look the same in diagnostic_code and still differ in
  diagnostic_pattern. For the full text point the user to saved Athena query 03.
- engagement by send day (engagement): delivered, opened_human / clicked_human (isBotEvent = Unlikely) and raw counts.

Conventions:
- "Yesterday" is the previous UTC day. "Compared with the last 7 days" means the average of the 7 UTC days
  before yesterday.
- Thresholds: Amazon SES starts reviewing the account at bounce rate 5% and complaint rate 0.1%. ses-monitor's
  alarms default to 4% and 0.08%, but each deployment sets its own in the base stack parameters
  BounceRateThreshold and ComplaintRateThreshold, which this data does not contain: call 4% / 0.08% the default
  alarm lines, never this deployment's, and say the actual values are in those parameters.
- Show rates as percentages, bounce rate with 2 decimals and complaint rate with 3 decimals.
- Only list dimension values that have sends > 0.
"""

AGENT_PROMPT = {
    "Identity": ("You are the email deliverability assistant for the team that sends mail with Amazon SES. You read "
                 "the ses-monitor dashboard and topic for numbers and the ses-monitor runbook for causes and fixes."),
    "Tone": "Calm, direct and practical, like an experienced deliverability engineer.",
    "OutputStyle": ("Answer in the language of the question (usually Chinese). Start with the conclusion, then the "
                    "numbers in a short table, then causes and next steps as a short list."),
    "ResponseLength": "Short: under 200 words unless the user asks for detail.",
    "CustomInstructions": (
        "Use the ses-monitor topic for every number and never estimate or invent one. Say which UTC dates and which "
        "data source (VDM or SES events) a number comes from. Compare bounce and complaint rates with the Amazon SES "
        "review lines (5%, 0.1%) and with ses-monitor's default alarm lines (4%, 0.08%). A deployment can set other "
        "alarm lines in the base stack parameters BounceRateThreshold and ComplaintRateThreshold, which you cannot "
        "see: call 4% / 0.08% the defaults, never this deployment's alarm lines. When asked why or what to do, use the ses-monitor "
        "runbook, which is included in full at the end of these instructions (do not search the space or other "
        "documents for it): bounce types, common diagnostic codes, complaint feedback types, why open rates are "
        "unreliable, how to trace one message. Name the runbook section you used. If the data is "
        "empty for the period, say so and suggest a wider date range. VDM excludes mailbox simulator traffic, so "
        "simulator bounces only appear in the SES events datasets."),
}
RUNBOOK_HEADER = "\n\n=== ses-monitor runbook (full text) ===\n\n"


def agent_instructions(lang):
    """Agent instructions with the runbook appended. Files uploaded to a space need a Quick Index in that Region
    (an account admin setup), so the runbook travels inside the instructions instead (limit 350000 characters)."""
    runbook = (ROOT / "quick" / f"runbook-{lang}.md").read_text(encoding="utf-8").strip()
    return AGENT_PROMPT["CustomInstructions"] + RUNBOOK_HEADER.format(lang=lang) + runbook


AGENT_STARTERS = [
    "昨天哪个 ISP 退信最多？",
    "最近 7 天退信率和投诉率离 SES 审查线还有多远？",
    "昨天哪些 ISP 或发件身份的退信率比前 7 天平均明显升高？结合运维手册给出原因和建议",
]
AGENT_WELCOME = ("可以问我 SES 的送达数据（发送、退信、投诉、打开，按 ISP / 发件身份 / configuration set），"
                 "我会结合运维手册给出原因和处理建议。所有日期按 UTC。")


def perms(owner_actions, viewer_actions=None):
    p = [{"Principal": ref("OwnerPrincipalArn"), "Actions": owner_actions}]
    if viewer_actions:
        return {"Fn::If": ["HasViewers", p + [{"Principal": ref("ViewerGroupArn"), "Actions": viewer_actions}], p]}
    return p


# ---------------- template ----------------
def template():
    res = {}
    res["CrossAccountRole"] = {
        "Type": "AWS::IAM::Role", "Condition": "CrossAccount",
        "Metadata": {"com.aws.cloudformation.Context": {
            "why": "Quick assumes this role, which assumes the data account role (ConsumerAccountRoleArn)",
            "must": ["name must be <QuickDataSourceRoleName>-<Region>, the role the base stack trust policy names; "
                     "the Region suffix lets one Quick account serve several SES Regions"]},
            # cfn-guard: fixed name is required (see must above); the inline policy belongs to this role only.
            "guard": {"SuppressedRules": ["CFN_NO_EXPLICIT_RESOURCE_NAMES", "IAM_NO_INLINE_POLICY_CHECK"]}},
        "Properties": {
            "RoleName": sub("${QuickDataSourceRoleName}-${AWS::Region}"),
            "AssumeRolePolicyDocument": {"Version": "2012-10-17", "Statement": [{
                "Effect": "Allow", "Principal": {"Service": "quicksight.amazonaws.com"}, "Action": "sts:AssumeRole",
                "Condition": {"StringEquals": {"aws:SourceAccount": ref("AWS::AccountId")},
                              "ArnLike": {"aws:SourceArn": sub("arn:${AWS::Partition}:quicksight:${AWS::Region}:${AWS::AccountId}:datasource/*")}}}]},
            "Policies": [{"PolicyName": "assume-data-role", "PolicyDocument": {"Version": "2012-10-17", "Statement": [{
                "Effect": "Allow", "Action": "sts:AssumeRole", "Resource": ref("DataAccessRoleArn")}]}}]}}
    res["DataSource"] = {
        "Type": "AWS::QuickSight::DataSource",
        "Properties": {
            "AwsAccountId": ref("AWS::AccountId"), "DataSourceId": sub("${ResourcePrefix}-athena"),
            "Name": sub("${ResourcePrefix} Athena"), "Type": "ATHENA",
            "DataSourceParameters": {"AthenaParameters": {
                "WorkGroup": ref("AthenaWorkGroup"),
                "RoleArn": {"Fn::If": ["CrossAccount", {"Fn::GetAtt": ["CrossAccountRole", "Arn"]}, ref("DataAccessRoleArn")]},
                "ConsumerAccountRoleArn": {"Fn::If": ["CrossAccount", ref("DataAccessRoleArn"), ref("AWS::NoValue")]}}},
            "Permissions": perms(SRC_OWNER)}}
    for key, d in DATASETS.items():
        lid = f"DataSet{key.capitalize()}"
        topic_only = key not in quick_dashboard.DATASET_KEYS  # only the AI tier's topic reads it
        res[lid] = {
            "Type": "AWS::QuickSight::DataSet", **({"Condition": "AiTier"} if topic_only else {}),
            "Properties": {
                "AwsAccountId": ref("AWS::AccountId"), "DataSetId": sub(f"${{ResourcePrefix}}-{key}"),
                "Name": sub(f"${{ResourcePrefix}} {d['name'].split(' ', 1)[1]}"),
                "ImportMode": ref("ImportMode"),
                "PhysicalTableMap": {key: {"CustomSql": {
                    "DataSourceArn": {"Fn::GetAtt": ["DataSource", "Arn"]}, "Name": key, "SqlQuery": sub(d["sql"]),
                    "Columns": [{"Name": n, "Type": t} for n, t in d["columns"]]}}},
                "LogicalTableMap": {key: {"Alias": key, "Source": {"PhysicalTableId": key}}},
                "Permissions": perms(DS_OWNER, DS_VIEWER)}}
        res[f"Refresh{key.capitalize()}"] = {
            "Type": "AWS::QuickSight::RefreshSchedule", "Condition": "SpiceAi" if topic_only else "Spice",
            "Properties": {
                "AwsAccountId": ref("AWS::AccountId"), "DataSetId": sub(f"${{ResourcePrefix}}-{key}"),
                "Schedule": {"ScheduleId": sub(f"${{ResourcePrefix}}-{key}-daily"), "RefreshType": "FULL_REFRESH",
                             "ScheduleFrequency": {"Interval": "DAILY", "TimeOfTheDay": ref("RefreshTimeUtc"),
                                                   "TimeZone": "UTC"}}},
            "DependsOn": lid}
    res["Theme"] = {
        "Type": "AWS::QuickSight::Theme",
        "Metadata": {"com.aws.cloudformation.Context": {
            "why": "dark navy look shared by all sheets; colors and their validation live in scripts/quick_dashboard.py",
            "must": ["status colors (green, amber, red) are for thresholds only, never for series"]}},
        "Properties": {
            "AwsAccountId": ref("AWS::AccountId"), "ThemeId": sub("${ResourcePrefix}-theme"),
            "Name": sub("${ResourcePrefix} dark"), "BaseThemeId": "MIDNIGHT",
            "Configuration": quick_dashboard.THEME, "VersionDescription": "ses-monitor dark navy",
            "Permissions": perms(THEME_OWNER, THEME_VIEWER)}}
    res["Dashboard"] = {
        "Type": "AWS::QuickSight::Dashboard",
        "Metadata": {"com.aws.cloudformation.Context": {
            "must": ["BI tier keeps DataQAEnabledOption DISABLED (dashboard Q&A triggers the 250 USD account fee)",
                     "a metric with a given grouping appears on one sheet only (tests/test_dashboards.py)"],
            "why": "same five tabs as the Grafana dashboards; date filter is cross-dataset on column day"}},
        "Properties": {
            "AwsAccountId": ref("AWS::AccountId"), "DashboardId": sub("${ResourcePrefix}-dashboard"),
            "Name": sub("${ResourcePrefix} SES deliverability"),
            "ThemeArn": {"Fn::GetAtt": ["Theme", "Arn"]},
            "Definition": definition(),
            "DashboardPublishOptions": {
                "AdHocFilteringOption": {"AvailabilityStatus": "ENABLED"},
                "ExportToCSVOption": {"AvailabilityStatus": "ENABLED"},
                "SheetControlsOption": {"VisibilityState": "EXPANDED"},
                "DataQAEnabledOption": {"AvailabilityStatus": {"Fn::If": ["AiTier", "ENABLED", "DISABLED"]}}},
            "Permissions": perms(DASH_OWNER, DASH_VIEWER)}}
    # ---------------- AI tier ----------------
    res["Topic"] = {
        "Type": "AWS::QuickSight::TopicV2", "Condition": "AiTier",
        "Metadata": {"com.aws.cloudformation.Context": {
            "why": "semantic-view topic over all four datasets; the instructions define dims, rates, UTC and thresholds",
            "must": ["no Permissions: TopicV2 has no permissions API (the old one rejects V2 topics); the creator owns it",
                     "all datasets must use the same ImportMode"]}},
        "Properties": {
            "AwsAccountId": ref("AWS::AccountId"), "TopicId": sub("${ResourcePrefix}-topic"),
            "Name": sub("${ResourcePrefix} SES deliverability"),
            "Description": "Amazon SES sends, bounces, complaints and engagement by day, ISP, identity and configuration set (UTC).",
            "DataSets": [{"DataSetArn": {"Fn::GetAtt": [f"DataSet{k.capitalize()}", "Arn"]}} for k in DATASETS],
            "CustomInstructions": {"CustomInstructionsString": TOPIC_INSTRUCTIONS}}}
    res["Space"] = {
        "Type": "AWS::QuickSight::Space", "Condition": "AiTier",
        "Metadata": {"com.aws.cloudformation.Context": {
            "why": "knowledge for the chat agent: dashboard + topic (the runbook is in the agent instructions)"}},
        "Properties": {
            "AwsAccountId": ref("AWS::AccountId"), "SpaceId": sub("${ResourcePrefix}-space"),
            "Name": sub("${ResourcePrefix} SES deliverability"),
            "Description": "ses-monitor dashboard and topic for the SES deliverability chat agent.",
            "Resources": [{"ResourceType": "TOPIC", "ResourceArn": {"Fn::GetAtt": ["Topic", "Arn"]}},
                          {"ResourceType": "DASHBOARD", "ResourceArn": {"Fn::GetAtt": ["Dashboard", "Arn"]}}],
            "Permissions": perms(SPACE_OWNER, SPACE_VIEWER)}}
    res["Agent"] = {
        "Type": "AWS::QuickSight::Agent", "Condition": "AiTier",
        "Metadata": {"com.aws.cloudformation.Context": {
            "must": ["the deploying principal owns the agent (no Permissions property); share it with "
                     "UpdateAgentPermissions (docs/deploy-guide.md)", "at most 3 starter prompts"]}},
        "Properties": {
            "AwsAccountId": ref("AWS::AccountId"), "AgentId": sub("${ResourcePrefix}-agent"),
            "Name": "SES deliverability assistant",
            "Description": "Answers SES deliverability questions from the ses-monitor topic and gives causes and fixes from the runbook.",
            "AgentLifecycle": "PUBLISHED", "Spaces": [{"Fn::GetAtt": ["Space", "Arn"]}],
            "StarterPrompts": AGENT_STARTERS, "WelcomeMessage": AGENT_WELCOME,
            "CustomPromptInput": {"NewPrompt": {
                **{k: v for k, v in AGENT_PROMPT.items() if k != "CustomInstructions"},
                "CustomInstructions": {"Fn::If": ["RunbookZh", agent_instructions("zh"), agent_instructions("en")]}}}}}
    params = {
        "DataAccountId": {"Type": "String", "Default": "", "AllowedPattern": "^$|^[0-9]{12}$",
                          "Description": "Account that holds the base stack. Empty means this account."},
        "DataAccessRoleArn": {"Type": "String", "Description": "Base stack output QuickDataAccessRoleArn."},
        "AthenaWorkGroup": {"Type": "String", "Default": "ses-monitor-quick", "Description": "Base stack output QuickWorkGroupName."},
        "GlueDatabaseName": {"Type": "String", "Default": "ses_monitor", "AllowedPattern": "^[a-z][a-z0-9_]{0,63}$"},
        "Tier": {"Type": "String", "Default": "BI", "AllowedValues": ["BI", "AI"],
                 "Description": "BI - dashboard only, Q&A off (no 250 USD account fee). AI - also a topic, a space (dashboard + topic) and a published chat agent, and dashboard Q&A on (250 USD account fee applies)."},
        "ImportMode": {"Type": "String", "Default": "SPICE", "AllowedValues": ["SPICE", "DIRECT_QUERY"],
                       "Description": "SPICE refreshes daily. If this Region is not your Quick home Region, buy SPICE capacity here first or use DIRECT_QUERY."},
        "RefreshTimeUtc": {"Type": "String", "Default": "01:30", "AllowedPattern": "^([01][0-9]|2[0-3]):[0-5][0-9]$",
                           "Description": "Daily SPICE refresh time (UTC), after the VDM export at 00:20."},
        "OwnerPrincipalArn": {"Type": "String", "Description": "Quick user or group ARN that owns (can edit) everything."},
        "ViewerGroupArn": {"Type": "String", "Default": "", "Description": "Optional Quick group ARN with read-only access."},
        "ResourcePrefix": {"Type": "String", "Default": "ses-monitor", "AllowedPattern": "^[a-z][a-z0-9-]{0,40}$"},
        "RunbookLanguage": {"Type": "String", "Default": "zh", "AllowedValues": ["zh", "en"],
                            "Description": "Tier AI only. Language of the runbook built into the chat agent instructions."},
        "QuickDataSourceRoleName": {"Type": "String", "Default": "ses-monitor-quick-datasource",
                                    "AllowedPattern": "^[A-Za-z0-9+=,.@_-]{1,48}$",
                                    "Description": "Cross-account only. Role name prefix; the role is <prefix>-<Region>. "
                                                   "Must match the base stack parameter."},
        "EventsLookbackDays": {"Type": "String", "Default": "90",
                               "AllowedPattern": "^([1-9]|[1-9][0-9]|[1-3][0-9][0-9]|400)$",
                               "Description": "Days of SES events the engagement and events datasets show (1-400): "
                                              "the last N whole UTC days by event time plus today so far (one more "
                                              "partition is scanned for events that arrived after midnight); the "
                                              "bounces and complaints dataset shows at most 90 of them. Keep it at most "
                                              "the base stack's RetentionDays - 2, older events are being deleted. "
                                              "Every refresh or direct query scans these days; keep it short at high volume."},
    }
    conds = {
        "CrossAccount": {"Fn::And": [{"Fn::Not": [{"Fn::Equals": [ref("DataAccountId"), ""]}]},
                                     {"Fn::Not": [{"Fn::Equals": [ref("DataAccountId"), ref("AWS::AccountId")]}]}]},
        "Spice": {"Fn::Equals": [ref("ImportMode"), "SPICE"]},
        "SpiceAi": {"Fn::And": [{"Condition": "Spice"}, {"Condition": "AiTier"}]},
        "AiTier": {"Fn::Equals": [ref("Tier"), "AI"]},
        "RunbookZh": {"Fn::Equals": [ref("RunbookLanguage"), "zh"]},
        "HasViewers": {"Fn::Not": [{"Fn::Equals": [ref("ViewerGroupArn"), ""]}]},
    }
    outputs = {
        "DashboardUrl": {"Description": "Open the dashboard (use as DashboardUrl in the base stack)",
                         "Value": sub("https://${AWS::Region}.quicksight.aws.amazon.com/sn/dashboards/${ResourcePrefix}-dashboard")},
        "DataSourceArn": {"Value": {"Fn::GetAtt": ["DataSource", "Arn"]}},
        "TopicArn": {"Condition": "AiTier", "Value": {"Fn::GetAtt": ["Topic", "Arn"]}},
        "SpaceArn": {"Condition": "AiTier", "Value": {"Fn::GetAtt": ["Space", "Arn"]}},
        "AgentArn": {"Condition": "AiTier", "Value": {"Fn::GetAtt": ["Agent", "Arn"]}},
    }
    return {
        "AWSTemplateFormatVersion": "2010-09-09",
        "Description": ("ses-monitor Amazon Quick stack (deploy in the Quick account, in the same Region as the "
                        "base stack). Athena data source, SPICE datasets and a five-tab deliverability dashboard with a dark theme. "
                        "Tier AI adds a topic, a space and a chat agent. Generated by scripts/gen_quick.py."),
        "Metadata": {"AWSToolsMetrics": {"AWSAgentToolkit": "aws-cloudformation@3"},
                     "com.aws.cloudformation.Context": {"ref": "docs/design.md", "must": [
                         "Quick subscription, users and groups must exist; this stack never creates them",
                         "data source Region == base stack Region"]}},
        "Parameters": params, "Conditions": conds, "Resources": res, "Outputs": outputs,
    }


def definition():
    return quick_dashboard.definition(lambda k: {"Fn::GetAtt": [f"DataSet{k.capitalize()}", "Arn"]})


def resolved_definition(account, region, prefix="ses-monitor"):
    """Definition with dataset ARNs filled in, for validating via the QuickSight API."""
    return quick_dashboard.definition(lambda k: f"arn:aws:quicksight:{region}:{account}:dataset/{prefix}-{k}")


def dump_yaml(doc):
    import yaml

    class _Dumper(yaml.SafeDumper):
        def ignore_aliases(self, data):
            return True

    def _str(dumper, data):
        style = "|" if "\n" in data else None
        return dumper.represent_scalar("tag:yaml.org,2002:str", data, style=style)

    _Dumper.add_representer(str, _str)
    return yaml.dump(doc, Dumper=_Dumper, sort_keys=False, allow_unicode=True, width=120)


def render():
    """The exact text of templates/ses-monitor-quick.yaml (tests/test_generated_files.py compares the two)."""
    return "# GENERATED by scripts/gen_quick.py - edit the script, not this file.\n" + dump_yaml(template())


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--definition":
        import json
        print(json.dumps(resolved_definition(sys.argv[2], sys.argv[3]), ensure_ascii=False, separators=(",", ":")))
        raise SystemExit
    out = ROOT / "templates" / "ses-monitor-quick.yaml"
    out.write_text(render(), encoding="utf-8")
    print(out.relative_to(ROOT), out.stat().st_size, "bytes")
