"""Quick template datasets, actions and roles (review round 1: R1-07, R1-09, R1-11, R1-12, R1-22, R1-23, R1-28, R1-32)."""
import json
import pathlib
import re
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import gen_quick  # noqa: E402
import quick_dashboard  # noqa: E402

T = gen_quick.template()
RES, PARAMS = T["Resources"], T["Parameters"]


def _sql(key):
    return gen_quick.DATASETS[key]["sql"]


def test_raw_event_datasets_have_a_bounded_lookback():
    # 400 days of raw GZIP JSON at 50k mails/day is ~13 GB: over the workgroup's 10 GB per-query cutoff.
    p = PARAMS["EventsLookbackDays"]
    assert int(p["Default"]) <= 90
    rx = re.compile(p["AllowedPattern"])
    assert rx.fullmatch("1") and rx.fullmatch("90") and rx.fullmatch("400")
    assert not rx.fullmatch("0") and not rx.fullmatch("401") and not rx.fullmatch("1.5")
    for key in ("events", "engagement"):
        assert "days=400" not in _sql(key) and "-${EventsLookbackDays}" in _sql(key), key


def test_topic_only_events_dataset_is_not_built_in_bi_tier():
    assert "events" not in quick_dashboard.DATASET_KEYS
    assert RES["DataSetEvents"]["Condition"] == "AiTier"
    assert T["Conditions"][RES["RefreshEvents"]["Condition"]] == {"Fn::And": [{"Condition": "Spice"},
                                                                             {"Condition": "AiTier"}]}


def test_recipient_domain_comes_from_the_recipient_of_the_event():
    eng = _sql("engagement")
    assert "element_at(delivery.recipients, 1)" in eng and "element_at(mail.destination, 1)" not in eng
    ev = _sql("events")
    dom = gen_quick.EVENT_RECIPIENT  # now wrapped in domain_of() (R3-10)
    assert gen_quick.domain_of(dom) in ev
    assert dom.index("bounce.bouncedrecipients") < dom.index("delivery.recipients") < dom.index("mail.destination")


def test_bounce_and_complaint_rows_are_deduplicated():
    # Firehose delivers at least once: the same feedback for the same recipient can arrive twice.
    parts = _sql("issues").split("UNION ALL")
    assert len(parts) == 2 and all(p.strip().startswith("SELECT DISTINCT") for p in parts)


def test_events_day_uses_the_event_time_and_the_topic_says_so():
    day = re.search(r"coalesce\((.*?)\), 1, 10\)", _sql("events"), re.S).group(1)
    assert 'subscription."timestamp"' in day and day.strip().endswith('mail."timestamp"')
    events_line = [l for l in gen_quick.TOPIC_INSTRUCTIONS.splitlines() if "(events)" in l][0]
    assert "arrival" not in events_line and "event time" in events_line


def test_clicking_a_diagnostic_row_filters_by_pattern_and_subtype():
    d = json.dumps(gen_quick.definition(), ensure_ascii=False)
    m = re.search(r'"CustomActionId": "a-code".*?"SelectedFields": (\[[^\]]*\])', d)
    assert json.loads(m.group(1)) == ["t-code-g", "t-code-s"]


def test_cross_account_role_name_is_unique_per_region():
    name = RES["CrossAccountRole"]["Properties"]["RoleName"]
    assert name == {"Fn::Sub": "${QuickDataSourceRoleName}-${AWS::Region}"}
    assert re.compile(PARAMS["QuickDataSourceRoleName"]["AllowedPattern"]).fullmatch("ses-monitor-quick-datasource")


def test_bot_share_label_says_what_it_measures():
    # R2-18: opens without a bot classification are counted too, so "machine only" overstated it
    assert quick_dashboard.BOT_SHARE == "未检测到真人打开的邮件占比"
    d = json.dumps(gen_quick.definition(), ensure_ascii=False)
    assert "疑似机器打开占比" not in d and "只有机器打开" not in d


def test_mover_tables_say_they_need_the_last_two_days_in_range():
    d = json.dumps(gen_quick.definition(), ensure_ascii=False)
    titles = re.findall(r"退信率上升最多（[^）\"]*）", d)
    assert titles and all("日期范围要包含" in t for t in titles), titles


