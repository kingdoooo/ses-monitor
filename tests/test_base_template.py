"""Static checks of templates/ses-monitor-base.yaml (review round 1: R1-01, R1-04, R1-08, R1-10, R1-14, R1-28,
R1-30, R1-31). The template uses short-form intrinsics, so these tests read it as text."""
import pathlib
import re

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent
BASE = (ROOT / "templates" / "ses-monitor-base.yaml").read_text(encoding="utf-8")


def _block(name):
    """Text of one top-level parameter or resource (two-space indented key) up to the next one."""
    m = re.search(rf"\n  {name}:\n(.*?)(?=\n  [A-Za-z][A-Za-z0-9]*:\n|\n[A-Z][A-Za-z]*:\n|\Z)", BASE, re.S)
    assert m, name
    return m.group(1)


def _pattern(param):
    raw = re.search(r"AllowedPattern: '([^']*)'", _block(param)).group(1)
    return re.compile(raw)


@pytest.mark.parametrize("value", ["", "arn:aws:iam::123456789012:role/grafana",
                                   "arn:aws:iam::123456789012:role/service-role/grafana-workspace",
                                   "arn:aws-cn:iam::123456789012:role/x_y.z@w+=,",
                                   "arn:aws:iam::123456789012:role/team!mail/a/grafana"])
def test_grafana_trusted_role_accepts_role_arns(value):
    assert _pattern("GrafanaTrustedRoleArn").fullmatch(value)


@pytest.mark.parametrize("value", ["arn:aws:iam::123456789012:root", "*", "123456789012",
                                   "arn:aws:iam::123456789012:user/alice", "arn:aws:sts::123456789012:assumed-role/a/b",
                                   "arn:aws:iam::123456789012:role/*", "arn:aws:iam::123456789012:role/ses-*",
                                   "arn:aws:iam::123456789012:role/a?b", "arn:aws:iam::123456789012:role/p*/x"])
def test_grafana_trusted_role_rejects_account_and_wildcard_principals(value):
    assert not _pattern("GrafanaTrustedRoleArn").fullmatch(value)


def test_enabling_grafana_without_a_role_fails_validation():
    rules = BASE.split("\nRules:\n", 1)[1].split("\nConditions:\n", 1)[0]
    assert re.search(r"RuleCondition: !Equals \[!Ref EnableGrafana, \"true\"\]", rules)
    assert re.search(r"Assert: !Not \[!Equals \[!Ref GrafanaTrustedRoleArn, \"\"\]\]", rules)


def test_bucket_policy_is_kept_whenever_the_bucket_is_kept():
    # Otherwise a retained bucket loses its DenyInsecureTransport statement when the stack is deleted.
    bucket, policy = _block("DataBucket"), _block("DataBucketPolicy")
    assert "DeletionPolicy: !Ref BucketDeletionPolicy" in bucket
    assert "DeletionPolicy: !Ref BucketDeletionPolicy" in policy
    assert "UpdateReplacePolicy: Retain" in policy


@pytest.mark.parametrize("param,good,bad", [
    ("BackfillDays", ["1", "28", "60"], ["0", "61", "1.5", "-1", "", "028x"]),
    ("MinVolume", ["0", "100", "250000"], ["100.5", "-1", "", "1e3"]),
])
def test_integer_parameters_reject_fractions(param, good, bad):
    block = _block(param)
    assert "Type: String" in block  # Number would accept 1.5 and the Lambda's int() would fail at import
    rx = _pattern(param)
    assert all(rx.fullmatch(v) for v in good) and not any(rx.fullmatch(v) for v in bad)


def test_lambdas_get_retention_and_open_click_settings():
    assert "RETENTION_DAYS: !Ref RetentionDays" in _block("ExportFunction")
    assert "COLLECT_OPEN_CLICK: !Ref CollectOpenClickEvents" in _block("ReportFunction")


def test_quick_datasource_role_name_is_unique_per_region():
    # One Quick account serving SES Regions A and B gets two quick stacks: IAM role names are account-global.
    trust = _block("QuickDataAccessRole")
    assert ":role/${QuickDataSourceRoleName}-${AWS::Region}" in trust


def test_message_timeline_has_every_event_time_and_the_retry_deadline():
    q = _block("QueryMessageEvents")
    times = re.search(r"coalesce\((.*?)\) AS event_at", q, re.S).group(1)
    assert 'subscription."timestamp"' in times and times.strip().endswith('mail."timestamp"')
    assert "deliverydelay.delaytype" in q and "deliverydelay.expirationtime" in q


def test_engagement_query_counts_only_mail_sent_in_the_window():
    q = _block("QueryEngagement")
    assert re.search(r"substr\(mail\.\"timestamp\", 1, 10\) BETWEEN \? AND \?", q)


# ---------- review round 2 (R2-03, R2-19, R2-22) ----------
def test_report_lambda_can_list_the_vdm_files():
    assert "BUCKET: !Ref DataBucket" in _block("ReportFunction")
    assert "RETENTION_DAYS: !Ref RetentionDays" in _block("ReportFunction")  # the retention margin (R11)


@pytest.mark.parametrize("value,ok", [
    ("arn:aws:iam::123456789012:role/ses-monitor-GrafanaReadRole-ABC", True),
    ("arn:aws:iam::123456789012:role/team!mail/grafana", True),
    ("arn:aws:iam::123456789012:role/*", False), ("arn:aws:iam::123456789012:role/ses-*", False),
    ("arn:aws:iam::123456789012:root", False), ("arn:aws:iam::123456789012:user/u", False),
])
def test_roles_anywhere_template_only_accepts_one_concrete_role(value, ok):
    # its role may assume exactly this ARN: a wildcard would let it assume any matching role
    ra = (ROOT / "grafana" / "rolesanywhere.yaml").read_text(encoding="utf-8")
    raw = re.search(r"GrafanaReadRoleArn:.*?AllowedPattern: '([^']*)'", ra, re.S).group(1)
    assert bool(re.fullmatch(raw, value)) is ok


def test_report_failure_note_does_not_promise_a_catch_up():
    reason = re.search(r"LAMBDA_DLQ_CHECK  # (.*)", _block("ReportFunction")).group(1)
    assert "next run" not in reason and "resend" in reason
