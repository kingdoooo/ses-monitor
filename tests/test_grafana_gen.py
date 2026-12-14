"""Grafana dashboard generator (review round 1: R1-08, R1-09, R1-11, R1-12, R1-27)."""
import json
import pathlib
import sys

import pytest

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import gen_grafana  # noqa: E402

SEND_DAY = "substr(mail.\"timestamp\", 1, 10) BETWEEN $__rawTimeFrom('yyyy-MM-dd') AND $__rawTimeTo('yyyy-MM-dd')"


def test_engagement_cohort_is_the_mail_sent_in_the_range():
    d = gen_grafana.ENGAGE_BASE.split("ev AS", 1)[0]
    assert SEND_DAY in d
    # deliveries of that mail may arrive after the range ends: the partition filter reaches past it
    assert "date_add('day', 2, date($__rawTimeTo('yyyy-MM-dd')))" in d


def test_engagement_domain_is_the_delivered_recipient():
    d = gen_grafana.ENGAGE_BASE.split("ev AS", 1)[0]
    assert "element_at(delivery.recipients, 1)" in d and "mail.destination" not in d


def test_bounce_and_complaint_counts_ignore_duplicate_deliveries():
    for q in (gen_grafana.BOUNCE_SUBTYPES, gen_grafana.BOUNCE_DOMAINS):
        assert "count(DISTINCT concat(coalesce(bounce.feedbackid, mail.messageid), '|', r.emailaddress))" in q
    assert "count(DISTINCT coalesce(complaint.feedbackid, mail.messageid)) AS complaints" in gen_grafana.COMPLAINTS
    assert "SELECT DISTINCT bounce.feedbackid" in gen_grafana.BOUNCE_DETAIL  # de-duplicated in a subquery (R2-12)


def test_bot_share_panel_says_what_it_measures():
    text = json.dumps(gen_grafana.build_all(), ensure_ascii=False)
    assert "疑似机器打开占比" not in text and "只有机器打开" not in text and "未检测到真人打开的邮件占比" in text
    assert "没有分类的打开也算在内" in text  # R2-18: the panel itself says unknowns count


def test_regenerating_keeps_files_it_does_not_own(tmp_path, monkeypatch):
    # R2-09: a user's copy may keep the ses-monitor-tab tag to join the navigation bar; only retired official
    # file names are ever removed.
    (tmp_path / "team-owned.json").write_text('{"title": "ours"}', encoding="utf-8")
    (tmp_path / "team-oncall.json").write_text(json.dumps({"uid": "x", "tags": ["ses-monitor-tab"]}), encoding="utf-8")
    (tmp_path / "00-old-official.json").write_text(json.dumps({"tags": ["ses-monitor-tab"]}), encoding="utf-8")
    monkeypatch.setattr(gen_grafana, "RETIRED", ("00-old-official.json",))
    gen_grafana.write_dashboards(tmp_path)
    names = sorted(p.name for p in tmp_path.glob("*.json"))
    assert "team-owned.json" in names and "team-oncall.json" in names and "00-old-official.json" not in names
    assert len(names) == 2 + len(gen_grafana.TABS)


def test_a_failed_build_leaves_the_directory_untouched(tmp_path, monkeypatch):
    gen_grafana.write_dashboards(tmp_path)
    before = {p.name: p.read_bytes() for p in tmp_path.glob("*.json")}
    monkeypatch.setattr(gen_grafana, "build_all", lambda: (_ for _ in ()).throw(RuntimeError("boom")))
    with pytest.raises(RuntimeError):
        gen_grafana.write_dashboards(tmp_path)
    assert {p.name: p.read_bytes() for p in tmp_path.glob("*.json")} == before


# ---------- review round 2 (R2-05, R2-12, R2-17) ----------
def test_engagement_has_one_row_per_message():
    d = gen_grafana.ENGAGE_BASE.split("ev AS", 1)[0]
    assert "GROUP BY mail.messageid" in d and "min_by(" in d and "SELECT DISTINCT" not in d


def test_bounce_detail_keeps_distinct_feedback_for_the_same_recipient():
    q = gen_grafana.BOUNCE_DETAIL
    inner = q.split("FROM (", 1)[1]
    assert inner.lstrip().startswith("SELECT DISTINCT") and "bounce.feedbackid" in inner


def test_engagement_is_labelled_by_send_day():
    text = json.dumps(gen_grafana.build_all(), ensure_ascii=False)
    assert "按送达日期" not in text and "按发送日期" in text


# ---------- review round 3 (R3-10, R3-12) ----------
def test_recipient_domains_are_taken_after_the_last_at_sign():
    for q in (gen_grafana.BOUNCE_DOMAINS, gen_grafana.COMPLAINTS, gen_grafana.ENGAGE_BASE):
        assert "split_part(" not in q and "regexp_extract(" in q and "'@([^@]+)$'" in q


def test_grafana_about_page_describes_grafanas_limits_not_quicks():
    about = json.dumps(gen_grafana.build_all()["05-about"], ensure_ascii=False)
    assert "EventsLookbackDays" not in about and "最近 500 条" in about


def test_grafana_about_page_has_no_spice_refresh_steps():
    about = json.dumps(gen_grafana.build_all()["05-about"], ensure_ascii=False)
    assert "SPICE" not in about and "手动刷新" not in about and "06:20" in about


def test_engagement_reads_the_partition_before_the_range():
    # Firehose names an object by its earliest record: a 00:01 event can sit in the previous day's partition.
    prev = "date_format(date_add('day', -1, date($__rawTimeFrom('yyyy-MM-dd'))), '%Y-%m-%d')"
    d, ev = gen_grafana.ENGAGE_BASE.split("ev AS", 1)
    assert f"dt BETWEEN {prev}" in d and f"dt >= {prev}" in ev
