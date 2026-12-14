import importlib
import pathlib
import os
import re
import sys
import datetime as dt

import pytest


@pytest.fixture(autouse=True)
def _no_s3_listing(monkeypatch):
    # Unit tests have no bucket: None means "listing unavailable", so readiness falls back to the ISP trend rows.
    monkeypatch.setattr(daily_report, "_exported_days", lambda start, end: None)

sys.path.insert(0, os.path.join(os.path.dirname(__file__), "..", "src"))
os.environ.update(DATABASE="db", WORKGROUP="wg", REPORT_FROM="r@example.com",
                  REPORT_TO="a@example.com,b@example.com", REPORT_CONFIG_SET="cs",
                  AWS_DEFAULT_REGION="us-west-2")
daily_report = importlib.import_module("daily_report")
REAL_EXPORTED_DAYS = daily_report._exported_days  # the autouse fixture below replaces it

NOW = dt.datetime(2026, 12, 11, 2, 0, tzinfo=dt.timezone.utc)
EVIL = '<script>alert("x")</script>'


def _trend_row(day, s=1000, d=990, pb=5, c=0, dco=900):
    return {"dt": day, "s": str(s), "d": str(d), "pb": str(pb), "tb": "1", "c": str(c), "o": "300",
            "k": "20", "dop": str(d), "dcl": str(d), "dco": str(dco)}


def _combined(results):
    """The fixtures describe the VDM numbers as three tables; the report gets them as rows of the one "vdm" query:
    trend rows are the ISP (dim, dt) grouping, "rows" the other dimensions' (dim, dt), "dims" the (dim, dim_value)."""
    if "vdm" in results:
        return results
    r = {k: v for k, v in results.items() if k not in ("trend", "dims", "rows")}
    r["vdm"] = ([{"by_day": "1", "dim": "isp", "dim_value": None, **t} for t in results["trend"]] +
                [{"by_day": "1", "dim": x["dim"], "dim_value": None, "dt": x["dt"], **{k: "0" for k in daily_report.SUMS}}
                 for x in results.get("rows") or [] if x["dim"] != "isp"] +
                [{"by_day": "0", "dt": None, **x} for x in results["dims"]])
    return r


def _fake(results):
    def run(queries, deadline=None):
        assert set(queries) == {"vdm", "bounces", "engagement"}
        return _combined(results)
    return run


def _base_results(**over):
    days = [(dt.date(2026, 12, 10) - dt.timedelta(days=i)).isoformat() for i in range(28)]
    r = {
        "trend": [_trend_row(d_) for d_ in days],
        "dims": [{"dim": "isp", "dim_value": EVIL, "s1": "500", "d1": "450", "pb1": "40", "c1": "0", "dco1": "400",
                  "s0": "3500", "d0": "3450", "pb0": "35", "c0": "0", "dco0": "3000"}],
        "bounces": [{"bt": "Permanent", "bst": "General", "code": f"smtp; 550 {EVIL}", "n": "3", "samples": EVIL}],
        "engagement": [{"w": "cur", "delivered": "100", "opened_all": "60", "opened_h": "20", "clicked_h": "3"}],
        "rows": [],
    }
    r.update(over)
    return r


def test_untrusted_strings_are_escaped(monkeypatch):
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results()))
    _, body, _, _ = daily_report.build_report(now=NOW)
    assert "<script>" not in body
    assert "&lt;script&gt;" in body


def test_dimension_bounce_spike_is_flagged(monkeypatch):
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results()))
    subject, body, text, meta = daily_report.build_report(now=NOW)
    # 40/500 = 8% >= 4% threshold for the ISP
    assert meta["anomalies"] >= 1
    assert subject.startswith("⚠")


def test_quiet_day_has_no_anomaly(monkeypatch):
    quiet = _base_results(dims=[{"dim": "isp", "dim_value": "Gmail", "s1": "500", "d1": "499", "pb1": "1", "c1": "0",
                                 "dco1": "400", "s0": "3500", "d0": "3490", "pb0": "7", "c0": "0", "dco0": "3000"}])
    monkeypatch.setattr(daily_report, "_run", _fake(quiet))
    subject, body, _, meta = daily_report.build_report(now=NOW)
    assert meta["anomalies"] == 0
    assert not subject.startswith("⚠")
    assert "无异常" in body


def test_low_volume_values_are_not_flagged(monkeypatch):
    small = _base_results(dims=[{"dim": "isp", "dim_value": "Tiny", "s1": "10", "d1": "5", "pb1": "5", "c1": "0",
                                 "dco1": "5", "s0": "70", "d0": "70", "pb0": "0", "c0": "0", "dco0": "60"}])
    monkeypatch.setattr(daily_report, "_run", _fake(small))
    _, _, _, meta = daily_report.build_report(now=NOW)
    assert meta["anomalies"] == 0


def test_missing_vdm_day_is_reported(monkeypatch):
    r = _base_results()
    r["trend"] = [row for row in r["trend"] if row["dt"] != "2026-12-10"]
    monkeypatch.setattr(daily_report, "_run", _fake(r))
    _, body, _, meta = daily_report.build_report(now=NOW)
    assert meta["vdm_ready"] is False
    assert "还没有 2026-12-10 的数据" in body


def test_weekly_window(monkeypatch):
    seen = {}
    def run(queries, deadline=None):
        seen.update(queries)
        return _combined(_base_results())
    monkeypatch.setattr(daily_report, "_run", run)
    subject, _, _, _ = daily_report.build_report(mode="weekly", now=NOW)
    assert "2026-12-04 ~ 2026-12-10" in subject
    assert "BETWEEN '2026-11-27' AND '2026-12-03'" in seen["vdm"]


def test_link_urls_are_attribute_escaped(monkeypatch):
    monkeypatch.setattr(daily_report, "LINKS", [{"label": "x", "url": 'https://e.com/"onmouseover="y'}])
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results()))
    _, body, _, _ = daily_report.build_report(now=NOW)
    assert '"onmouseover="' not in body


def test_bounce_reasons_group_by_pattern_and_show_full_samples(monkeypatch):
    seen = {}
    def run(queries, deadline=None):
        seen.update(queries)
        return _combined(_base_results(bounces=[{"bt": "Permanent", "bst": "General",
                                       "code": "smtp; 550 5.1.1 user unknown <***>", "n": "7",
                                       "samples": "a@example.com\x1fb@example.com"}]))
    monkeypatch.setattr(daily_report, "_run", run)
    _, body, _, _ = daily_report.build_report(now=NOW)
    assert "regexp_replace(r.diagnosticcode" in seen["bounces"]
    assert "count(DISTINCT r.emailaddress)" in seen["bounces"]
    # one address per line, and short columns never break mid-word (163 / Sohu broke "Undetermined")
    assert "a@example.com<br>b@example.com" in body
    nowrap_cells = re.findall(r'<td width="\d+" style="[^"]*white-space:nowrap[^"]*">([^<]*)', body)
    assert {"Permanent", "General", "7", "a@example.com"} <= set(nowrap_cells)
    assert "smtp; 550 5.1.1 user unknown &lt;***&gt;" not in nowrap_cells  # the long code still wraps