# ---------- review round 2 (R2-05, R2-12, R2-13, R2-16, R2-17, R2-21) ----------
def test_engagement_has_one_row_per_message():
    # A message can have several Delivery events (one per recipient batch): keep one row, else it is weighted twice.
    d = _sql("engagement").split("ev AS", 1)[0]
    assert "GROUP BY mail.messageid" in d and "min_by(" in d and "SELECT DISTINCT" not in d


def test_issue_rows_are_deduplicated_by_feedback_and_recipient():
    sql = _sql("issues")
    assert "bounce.feedbackid AS feedback_id" in sql and "complaint.feedbackid" in sql
    assert ("feedback_id", "STRING") in gen_quick.DATASETS["issues"]["columns"]
    # the day is truncated, so without the feedback id two real complaints on one day would merge
    assert sql.count("SELECT DISTINCT") == 2


def test_issues_lookback_follows_the_parameter_up_to_90_days():
    sql = _sql("issues")
    # bounces and complaints each: the scanned partitions and the kept event days (R13-03)
    assert "days=90" not in sql and sql.count("least(${EventsLookbackDays}, 90)") == 4


def test_topic_sends_recipient_domain_questions_about_issues_to_the_issues_dataset():
    text = gen_quick.TOPIC_INSTRUCTIONS
    assert "first recipient" in text and "use the issues dataset" in text


def test_engagement_is_labelled_by_send_day():
    d = json.dumps(gen_quick.definition(), ensure_ascii=False)
    assert "按送达日期" not in d and "按发送日期" in d


@pytest.mark.parametrize("value,ok", [("00:00", True), ("23:59", True), ("01:30", True),
                                      ("24:00", False), ("29:30", False), ("12:60", False), ("7:30", False)])
def test_refresh_time_is_a_real_time_of_day(value, ok):
    assert bool(re.fullmatch(PARAMS["RefreshTimeUtc"]["AllowedPattern"], value)) is ok


# ---------- review round 3 (R3-10, R3-12) ----------
def test_recipient_domains_are_taken_after_the_last_at_sign():
    # "case@green"@example.invalid: split_part(..., '@', 2) would give 'green"'
    for key in ("events", "issues", "engagement"):
        assert "split_part(" not in _sql(key), key
        assert "regexp_extract(" in _sql(key) and "'@([^@]+)$'" in _sql(key), key
    assert re.search("@([^@]+)$", '"case@green"@example.invalid').group(1) == "example.invalid"


def test_quick_about_page_states_its_own_detail_limit():
    text = json.dumps(gen_quick.definition(), ensure_ascii=False)
    assert "EventsLookbackDays" in text and "最近 500 条" not in text


# ---------- review round 4 (R4-08) ----------
def test_dashboard_does_not_promise_complete_data_after_the_spice_refresh():
    # the 06:20 catch-up export lands after the 01:30 SPICE refresh, which does not run again that day
    d = json.dumps(gen_quick.definition(), ensure_ascii=False)
    assert "01:30 后完整" not in d and "06:20" in d and "手动刷新" in d


# ---------- review round 5 (R5-07) ----------
def test_refresh_note_follows_the_refresh_parameter_and_import_mode():
    d = json.dumps(gen_quick.definition(), ensure_ascii=False)
    assert "RefreshTimeUtc" in d and "每天 UTC 01:30 刷新一次" not in d and "直连" in d


# ---------- review round 6 (R6-03) ----------
def test_manual_refresh_is_tied_to_when_the_catch_up_finished():
    d = json.dumps(gen_quick.definition(), ensure_ascii=False)
    assert "补导成功的时间晚于最近一次刷新" in d and "早于 06:20 补导" not in d
    guide = (pathlib.Path(__file__).resolve().parent.parent / "docs" / "deploy-guide.md").read_text(encoding="utf-8")
    assert "设在 06:20 之后可以避免" not in guide and "补导完成之后" in guide