def test_short_bounce_columns_have_a_fixed_width_that_fits_the_longest_line(monkeypatch):
    # 2026-12-13 webmail test: 163 ignores white-space:nowrap, Sohu deletes <nobr> with its text; only a fixed
    # width (width attribute + width / min-width) kept "Undetermined" and addresses whole in both. Widths that
    # worked there: 110px for "Undetermined", 70px for the 收件人数 header, 250px for a 30-character address.
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results(bounces=[
        {"bt": "Undetermined", "bst": "OnAccountSuppressionList", "code": "(none)", "n": "1",
         "samples": "bounce@simulator.amazonses.com, x@y.com"}])))
    _, body, _, _ = daily_report.build_report(now=NOW)
    table = body.split("退信原因 Top 5", 1)[1].split("</table>", 1)[0]
    assert "<nobr>" not in body
    cells = re.findall(r'<(th|td)( width="(\d+)")? style="([^"]*)">(.*?)</\1>', table)
    heads = [c for c in cells if c[0] == "th"]
    assert [h[4] for h in heads] == ["类型", "子类型", "诊断码（地址已归并为 ***）", "收件人数", "示例收件人"]
    widths = [int(h[2]) if h[2] else None for h in heads]
    assert widths[2] is None  # the diagnostic code column keeps wrapping
    assert widths[0] >= 110 and widths[3] >= 70 and widths[4] >= 250
    assert widths[1] > widths[0]  # sized from the longest value, not a constant
    for i, c in enumerate(cells[len(heads):]):
        w = widths[i % len(heads)]
        if w is not None:
            assert c[2] == str(w) and f"width:{w}px;min-width:{w}px" in c[3] and "white-space:nowrap" in c[3]
    assert max(w for w in widths if w) <= daily_report.MAX_COL_PX


def test_samples_masked_when_enabled(monkeypatch):
    monkeypatch.setattr(daily_report, "MASK_ADDRESSES", True)
    r = _base_results(bounces=[{"bt": "Permanent", "bst": "General", "code": "550 <***>", "n": "1",
                                "samples": "john.doe+x@example.co.uk"}])
    monkeypatch.setattr(daily_report, "_run", _fake(r))
    _, body, _, _ = daily_report.build_report(now=NOW)
    assert "john.doe" not in body and "***@example.co.uk" in body


def test_zero_volume_dimension_values_are_hidden(monkeypatch):
    r = _base_results(dims=[
        {"dim": "isp", "dim_value": "Gmail", "s1": "500", "d1": "499", "pb1": "1", "c1": "0", "dco1": "400",
         "s0": "3500", "d0": "3490", "pb0": "7", "c0": "0", "dco0": "3000"},
        {"dim": "isp", "dim_value": "NeverUsedISP", "s1": "0", "d1": "0", "pb1": "0", "c1": "0", "dco1": "0",
         "s0": "0", "d0": "0", "pb0": "0", "c0": "0", "dco0": "0"}])
    monkeypatch.setattr(daily_report, "_run", _fake(r))
    _, body, _, _ = daily_report.build_report(now=NOW)
    assert "Gmail" in body and "NeverUsedISP" not in body


def test_empty_source_line_is_omitted(monkeypatch):
    monkeypatch.setattr(daily_report, "LINKS", [{"label": "x", "url": "https://e.com"}])
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results()))
    _, body, _, _ = daily_report.build_report(now=NOW)
    assert "数据来源：</div>" not in body


# ---------- review round 1 (R1-02, R1-05, R1-10, R1-21) ----------
def test_masking_hides_every_local_part(monkeypatch):
    monkeypatch.setattr(daily_report, "MASK_ADDRESSES", True)
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results(bounces=[{
        "bt": "Permanent", "bst": "General", "code": "smtp; 550 ***", "n": "4",
        "samples": "\"ops lead\"@example.com\x1fo'brien@example.com\x1fa+b@x.cn\x1fnot-an-address"}])))
    _, body, _, _ = daily_report.build_report(now=NOW)
    table = body.split("退信原因 Top 5", 1)[1].split("</table>", 1)[0]
    for leaked in ("ops lead", "brien", "a+b", "not-an-address"):
        assert leaked not in table
    assert table.count("***@example.com") == 2 and "***@x.cn" in table


def test_masking_off_keeps_full_samples(monkeypatch):
    monkeypatch.setattr(daily_report, "MASK_ADDRESSES", False)
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results(bounces=[{
        "bt": "Permanent", "bst": "General", "code": "x", "n": "1", "samples": "o'brien@example.com"}])))
    _, body, _, _ = daily_report.build_report(now=NOW)
    assert "o&#x27;brien@example.com" in body


def test_diagnostic_pattern_replaces_quoted_and_apostrophe_addresses():
    import re as _re
    sql_re = _re.search(r"regexp_replace\(r\.diagnosticcode, '((?:[^']|'')*)', '\*\*\*'\)", daily_report.PATTERN).group(1)
    rx = _re.compile(sql_re.replace("''", "'"))
    for code in ("smtp; 550 5.1.1 <o'brien@example.com>: user unknown",
                 'smtp; 550 5.1.1 "ops lead"@example.com unknown', "550 5.1.1 a+b@x.cn: no such user"):
        out = rx.sub("***", code)
        assert "@" not in out and "brien" not in out and "ops lead" not in out and "a+b" not in out, out
    root = os.path.join(os.path.dirname(__file__), "..")
    for rel in ("scripts/gen_quick.py", "scripts/gen_grafana.py"):  # one pattern everywhere
        assert sql_re in open(os.path.join(root, rel), encoding="utf-8").read(), rel


def _days_back(end, n):
    return [(end - dt.timedelta(days=i)).isoformat() for i in range(n)]


def test_weekly_report_with_missing_days_is_not_ready(monkeypatch):
    r = _base_results()
    r["trend"] = [_trend_row("2026-12-10")] + [_trend_row(d_) for d_ in _days_back(dt.date(2026, 12, 3), 7)]
    monkeypatch.setattr(daily_report, "_run", _fake(r))
    subject, body, text, meta = daily_report.build_report(mode="weekly", now=NOW)
    assert meta["vdm_ready"] is False
    assert meta["missing_days"] == [f"2026-12-0{i}" for i in range(4, 10)]
    assert "数据不完整" in subject and "incomplete" in text
    assert "2026-12-04" in body.split("最近 28 天趋势", 1)[0]


def test_baseline_average_uses_only_the_days_that_exist(monkeypatch):
    r = _base_results()
    r["trend"] = [_trend_row("2026-12-10"), _trend_row("2026-12-09", s=700, d=700, pb=0)]
    monkeypatch.setattr(daily_report, "_run", _fake(r))
    _, body, _, meta = daily_report.build_report(now=NOW)
    assert meta["vdm_ready"] is True
    assert "前 7 天日均 700" in body  # 700 over the 1 day that exists, not 700 / 7
    assert "1/7 天" in body


def test_true_zero_days_are_not_missing(monkeypatch):
    r = _base_results()
    r["trend"] = [_trend_row(d_, s=0, d=0, pb=0, dco=0) for d_ in _days_back(dt.date(2026, 12, 10), 28)]
    monkeypatch.setattr(daily_report, "_run", _fake(r))
    subject, body, _, meta = daily_report.build_report(now=NOW)
    assert meta["vdm_ready"] is True and meta["missing_days"] == []
    assert "前 7 天日均 0" in body and "数据不完整" not in subject


def test_empty_vdm_is_not_ready(monkeypatch):
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results(trend=[])))
    subject, body, _, meta = daily_report.build_report(now=NOW)
    assert meta["vdm_ready"] is False and "数据不完整" in subject
    assert "前 7 天日均 –" in body


def test_bounce_rise_from_a_measured_zero_baseline_is_flagged(monkeypatch):
    dims = [{"dim": "isp", "dim_value": "Gmail", "s1": "100", "d1": "98", "pb1": "2", "c1": "0", "dco1": "90",
             "s0": "700", "d0": "700", "pb0": "0", "c0": "0", "dco0": "600"}]
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results(dims=dims)))
    _, body, _, meta = daily_report.build_report(now=NOW)
    assert meta["anomalies"] == 1 and "ISP Gmail：退信率 2.00%" in body


def test_complaint_rise_from_a_measured_zero_baseline_is_flagged(monkeypatch):
    dims = [{"dim": "isp", "dim_value": "Gmail", "s1": "2000", "d1": "2000", "pb1": "0", "c1": "1", "dco1": "1500",
             "s0": "7000", "d0": "7000", "pb0": "0", "c0": "0", "dco0": "6000"}]
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results(dims=dims)))
    _, body, _, meta = daily_report.build_report(now=NOW)
    assert "投诉率 0.067%" in body and meta["anomalies"] == 1


def test_no_baseline_at_all_is_not_a_rise(monkeypatch):
    dims = [{"dim": "isp", "dim_value": "New", "s1": "100", "d1": "98", "pb1": "2", "c1": "0", "dco1": "90",
             "s0": "0", "d0": "0", "pb0": "0", "c0": "0", "dco0": "0"}]
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results(dims=dims)))
    _, _, _, meta = daily_report.build_report(now=NOW)
    assert meta["anomalies"] == 0


def test_open_click_not_collected_is_not_shown_as_zero(monkeypatch):
    # No Open / Click events in the window and collection off: "not collected", not 0% (R1-10; since R2-14 the
    # display follows the data, so real historical opens still show, see the round 2 tests).
    eng = [{"w": "cur", "delivered": "100", "opened_all": "0", "opened_h": "0", "clicked_h": "0"}]
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results(engagement=eng)))
    monkeypatch.setattr(daily_report, "COLLECT_OPEN_CLICK", False)
    _, body, _, _ = daily_report.build_report(now=NOW)
    assert "未采集" in body.split("互动", 1)[1]
    monkeypatch.setattr(daily_report, "COLLECT_OPEN_CLICK", True)
    _, body, _, _ = daily_report.build_report(now=NOW)
    assert "未采集" not in body and "0.00%" in body.split("互动", 1)[1]


# ---------- review round 2 (R2-02, R2-03, R2-08, R2-14, R2-17) ----------
def _address_regex():
    import re as _re
    sql_re = _re.search(r"regexp_replace\(r\.diagnosticcode, '((?:[^']|'')*)', '\*\*\*'\)", daily_report.PATTERN).group(1)
    return _re.compile(sql_re.replace("''", "'"))


@pytest.mark.parametrize("code,leak", [
    ("550 5.1.1 <reviewer@[192.0.2.1]>: unknown", "reviewer"),
    ('550 5.1.1 "Terry \\"T\\" Jones"@example.com unknown', "Terry"),
    ('550 "a,b@c"@example.com unknown', "a,b"),
])
def test_diagnostic_pattern_hides_address_literals_and_escaped_quotes(code, leak):
    out = _address_regex().sub("***", code)
    assert leak not in out and "@" not in out, out


def test_samples_are_split_on_a_separator_addresses_cannot_contain(monkeypatch):
    monkeypatch.setattr(daily_report, "MASK_ADDRESSES", True)
    assert "array_join(slice(array_sort(array_agg(DISTINCT r.emailaddress)), 1, 3), chr(31))" in \
        daily_report._queries(*["2026-12-10"] * 6)["bounces"]
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results(bounces=[{
        "bt": "Permanent", "bst": "General", "code": "x", "n": "2",
        "samples": '"private, part@x"@example.com\x1fb@y.cn'}])))
    _, body, _, _ = daily_report.build_report(now=NOW)
    table = body.split("退信原因 Top 5", 1)[1].split("</table>", 1)[0]
    assert "private" not in table and "***@example.com" in table and "***@y.cn" in table


def _all_days(end, n=28):
    return {(end - dt.timedelta(days=i)).isoformat() for i in range(n)}


@pytest.mark.parametrize("dim", ["isp", "identity", "configuration-set"])
def test_one_missing_dimension_makes_the_report_incomplete(monkeypatch, dim):
    full = _all_days(dt.date(2026, 12, 10))
    exported = {d: set(full) for d in ("isp", "identity", "configuration-set")}
    exported[dim].discard("2026-12-10")
    monkeypatch.setattr(daily_report, "_exported_days", lambda start, end: exported)
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results()))
    subject, body, _, meta = daily_report.build_report(now=NOW)
    assert meta["vdm_ready"] is False and "数据不完整" in subject
    assert meta["missing"] == {dim: ["2026-12-10"]}
    assert f"{daily_report.DIM_LABEL[dim]} 维度还没有 2026-12-10" in body


def test_all_dimensions_exported_with_zero_sends_is_ready(monkeypatch):
    full = _all_days(dt.date(2026, 12, 10))
    monkeypatch.setattr(daily_report, "_exported_days",
                        lambda start, end: {d: set(full) for d in ("isp", "identity", "configuration-set")})
    r = _base_results(dims=[])
    r["trend"] = [_trend_row(d_, s=0, d=0, pb=0, dco=0) for d_ in sorted(full)]
    monkeypatch.setattr(daily_report, "_run", _fake(r))
    subject, body, _, meta = daily_report.build_report(now=NOW)
    assert meta["vdm_ready"] is True and "数据不完整" not in subject and "无异常" in body


def test_dimension_baseline_uses_that_dimensions_own_days(monkeypatch):
    full = _all_days(dt.date(2026, 12, 10))
    exported = {d: set(full) for d in ("isp", "identity", "configuration-set")}
    exported["identity"] -= {f"2026-12-0{i}" for i in range(3, 9)}  # 1 of the 7 baseline days left
    monkeypatch.setattr(daily_report, "_exported_days", lambda start, end: exported)
    dims = [{"dim": "identity", "dim_value": "example.com", "s1": "100", "d1": "100", "pb1": "0", "c1": "0",
             "dco1": "90", "s0": "700", "d0": "700", "pb0": "0", "c0": "0", "dco0": "600"}]
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results(dims=dims)))
    _, body, _, _ = daily_report.build_report(now=NOW)
    row = body.split("按发件身份 Top 10", 1)[1].split("</tr>", 2)[1]
    assert ">700<" in row  # 700 over the one baseline day identity has, not 700 / 7