def test_event_datasets_read_the_partition_before_the_window_and_keep_the_window():
    # Firehose names an object by its earliest record, so an event of the window's first day can sit in the
    # partition before it (R12-01, R13-03): every event dataset scans one partition more and keeps only the
    # event days of the window, so the first day is complete and EventsLookbackDays = 1 still shows yesterday
    # (R13-04).
    scan, since = gen_quick.EVENTS_SCAN, gen_quick.EVENTS_SINCE
    iscan, isince = gen_quick.ISSUES_SCAN, gen_quick.ISSUES_SINCE
    assert "-(${EventsLookbackDays}) - 1" in scan and "-${EventsLookbackDays}," in since
    d, ev = _sql("engagement").split("ev AS", 1)
    assert f"dt >= {scan}" in d and f"dt >= {scan}" in ev and f"dt >= {since}" not in _sql("engagement")
    assert f'HAVING min(substr(mail."timestamp", 1, 10)) >= {since}' in d
    events = _sql("events")
    assert f"dt >= {scan}" in events and f"{gen_quick.EVENT_DAY} >= {since}" in events
    bounces, complaints = _sql("issues").split("UNION ALL", 1)
    assert f"dt >= {iscan}" in bounces and f'substr(bounce."timestamp", 1, 10) >= {isince}' in bounces
    assert f"dt >= {iscan}" in complaints and f'substr(complaint."timestamp", 1, 10) >= {isince}' in complaints


def test_lookback_must_not_exceed_the_raw_event_retention():
    # The Quick stack cannot read the base stack's RetentionDays (it may be another account): say so (R13-02).
    desc = gen_quick.template()["Parameters"]["EventsLookbackDays"]["Description"]
    assert "RetentionDays - 2" in desc


def _bounds(sql, column, n):
    """The day each `column >= date_format(date_add('day', X, current_date), ...)` bound gives, with
    EventsLookbackDays = n and today = 2026-12-11, worked out by DuckDB (not taken from the generator)."""
    import duckdb
    import re
    sql = sql.replace("${EventsLookbackDays}", str(n))
    pattern = re.escape(column) + r" >= date_format\(date_add\('day', (.+?), current_date\), '%Y-%m-%d'\)"
    exprs = re.findall(pattern, sql)
    assert exprs, column
    db = duckdb.connect()
    return [db.execute(f"SELECT strftime(DATE '2026-12-11' + CAST(({e}) AS INTEGER), '%Y-%m-%d')").fetchone()[0]
            for e in exprs]


@pytest.mark.parametrize("n,since,issues_since", [(1, "2026-12-10", "2026-12-10"), (91, "2026-09-11", "2026-09-12")])
def test_every_event_dataset_scans_the_day_before_the_days_it_keeps(n, since, issues_since):
    # Worked out from the generated SQL: catches one dataset losing the extra partition on its own (R14-02).
    def before(day):
        import datetime as _d
        return (_d.date.fromisoformat(day) - _d.timedelta(days=1)).isoformat()
    events, engagement = _sql("events"), _sql("engagement")
    bounces, complaints = _sql("issues").split("UNION ALL", 1)
    assert _bounds(events, "dt", n) == [before(since)] and _bounds(engagement, "dt", n) == [before(since)] * 2
    assert _bounds(events, gen_quick.EVENT_DAY, n) == [since]
    assert _bounds(engagement, 'HAVING min(substr(mail."timestamp", 1, 10))', n) == [since]
    for part, ts in ((bounces, 'bounce."timestamp"'), (complaints, 'complaint."timestamp"')):
        assert _bounds(part, "dt", n) == [before(issues_since)], ts
        assert _bounds(part, f"substr({ts}, 1, 10)", n) == [issues_since], ts