def test_incomplete_week_has_no_change_rate_and_no_all_clear(monkeypatch):
    r = _base_results(dims=[])
    r["trend"] = [_trend_row("2026-12-10", s=100, d=100, pb=0)] + \
        [_trend_row(d_, s=100, d=100, pb=0) for d_ in _days_back(dt.date(2026, 12, 3), 7)]
    monkeypatch.setattr(daily_report, "_run", _fake(r))
    _, body, _, meta = daily_report.build_report(mode="weekly", now=NOW)
    assert meta["vdm_ready"] is False
    assert "-86%" not in body and "无异常" not in body and "无法判断" in body


def test_engagement_shows_data_that_exists_even_if_collection_is_now_off(monkeypatch):
    monkeypatch.setattr(daily_report, "COLLECT_OPEN_CLICK", False)
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results()))  # cur window has real opens
    _, body, _, _ = daily_report.build_report(now=NOW)
    assert "20.00%" in body.split("互动", 1)[1]


def test_engagement_with_collection_on_and_no_events_is_zero(monkeypatch):
    monkeypatch.setattr(daily_report, "COLLECT_OPEN_CLICK", True)
    eng = [{"w": "cur", "delivered": "100", "opened_all": "0", "opened_h": "0", "clicked_h": "0"}]
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results(engagement=eng)))
    _, body, _, _ = daily_report.build_report(now=NOW)
    assert "未采集" not in body and "0.00%" in body.split("互动", 1)[1]


def test_a_failed_engagement_query_does_not_stop_the_report(monkeypatch):
    r = _base_results()
    del r["engagement"]
    r["_errors"] = {"engagement": {"query_id": "q-1", "reason": "Query exhausted resources"}}
    monkeypatch.setattr(daily_report, "_run", _fake(r))
    _, body, _, _ = daily_report.build_report(now=NOW)
    assert "退信原因 Top 5" in body and "查询失败" in body.split("互动", 1)[1]


def test_engagement_is_described_by_send_day():
    src = open(os.path.join(os.path.dirname(__file__), "..", "src", "daily_report.py"), encoding="utf-8").read()
    assert "按送达日期" not in src and "按发送日期" in src


# ---------- review round 3 (R3-03, R3-04, R3-05, R3-06, R3-08, R3-09) ----------
from botocore.exceptions import ClientError as _ClientError


def test_coverage_is_listed_before_the_queries_run(monkeypatch):
    # A file written after the queries ran is not in this report's numbers: it must count as missing (R3-03).
    order = []
    monkeypatch.setattr(daily_report, "_exported_days", lambda start, end: order.append("list") or None)
    results = _base_results()
    monkeypatch.setattr(daily_report, "_run", lambda q, deadline=None: order.append("query") or _combined(results))
    daily_report.build_report(now=NOW)
    assert order == ["list", "query"]


class _Pages:
    def __init__(self, by_prefix):
        self.by_prefix = by_prefix

    def get_paginator(self, name):
        return self

    def paginate(self, Bucket, Prefix, StartAfter):
        for page in self.by_prefix[Prefix]:
            if isinstance(page, Exception):
                raise page
            yield {"Contents": [{"Key": f"{Prefix}dt={d}/data.csv"} for d in page]}


def test_a_failed_listing_of_one_dimension_is_unknown_not_complete(monkeypatch):
    p = daily_report.VDM_PREFIX
    err = _ClientError({"Error": {"Code": "AccessDenied", "Message": "x"}}, "ListObjectsV2")
    monkeypatch.setattr(daily_report, "BUCKET", "b")
    monkeypatch.setattr(daily_report, "s3", _Pages({f"{p}isp/": [["2026-12-09", "2026-12-10"]],
                                                     f"{p}identity/": [["2026-12-09"]],
                                                     f"{p}configuration-set/": [["2026-12-09"], err]}))
    exported = REAL_EXPORTED_DAYS("2026-12-01", "2026-12-10")
    days = {k: None if v is None else set(v) for k, v in exported.items()}  # {day: listed version} -> days
    assert days == {"isp": {"2026-12-09", "2026-12-10"}, "identity": {"2026-12-09"}, "configuration-set": None}
    monkeypatch.setattr(daily_report, "_exported_days", lambda start, end: exported)
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results()))
    subject, body, _, meta = daily_report.build_report(now=NOW)
    assert meta["vdm_ready"] is False and meta["missing"]["identity"] == ["2026-12-10"]
    assert meta["unknown_dims"] == ["configuration-set"] and "无法确认" in body and "无异常" not in body


class _Athena:
    """Fake Athena: core queries succeed at once; `optional` decides how the engagement query behaves."""
    def __init__(self, engagement="ok", core="ok"):
        self.engagement, self.core, self.stopped = engagement, core, []

    def start_query_execution(self, QueryString, **kw):
        name = QueryString.split()[0]
        if name == "engagement" and self.engagement == "start":
            raise _ClientError({"Error": {"Code": "InvalidRequestException", "Message": "x"}}, "StartQueryExecution")
        return {"QueryExecutionId": name}

    def get_query_execution(self, QueryExecutionId):
        running = (QueryExecutionId == "engagement" and self.engagement == "running") or \
            (QueryExecutionId == "vdm" and self.core == "running")
        return {"QueryExecution": {"Status": {"State": "RUNNING" if running else "SUCCEEDED"}}}

    def get_query_results(self, QueryExecutionId, **kw):
        if QueryExecutionId == "engagement" and self.engagement == "read":
            raise _ClientError({"Error": {"Code": "InternalServerException", "Message": "x"}}, "GetQueryResults")
        return {"ResultSet": {"Rows": [{"Data": [{"VarCharValue": "c"}]}]}}

    def stop_query_execution(self, QueryExecutionId):
        self.stopped.append(QueryExecutionId)


def _fast_clock(monkeypatch):
    clock = {"t": 0.0}
    monkeypatch.setattr(daily_report.time, "time", lambda: clock["t"])
    monkeypatch.setattr(daily_report.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))


QUERIES = {"vdm": "vdm q", "other": "other q", "bounces": "bounces q", "engagement": "engagement q"}


@pytest.mark.parametrize("how", ["start", "running", "read"])
def test_an_optional_query_failing_anywhere_leaves_the_core_results(monkeypatch, how):
    _fast_clock(monkeypatch)
    fake = _Athena(engagement=how)
    monkeypatch.setattr(daily_report, "athena", fake)
    out = daily_report._run(QUERIES)
    assert out["vdm"] == [] and out["engagement"] is None and "engagement" in out["_errors"]
    if how == "running":
        assert fake.stopped == ["engagement"]


def test_a_core_query_that_never_finishes_still_fails_the_report(monkeypatch):
    _fast_clock(monkeypatch)
    monkeypatch.setattr(daily_report, "athena", _Athena(core="running"))
    with pytest.raises(TimeoutError):
        daily_report._run(QUERIES)


def test_query_errors_in_the_mail_show_the_query_id_not_the_raw_reason(monkeypatch):
    r = _base_results()
    r["bounces"] = None
    del r["engagement"]
    reason = "Failed: ops.lead@example.com in s3://data-bucket/ses-events/dt=2026-12-10/x.gz"
    r["_errors"] = {"bounces": {"query_id": "q-bounce", "reason": reason},
                    "engagement": {"query_id": "q-eng", "reason": reason}}
    monkeypatch.setattr(daily_report, "MASK_ADDRESSES", True)
    monkeypatch.setattr(daily_report, "_run", _fake(r))
    _, body, text, _ = daily_report.build_report(now=NOW)
    assert "q-bounce" in body and "q-eng" in body
    assert "ops.lead" not in body + text and "s3://" not in body + text


def test_engagement_sql_counts_raw_clicks():
    assert "clicked_all" in daily_report._queries(*["2026-12-10"] * 6)["engagement"]


@pytest.mark.parametrize("row,shown", [
    ({"opened_all": "0", "opened_h": "0", "clicked_h": "0", "clicked_all": "1"}, "0.00%"),   # bot / unclassified click
    ({"opened_all": "0", "opened_h": "0", "clicked_h": "1", "clicked_all": "1"}, "1.00%"),   # human click
    ({"opened_all": "0", "opened_h": "0", "clicked_h": "0", "clicked_all": "0"}, "未采集"),   # nothing at all
])
def test_any_open_or_click_event_counts_as_collected(monkeypatch, row, shown):
    monkeypatch.setattr(daily_report, "COLLECT_OPEN_CLICK", False)
    eng = [{"w": "cur", "delivered": "100", **row}]
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results(engagement=eng)))
    _, body, _, _ = daily_report.build_report(now=NOW)
    click_row = body.split("点击率（剔除疑似机器）", 1)[1].split("</tr>", 1)[0]
    assert shown in click_row


def test_a_dimension_anomaly_says_how_many_baseline_days_it_had(monkeypatch):
    full = _all_days(dt.date(2026, 12, 10))
    exported = {d: set(full) for d in ("isp", "identity", "configuration-set")}
    exported["identity"] -= {f"2026-12-0{i}" for i in range(3, 9)}  # 1 of 7 baseline days
    monkeypatch.setattr(daily_report, "_exported_days", lambda start, end: exported)
    dims = [{"dim": "identity", "dim_value": "example.com", "s1": "100", "d1": "98", "pb1": "2", "c1": "0",
             "dco1": "90", "s0": "100", "d0": "100", "pb0": "0", "c0": "0", "dco0": "90"}]
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results(dims=dims)))
    _, body, _, meta = daily_report.build_report(now=NOW)
    assert meta["anomalies"] == 1
    anomaly = body.split("<li", 1)[1].split("</li>", 1)[0]
    assert "1/7 天" in anomaly
    assert "1/7 天" in body.split("按发件身份 Top 10", 1)[1].split("</table>", 1)[0]


# ---------- review round 4 (R4-02, R4-04, R4-06, R4-07) ----------
def test_queries_read_only_the_days_the_coverage_counted(monkeypatch):
    # Listed before the queries: the baseline had 1 of 7 days. Six more land before Athena reads; the numbers
    # must still come from that one day, or 700 sends get divided by 1 day (R4-02).
    full = _all_days(dt.date(2026, 12, 10))
    late = {f"2026-12-0{i}" for i in range(3, 9)}
    exported = {d: full - late for d in ("isp", "identity", "configuration-set")}
    monkeypatch.setattr(daily_report, "_exported_days", lambda start, end: exported)
    seen = {}
    r = _base_results(dims=[])
    r["trend"] = [_trend_row(d_, s=100, d=100, pb=0) for d_ in sorted(full)]  # Athena already sees all days

    def run(queries, deadline=None):
        seen.update(queries)
        return _combined(r)
    monkeypatch.setattr(daily_report, "_run", run)
    _, body, _, _ = daily_report.build_report(now=NOW)
    q = seen["vdm"]
    assert q.count("dt IN (") == 3 and "'2026-12-05'" not in q and "'2026-12-09'" in q
    assert "前 7 天日均 100，只有 1/7 天" in body and "+0%" in body


def test_an_unknown_dimension_has_no_per_day_baseline(monkeypatch):
    full = _all_days(dt.date(2026, 12, 10))
    exported = {"isp": set(full), "identity": None, "configuration-set": set(full)}
    monkeypatch.setattr(daily_report, "_exported_days", lambda start, end: exported)
    dims = [{"dim": "identity", "dim_value": "example.com", "s1": "100", "d1": "100", "pb1": "0", "c1": "0",
             "dco1": "90", "s0": "700", "d0": "700", "pb0": "0", "c0": "0", "dco0": "600"}]
    monkeypatch.setattr(daily_report, "_run", _fake(_base_results(dims=dims)))
    _, body, text, meta = daily_report.build_report(now=NOW)
    row = body.split("按发件身份 Top 10", 1)[1].split("</tr>", 2)[1]
    assert ">100<" not in row.split("example.com", 1)[1].split("</td>", 2)[1]  # not 700 / 7 borrowed from ISP
    assert ">–<" in row
    assert meta["unknown_dims"] == ["identity"] and "identity" in text


class _Athena2(_Athena):
    """States per query: SUCCEEDED, RUNNING, FAILED, start-error, status-error."""
    def __init__(self, states, clock=None, start_seconds=0):
        super().__init__()
        self.states, self.clock, self.start_seconds = states, clock, start_seconds

    def start_query_execution(self, QueryString, **kw):
        name = QueryString.split()[0]
        if self.clock:
            self.clock["t"] += self.start_seconds
        if self.states.get(name) == "start-error":
            raise _ClientError({"Error": {"Code": "InvalidRequestException", "Message": "x"}}, "StartQueryExecution")
        return {"QueryExecutionId": name}

    def get_query_execution(self, QueryExecutionId):
        st = self.states.get(QueryExecutionId, "SUCCEEDED")
        if st == "status-error":
            raise _ClientError({"Error": {"Code": "InternalServerException", "Message": "x"}}, "GetQueryExecution")
        return {"QueryExecution": {"Status": {"State": st}}}


@pytest.mark.parametrize("states,stopped", [
    ({"other": "FAILED", "vdm": "RUNNING", "bounces": "RUNNING", "engagement": "RUNNING"},
     {"vdm", "bounces", "engagement"}),
    ({"vdm": "RUNNING", "other": "start-error"}, {"vdm"}),
    ({"vdm": "RUNNING", "engagement": "RUNNING"}, {"vdm", "engagement"}),
])
def test_a_failing_report_cancels_the_queries_it_started(monkeypatch, states, stopped):
    _fast_clock(monkeypatch)
    fake = _Athena2(states)
    monkeypatch.setattr(daily_report, "athena", fake)
    with pytest.raises((RuntimeError, TimeoutError, _ClientError)):
        daily_report._run(QUERIES)
    assert set(fake.stopped) == stopped


def test_an_optional_query_whose_status_cannot_be_read_is_cancelled(monkeypatch):
    _fast_clock(monkeypatch)
    fake = _Athena2({"engagement": "status-error"})
    monkeypatch.setattr(daily_report, "athena", fake)
    out = daily_report._run(QUERIES)
    assert out["engagement"] is None and fake.stopped == ["engagement"]


class _LambdaCtx:
    def __init__(self, clock, budget):
        self.clock, self.end = clock, clock["t"] + budget

    def get_remaining_time_in_millis(self):
        return int((self.end - self.clock["t"]) * 1000)