def _run_event_sql(key, n, rows):
    """Run a generated event dataset's SQL in DuckDB over `rows` (dicts of ses_events columns), with
    EventsLookbackDays = n and today = 2026-12-11. Trino functions DuckDB lacks are small macros."""
    import duckdb
    db = duckdb.connect()
    for macro in ("element_at(v, idx) AS v[idx]", "date_parse(v, f) AS strptime(v, f)",
                  "from_iso8601_timestamp(v) AS CAST(v AS TIMESTAMP)",
                  "date_add(unit, n, d) AS (d + CAST(n AS INTEGER) * INTERVAL 1 DAY)",
                  "date_format(d, fmt) AS strftime(d, fmt)"):
        db.execute(f"CREATE MACRO {macro}")
    cols = {"dt": "VARCHAR", "eventtype": "VARCHAR",
            "mail": 'STRUCT(messageid VARCHAR, "timestamp" VARCHAR, tags MAP(VARCHAR, VARCHAR[]), '
                    "destination VARCHAR[], commonheaders STRUCT(subject VARCHAR))",
            "delivery": 'STRUCT("timestamp" VARCHAR, recipients VARCHAR[])',
            "open": 'STRUCT("timestamp" VARCHAR, isbotevent VARCHAR)',
            "click": 'STRUCT("timestamp" VARCHAR, isbotevent VARCHAR)',
            "bounce": 'STRUCT("timestamp" VARCHAR, bouncetype VARCHAR, bouncesubtype VARCHAR, feedbackid VARCHAR, '
                      "bouncedrecipients STRUCT(emailaddress VARCHAR, diagnosticcode VARCHAR)[])",
            "complaint": 'STRUCT("timestamp" VARCHAR, complaintfeedbacktype VARCHAR, feedbackid VARCHAR, '
                         "complainedrecipients STRUCT(emailaddress VARCHAR)[])",
            "deliverydelay": 'STRUCT("timestamp" VARCHAR)', "subscription": 'STRUCT("timestamp" VARCHAR)'}
    db.execute("CREATE TABLE ses_events (" + ", ".join(f'"{c}" {t}' for c, t in cols.items()) + ")")
    for r in rows:
        db.execute(f"INSERT INTO ses_events VALUES ({', '.join(['?'] * len(cols))})", [r.get(c) for c in cols])
    sql = (gen_quick.DATASETS[key]["sql"].replace(f'"{gen_quick.DB}".', "")
           .replace("${EventsLookbackDays}", str(n)).replace("current_date", "DATE '2026-12-11'"))
    cur = db.execute(sql)
    names = [c[0] for c in cur.description]
    return [dict(zip(names, r)) for r in cur.fetchall()]


def _late_feedback():
    """Mail sent just before midnight on 2026-12-09; the feedback came at 00:01 on 2026-12-10 and Firehose put it
    in the partition of 2026-12-09 (its object started before midnight)."""
    def mail(i):
        return {"messageid": f"m{i}", "timestamp": "2026-12-09T23:59:00Z", "tags": {"ses:configuration-set": ["main"]},
                "destination": [f"r{i}@example.test"], "commonheaders": {"subject": "s"}}
    return [
        {"dt": "2026-12-09", "eventtype": "Bounce", "mail": mail(1),
         "bounce": {"timestamp": "2026-12-10T00:01:00Z", "bouncetype": "Permanent", "bouncesubtype": "General",
                    "feedbackid": "f1", "bouncedrecipients": [{"emailaddress": "r1@example.test",
                                                               "diagnosticcode": "550 unknown"}]}},
        {"dt": "2026-12-09", "eventtype": "Complaint", "mail": mail(2),
         "complaint": {"timestamp": "2026-12-10T00:01:00Z", "complaintfeedbacktype": "abuse", "feedbackid": "f2",
                       "complainedrecipients": [{"emailaddress": "r2@example.test"}]}},
    ]


@pytest.mark.parametrize("n", [1, 2])
def test_feedback_counts_on_the_day_it_happened_not_the_send_day(n):
    # Both datasets put the late bounce and complaint on 2026-12-10, the day of the feedback, whether that day
    # is the window's first (n = 1) or not (n = 2); never on the send day (R15-01).
    events = _run_event_sql("events", n, _late_feedback())
    assert sorted((str(r["day"].date()), r["event_type"], r["events"]) for r in events) == \
        [("2026-12-10", "Bounce", 1), ("2026-12-10", "Complaint", 1)]
    issues = _run_event_sql("issues", n, _late_feedback())
    assert sorted((str(r["day"].date()), r["kind"]) for r in issues) == [("2026-12-10", "Bounce"), ("2026-12-10", "Complaint")]