def test_the_mail_goes_out_within_the_lambda_budget(monkeypatch):
    clock = {"t": 0.0}
    monkeypatch.setattr(daily_report.time, "time", lambda: clock["t"])
    monkeypatch.setattr(daily_report.time, "sleep", lambda s: clock.__setitem__("t", clock["t"] + s))
    monkeypatch.setattr(daily_report, "athena", _Athena2({"engagement": "RUNNING"}, clock, start_seconds=31))
    monkeypatch.setattr(daily_report, "_queries", lambda *a, **k: dict(QUERIES))  # named so the fake can tell them apart
    sent = []
    monkeypatch.setattr(daily_report.ses, "send_email", lambda **kw: sent.append(clock["t"]) or {"MessageId": "m"})
    ctx = _LambdaCtx(clock, 300)
    meta = daily_report.handler({"mode": "daily", "day": "2026-12-10"}, ctx)
    assert sent and sent[0] <= ctx.end - 10 and meta["message_id"] == "m"


# ---------- review round 5 (R5-05) ----------
def test_account_baseline_is_unknown_when_the_isp_listing_failed(monkeypatch):
    # Six of seven baseline files hold only a header: Athena returns rows for one day. Without the ISP listing the
    # report cannot know the day count, so it must not divide by the one day it happened to see.
    full = _all_days(dt.date(2026, 12, 10))
    monkeypatch.setattr(daily_report, "_exported_days",
                        lambda start, end: {"isp": None, "identity": set(full), "configuration-set": set(full)})
    r = _base_results(dims=[])
    r["trend"] = [_trend_row("2026-12-10", s=100, d=100, pb=0), _trend_row("2026-12-09", s=700, d=700, pb=0)]
    monkeypatch.setattr(daily_report, "_run", _fake(r))
    _, body, _, meta = daily_report.build_report(now=NOW)
    head = body.split("最近 28 天趋势", 1)[0]
    assert "前 7 天日均 –" in head and "前 7 天日均 700" not in head and meta["unknown_dims"] == ["isp"]


def test_account_baseline_counts_header_only_files_as_days(monkeypatch):
    full = _all_days(dt.date(2026, 12, 10))
    monkeypatch.setattr(daily_report, "_exported_days", lambda start, end: {d: set(full) for d in daily_report.DIM_LABEL})
    r = _base_results(dims=[])
    r["trend"] = [_trend_row("2026-12-10", s=100, d=100, pb=0), _trend_row("2026-12-09", s=700, d=700, pb=0)]
    monkeypatch.setattr(daily_report, "_run", _fake(r))
    _, body, _, _ = daily_report.build_report(now=NOW)
    assert "前 7 天日均 100" in body.split("最近 28 天趋势", 1)[0]


# ---------- review round 6 (R6-02); R6-01 / R7 re-checks replaced by the retention margin (R11) ----------
def test_a_listed_file_without_rows_counts_as_an_exported_day(monkeypatch):
    # Files newer than the retention margin cannot be deleted while the report runs: a listed file the query read
    # no rows from is an export that holds none, and nothing is re-checked.
    full = _all_days(dt.date(2026, 12, 10))
    monkeypatch.setattr(daily_report, "_exported_days", lambda start, end: {d: set(full) for d in daily_report.DIM_LABEL})
    r = _base_results(dims=[])
    r["trend"] = [row for row in r["trend"] if row["dt"] != "2026-12-10"]  # a real, empty file
    monkeypatch.setattr(daily_report, "_run", _fake(r))
    subject, _, _, meta = daily_report.build_report(now=NOW)
    assert meta["vdm_ready"] is True and "数据不完整" not in subject


def _trend_cell(body, day):
    return body.split("最近 28 天趋势", 1)[1].split(f">{day}<", 1)[1].split("</tr>", 1)[0]


@pytest.mark.parametrize("listing,shown", [
    ("ok", "0 "),            # listed, header-only file: exported, zero
    ("ok-missing", "未导出"),  # listing succeeded, no file for that day
    ("failed", "未知"),        # listing failed, no rows: cannot tell
])
def test_trend_table_tells_missing_from_unknown(monkeypatch, listing, shown):
    full = _all_days(dt.date(2026, 12, 10))
    isp = None if listing == "failed" else (full - {"2026-12-05"} if listing == "ok-missing" else set(full))
    monkeypatch.setattr(daily_report, "_exported_days",
                        lambda start, end: {"isp": isp, "identity": set(full), "configuration-set": set(full)})
    r = _base_results()
    r["trend"] = [row for row in r["trend"] if row["dt"] != "2026-12-05"]
    monkeypatch.setattr(daily_report, "_run", _fake(r))
    _, body, _, _ = daily_report.build_report(now=NOW)
    row = _trend_cell(body, "2026-12-05")
    assert shown in row and all(other not in row for other in {"未导出", "未知", "已过保留期"} - {shown})


def test_one_query_reads_every_vdm_number():
    qs = daily_report._queries(*["2026-12-10"] * 6)
    assert [n for n, q in qs.items() if "vdm_metrics" in q] == ["vdm"]
    assert "GROUP BY GROUPING SETS ((dim, dt), (dim, dim_value))" in qs["vdm"]


# ---------- the real VDM SQL (R8-01) and the retention margin (R11) ----------
# Each VDM query runs in DuckDB on the files that exist at that moment. The lifecycle rule deletes a file only
# RetentionDays after it was written, and days that close to expiry are never read: whatever moment such a file
# disappears (before, between or after the scans, in any scan order), the report never calls itself complete
# with it and never doubles a baseline.
VDM_COLS = ("send_volume", "delivery_volume", "permanent_bounce_volume", "transient_bounce_volume",
            "complaint_volume", "open_volume", "click_volume", "delivery_open_volume", "delivery_click_volume",
            "delivery_complaint_volume")
OLDEST = "2025-11-08"  # NOW minus (400 - 2) days: the first day the report trusts with RetentionDays = 400


def _metric(value, sent, bounced):
    ok = sent - bounced
    return (value, sent, ok, bounced, 0, 0, 0, 0, ok, ok, ok)


class _VdmS3:
    """Fake S3 over {dim: {day: [rows]}}: lists the files that exist right now, and nothing else (the report must
    not need any other S3 call)."""
    def __init__(self, files):
        self.files = files

    def get_paginator(self, name):
        return self

    def paginate(self, Bucket, Prefix, StartAfter):
        dim = Prefix.rstrip("/").rsplit("/", 1)[1]
        return [{"Contents": [{"Key": f"{Prefix}dt={x}/data.csv"} for x in sorted(self.files[dim])
                              if f"{Prefix}dt={x}/data.csv" > StartAfter]}]


def _duck(sql, files):
    import duckdb  # test dependency: runs the Trino SQL the report sends to Athena
    db = duckdb.connect()
    db.execute(f"CREATE TABLE vdm_metrics (dim VARCHAR, dt VARCHAR, dim_value VARCHAR, "
               f"{', '.join(c + ' DOUBLE' for c in VDM_COLS)})")
    rows = [(d, x, *m) for d, days in files.items() for x, ms in days.items() for m in ms]
    if rows:
        db.executemany(f"INSERT INTO vdm_metrics VALUES ({', '.join(['?'] * 13)})", rows)
    cur = db.execute(sql)
    names = [c[0] for c in cur.description]
    # Athena returns every value as a string and NULL as no value
    return [{k: None if v is None else str(v) for k, v in zip(names, r)} for r in cur.fetchall()]


def _vdm_names():
    return [n for n, q in daily_report._queries(*["2026-12-10"] * 6).items() if "vdm_metrics" in q]


def _expiry_runs():
    """(order of the VDM scans, how many scans run before the file expires): every order, every moment."""
    import itertools
    n = len(_vdm_names())
    return [(order, at) for order in itertools.permutations(range(n)) for at in range(n + 1)]


def _report_with_expiry(monkeypatch, files, gone, order, at, day="2026-12-10", retention=400):
    monkeypatch.setattr(daily_report, "_exported_days", REAL_EXPORTED_DAYS)
    monkeypatch.setattr(daily_report, "BUCKET", "b")
    monkeypatch.setattr(daily_report, "RETENTION_DAYS", retention)
    monkeypatch.setattr(daily_report, "s3", _VdmS3(files))

    def run(queries, deadline=None):
        vdm = [n for n, q in queries.items() if "vdm_metrics" in q]
        out = {n: [] for n in queries if n not in vdm}
        for i, k in enumerate(order):
            if i == at:
                files[gone[0]].pop(gone[1])
            out[vdm[k]] = _duck(queries[vdm[k]], files)
        if at == len(order):
            files[gone[0]].pop(gone[1])  # expired after every scan
        out["_errors"] = {}
        return out
    monkeypatch.setattr(daily_report, "_run", run)
    return daily_report.build_report(day=day, now=NOW)


def _vdm_files(end=dt.date(2026, 12, 10), n=28):
    days = sorted(_all_days(end, n))
    return {d: {x: [_metric("all", 1000, 10)] for x in days} for d in daily_report.DIM_LABEL}


def test_the_margin_follows_retention_days():
    assert (NOW.date() - dt.timedelta(days=400 - daily_report.EXPIRY_MARGIN_DAYS)).isoformat() == OLDEST


@pytest.mark.parametrize("dim", ["isp", "identity", "configuration-set"])
def test_a_period_day_that_can_expire_during_the_run_is_never_trusted(monkeypatch, dim):
    # Resending the report for the day before OLDEST: one value of `dim` sends 100 with 10 hard bounces (10%),
    # the account stays at 1%, and the lifecycle rule deletes that file at some moment of the run.
    day = "2025-11-07"
    for order, at in _expiry_runs():
        files = _vdm_files(dt.date(2025, 11, 7))
        files[dim][day] = [_metric("hot", 100, 10), _metric("other", 900, 0)]
        subject, body, _, meta = _report_with_expiry(monkeypatch, files, (dim, day), order, at, day=day)
        case = (dim, order, at)
        assert meta["vdm_ready"] is False and meta["expired_days"] == [day], case
        assert "已过保留期" in body and "数据不完整" in subject and "无异常" not in body, case


@pytest.mark.parametrize("dim", ["isp", "identity", "configuration-set"])
def test_the_first_trusted_day_is_complete_and_flags_the_spike(monkeypatch, dim):
    files = _vdm_files(dt.date(2025, 11, 8))
    files[dim][OLDEST] = [_metric("hot", 100, 10), _metric("other", 900, 0)]
    files[dim]["2025-11-01"] = [_metric("hot", 100, 0)]  # a baseline day past the margin: never read
    order = tuple(range(len(_vdm_names())))
    subject, body, _, meta = _report_with_expiry(monkeypatch, files, (dim, "2025-11-01"), order, len(order),
                                                 day=OLDEST)
    assert meta["vdm_ready"] is True and meta["expired_days"] == [] and meta["anomalies"] >= 1


def test_an_expiring_baseline_file_never_doubles_the_daily_average(monkeypatch):
    # Two baseline days of 100 sends each for one identity; the older one is past the margin and expires at some
    # moment of the run. It is never read, so the average is always 100 over the one trusted day.
    for order, at in _expiry_runs():
        files = _vdm_files(dt.date(2025, 11, 10))
        files["identity"] = {x: [_metric("example.com", 100, 0)] for x in ("2025-11-07", "2025-11-08", "2025-11-10")}
        _, body, _, _ = _report_with_expiry(monkeypatch, files, ("identity", "2025-11-07"), order, at,
                                            day="2025-11-10")
        table = body.split("按发件身份 Top 10", 1)[1].split("</table>", 1)[0]
        cells = re.findall(r"<td[^>]*>([^<]*)</td>", table)
        assert cells[:3] == ["example.com", "100", "100"], (order, at, cells)


def test_real_sql_counts_a_header_only_file_and_shows_older_trend_days_past_retention(monkeypatch):
    # RetentionDays = 22: the trend days before 2026-11-21 are past the margin, the period and baseline are not.
    files = _vdm_files()
    files["identity"]["2026-12-09"] = []  # header-only export
    order = tuple(range(len(_vdm_names())))
    subject, body, _, meta = _report_with_expiry(monkeypatch, files, ("isp", "2026-11-20"), order, 0, retention=22)
    assert meta["vdm_ready"] is True and "数据不完整" not in subject and meta["anomalies"] == 0
    assert "只有" not in body.split("按发件身份 Top 10", 1)[1].split("</table>", 1)[0]
    assert "已过保留期" in _trend_cell(body, "2026-11-20") and "已过保留期" in _trend_cell(body, "2026-11-13")
    assert "已过保留期" not in _trend_cell(body, "2026-11-21")


def test_no_query_reads_a_partition_past_the_margin():
    qs = daily_report._queries("2026-12-01", "2026-12-01", "2026-11-24", "2026-11-30", "2026-11-04", "2026-12-11",
                               oldest="2026-11-28")
    assert "dt >= '2026-11-28'" in qs["vdm"]
    assert "dt BETWEEN '2026-11-30' AND '2026-12-11'" in qs["bounces"]  # the period (and the day before) is after it
    assert qs["engagement"].count("dt BETWEEN '2026-11-28' AND '2026-12-11'") == 2  # the baseline did not
    assert "'2026-11-24' AND '2026-12-11'" not in qs["engagement"]


# ---------- review round 12 (R12-01, R12-03, R12-04, R12-05) ----------
# Firehose names an S3 object by the arrival time of its EARLIEST record, so an event that arrives at 00:01 can sit
# in the previous day's partition (docs: firehose/latest/dev/s3-prefixes.html). Queries that filter on event time
# read one partition more.
def test_event_queries_read_the_partition_before_their_first_day():
    qs = daily_report._queries("2026-12-10", "2026-12-10", "2026-12-03", "2026-12-09", "2026-11-13", "2026-12-11")
    assert "dt BETWEEN '2026-12-09' AND '2026-12-11'" in qs["bounces"]
    assert qs["engagement"].count("dt BETWEEN '2026-12-02' AND '2026-12-11'") == 2


def _report_with_retention(monkeypatch, retention, results=None):
    full = _all_days(dt.date(2026, 12, 10))
    monkeypatch.setattr(daily_report, "RETENTION_DAYS", retention)
    monkeypatch.setattr(daily_report, "_exported_days", lambda start, end: {d: {x for x in full if x >= start}
                                                                             for d in daily_report.DIM_LABEL})
    r = results or _base_results(dims=[], bounces=[])
    r["engagement"] = [{"w": "cur", "delivered": "1", "opened_all": "1", "opened_h": "1", "clicked_h": "0",
                        "clicked_all": "0"},
                       {"w": "base", "delivered": "1", "opened_all": "1", "opened_h": "1", "clicked_h": "0",
                        "clicked_all": "0"}]
    monkeypatch.setattr(daily_report, "_run", _fake(r))
    return daily_report.build_report(now=NOW)


def _engagement_row(body, name):
    sec = body.split(">互动<", 1)[1]
    return re.findall(r"<td[^>]*>([^<]*)</td>", sec.split(f">{name}<", 1)[1].split("</tr>", 1)[0])


def test_events_before_the_margin_give_no_rate_and_no_false_zero(monkeypatch):
    # RetentionDays = 3: the margin is 2026-12-10, so the period's events (from the partition of 2026-12-09) are
    # partly gone: a few late events must not pass for the whole period (R12-03).
    _, body, _, _ = _report_with_retention(monkeypatch, 3)
    bounces = body.split("退信原因 Top 5", 1)[1].split("<h3", 1)[0]
    assert "本期没有退信事件" not in bounces and "已过保留期" in bounces
    assert _engagement_row(body, "打开率（剔除疑似机器）")[:2] == ["–", "–"]
    assert "已过保留期" in body.split(">互动<", 1)[1]


def test_a_baseline_before_the_margin_gives_no_baseline_rate(monkeypatch):
    # RetentionDays = 9: the margin is 2026-12-04; the period's events are complete, the baseline's are not.
    _, body, _, _ = _report_with_retention(monkeypatch, 9)
    assert _engagement_row(body, "打开率（剔除疑似机器）")[:2] == ["100.00%", "–"]
    assert "本期没有退信事件" in body


def test_no_baseline_means_only_the_absolute_lines_were_checked(monkeypatch):
    # RetentionDays = 3: the whole baseline is past the margin, the period is complete (R12-04): the identity that
    # sent 200 cannot be compared with anything.
    dims = [{"dim": "identity", "dim_value": "a.example", "s1": "200", "d1": "196", "pb1": "4", "c1": "0",
             "dco1": "190", "s0": "0", "d0": "0", "pb0": "0", "c0": "0", "dco0": "0"}]
    subject, body, text, meta = _report_with_retention(monkeypatch, 3, _base_results(dims=dims, bounces=[]))
    assert meta["vdm_ready"] is True and meta["anomalies"] == 0
    verdict = body.split(">异常<", 1)[1].split("<h3", 1)[0]
    assert "无异常。" not in verdict and "只检查了绝对阈值" in verdict and "发件身份 a.example" in verdict
    assert "absolute thresholds only" in text and "a.example" in text


def test_a_value_without_baseline_sends_is_named_even_when_its_dimension_has_baseline_days(monkeypatch):
    # Every baseline file is there, but identity a.example sent nothing in those days (R13-01): no relative
    # judgement for it (R1-21), and the verdict says so instead of a plain "无异常".
    dims = [{"dim": "identity", "dim_value": "a.example", "s1": "200", "d1": "196", "pb1": "4", "c1": "0",
             "dco1": "190", "s0": "0", "d0": "0", "pb0": "0", "c0": "0", "dco0": "0"},
            {"dim": "isp", "dim_value": "Gmail", "s1": "500", "d1": "499", "pb1": "1", "c1": "0",
             "dco1": "0", "s0": "3500", "d0": "3490", "pb0": "7", "c0": "0", "dco0": "0"}]  # no FBL: not applicable
    _, body, text, meta = _report_with_retention(monkeypatch, 400, _base_results(dims=dims, bounces=[]))
    verdict = body.split(">异常<", 1)[1].split("<h3", 1)[0]
    assert meta["anomalies"] == 0 and "无异常。" not in verdict
    assert "发件身份 a.example" in verdict and "Gmail" not in verdict
    assert "a.example" in text and "Gmail" not in text.split("Anomalies", 1)[1]


def test_a_measured_zero_baseline_still_shows_a_rise(monkeypatch):
    dims = [{"dim": "identity", "dim_value": "a.example", "s1": "200", "d1": "196", "pb1": "4", "c1": "0",
             "dco1": "190", "s0": "1400", "d0": "1400", "pb0": "0", "c0": "0", "dco0": "1300"}]
    _, body, _, meta = _report_with_retention(monkeypatch, 400, _base_results(dims=dims, bounces=[]))
    assert meta["anomalies"] == 1 and "只检查了绝对阈值" not in body


def test_a_full_baseline_keeps_the_plain_verdict(monkeypatch):
    _, body, _, _ = _report_with_retention(monkeypatch, 400)
    assert "无异常。" in body and "只检查了绝对阈值" not in body


@pytest.mark.parametrize("mode,retention,trend_full,base_days", [
    ("daily", 30, True, 7), ("daily", 29, False, 7), ("daily", 10, False, 7), ("daily", 9, False, 6),
    ("weekly", 16, False, 7), ("weekly", 15, False, 6)])
def test_retention_needed_for_a_full_trend_and_baseline(monkeypatch, mode, retention, trend_full, base_days):
    # The deploy guide's thresholds for the report of yesterday: 30 days for the trend, 10 / 16 for the
    # daily / weekly baseline (R12-05).
    full = _all_days(dt.date(2026, 12, 10), 40)
    monkeypatch.setattr(daily_report, "RETENTION_DAYS", retention)
    monkeypatch.setattr(daily_report, "_exported_days", lambda start, end: {d: {x for x in full if start <= x <= end}
                                                                             for d in daily_report.DIM_LABEL})
    r = _base_results(dims=[])
    r["trend"] = [_trend_row(d_) for d_ in sorted(full)]
    monkeypatch.setattr(daily_report, "_run", _fake(r))
    _, body, _, _ = daily_report.build_report(mode=mode, now=NOW)
    trend = body.split("最近 28 天趋势", 1)[1]
    assert ("已过保留期" not in trend) is trend_full
    head = body.split("最近 28 天趋势", 1)[0]
    assert ("只有" not in head) if base_days == 7 else (f"只有 {base_days}/7 天" in head)
    guide = (pathlib.Path(__file__).resolve().parent.parent / "docs" / "deploy-guide.md").read_text(encoding="utf-8")
    assert "约 37 天" not in guide and all(f"≥ {n} 天" in guide for n in (30, 10, 16))


def test_a_missing_baseline_names_the_rate_not_the_whole_value(monkeypatch):
    # The bounce rate has a baseline and rises 4x; only the complaint rate has none (no FBL deliveries before):
    # the bounce alert stands, and only the complaint rate is "absolute thresholds only" (R14-01).
    dims = [{"dim": "identity", "dim_value": "mix.example", "s1": "200", "d1": "196", "pb1": "4", "c1": "0",
             "dco1": "98", "s0": "1400", "d0": "1393", "pb0": "7", "c0": "0", "dco0": "0"}]
    _, body, text, meta = _report_with_retention(monkeypatch, 400, _base_results(dims=dims, bounces=[]))
    assert meta["anomalies"] == 1 and "mix.example：退信率 2.00%" in body
    for out in (body, text):
        assert "发件身份 mix.example 的投诉率" in out and "mix.example 的退信率" not in out
