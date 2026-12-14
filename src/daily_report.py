"""Daily (or weekly) SES deliverability report, sent with SES.

Reads the Athena tables built by this stack:
  vdm_metrics  - VDM daily metrics (all mail in the account; single-recipient mail only,
                 mailbox simulator excluded)
  ses_events   - SES event publishing via Firehose (only mail sent with the configured
                 configuration sets)
All dates are UTC. No LLM: anomalies are fixed rules, so numbers are deterministic.

Event (optional): {"mode": "weekly"} for the last 7 days vs the 7 days before;
                  {"day": "YYYY-MM-DD"} to report a specific day.
"""
import datetime as dt
import html
import json
import math
import os
import re
import time

import boto3

athena = boto3.client("athena")
ses = boto3.client("sesv2")
s3 = boto3.client("s3")

DB = os.environ["DATABASE"]
WG = os.environ["WORKGROUP"]
FROM = os.environ["REPORT_FROM"]
TO = [x.strip() for x in os.environ["REPORT_TO"].split(",") if x.strip()]
CONFIG_SET = os.environ["REPORT_CONFIG_SET"]
BOUNCE_T = float(os.environ.get("BOUNCE_THRESHOLD", "0.04"))
COMPLAINT_T = float(os.environ.get("COMPLAINT_THRESHOLD", "0.0008"))
MIN_VOLUME = int(os.environ.get("MIN_VOLUME", "100"))
MASK_ADDRESSES = os.environ.get("MASK_ADDRESSES", "false").lower() == "true"
# false when the base stack was deployed with CollectOpenClickEvents=false: SES then records no opens or clicks
COLLECT_OPEN_CLICK = os.environ.get("COLLECT_OPEN_CLICK", "true").lower() == "true"
LINKS = json.loads(os.environ.get("LINKS", "[]"))
BUCKET = os.environ.get("BUCKET", "")       # to see which VDM files were exported (one per dimension and day)
RETENTION_DAYS = int(os.environ.get("RETENTION_DAYS", "400"))  # the bucket's lifecycle expiry (RetentionDays)
EXPIRY_MARGIN_DAYS = 2  # files within this many days of their lifecycle expiry are not read (see build_report)
VDM_PREFIX = "ses-vdm/metrics/"
OPTIONAL = {"bounces", "engagement"}        # a failure here leaves a note in its section, not a failed report
SEP = "\x1f"                               # joins sample addresses: unlike ", " it cannot occur in an address
TREND_DAYS = 28  # 4 whole weeks: every weekday appears exactly 4 times
SPARK = "▁▂▃▄▅▆▇█"
DIM_LABEL = {"isp": "ISP", "identity": "发件身份", "configuration-set": "Configuration set"}


# ---------- Athena ----------

def _stop(qid):
    try:
        athena.stop_query_execution(QueryExecutionId=qid)
    except Exception:  # noqa: BLE001 - best effort: it may already have finished
        pass


def _run(queries, deadline=None):
    """Start all queries, wait for all, return {name: [row dict, ...]}, all by `deadline` (at most 180 s from now).
    An OPTIONAL query that fails anywhere (start, status, timeout, reading results) gives None and
    {"query_id", "reason"} under "_errors" and is cancelled; the reason goes to the Lambda log only, never into the
    mail. Any failure of another query raises, after cancelling every query still running."""
    out, errors, ids, finished = {}, {}, {}, set()
    until = min(deadline or float("inf"), time.time() + 180)

    def fail(name, qid, reason, exc=None):
        if name not in OPTIONAL:
            raise exc or RuntimeError(f"query {name} {reason}")
        if qid:
            _stop(qid)
        out[name], errors[name] = None, {"query_id": qid, "reason": reason}
        print(json.dumps({"optional_query_failed": name, "query_id": qid, "reason": str(reason)[:1000]}))

    try:
        for name, sql in queries.items():
            if time.time() > until:
                fail(name, None, "not started: out of time", TimeoutError(f"no time left to start {name}"))
                continue
            try:
                ids[name] = athena.start_query_execution(
                    QueryString=sql, QueryExecutionContext={"Database": DB}, WorkGroup=WG)["QueryExecutionId"]
            except Exception as e:  # noqa: BLE001 - re-raised by fail() unless optional
                fail(name, None, f"start: {type(e).__name__}: {e}", e)
        while len(out) < len(queries):
            if time.time() > until:
                pending = [n for n in ids if n not in out]
                for n in pending:
                    if n in OPTIONAL:
                        fail(n, ids[n], "timed out")
                core = [n for n in pending if n not in OPTIONAL]
                if core:
                    raise TimeoutError(f"Athena queries not finished: {set(core)}")
                break
            for name, qid in ids.items():
                if name in out:
                    continue
                try:
                    st = athena.get_query_execution(QueryExecutionId=qid)["QueryExecution"]["Status"]
                    if st["State"] in ("SUCCEEDED", "FAILED", "CANCELLED"):
                        finished.add(name)
                    if st["State"] == "SUCCEEDED":
                        out[name] = _rows(qid, until)
                except Exception as e:  # noqa: BLE001 - re-raised by fail() unless optional
                    fail(name, qid, f"{type(e).__name__}: {e}", e)
                    continue
                if st["State"] in ("FAILED", "CANCELLED"):
                    fail(name, qid, f"{st['State']}: {st.get('StateChangeReason')}")
            time.sleep(1)
    except BaseException:
        for name, qid in ids.items():  # do not leave scans running (cost, quota) when the report gives up
            if name not in out and name not in finished:
                _stop(qid)
        raise
    out["_errors"] = errors
    return out


def _exported_days(start, end):
    """{dimension folder: {UTC days with an exported VDM file}} between start and end, or None if it cannot be
    listed (then readiness falls back to the ISP rows Athena returned). A file can legitimately hold no rows."""
    if not BUCKET:
        return None
    out = {}
    for folder in DIM_LABEL:  # a folder that cannot be listed is None ("unknown"); the others keep their facts
        prefix, days = f"{VDM_PREFIX}{folder}/", set()
        try:
            for page in s3.get_paginator("list_objects_v2").paginate(
                    Bucket=BUCKET, Prefix=prefix, StartAfter=f"{prefix}dt={start}"):
                for o in page.get("Contents", []):
                    m = re.search(r"/dt=(\d{4}-\d{2}-\d{2})/data\.csv$", o["Key"])
                    if m and m.group(1) <= end:
                        days.add(m.group(1))
            out[folder] = days
        except Exception as e:  # noqa: BLE001 - the report still goes out, marked incomplete
            print(json.dumps({"listing_failed": folder, "error": f"{type(e).__name__}: {e}"[:300]}))
            out[folder] = None
    return out


def _rows(qid, until=None):
    rows, header, token = [], None, None
    while True:
        if until is not None and time.time() > until:
            raise TimeoutError(f"reading results of {qid} did not finish in time")
        kw = {"QueryExecutionId": qid, "MaxResults": 1000}
        if token:
            kw["NextToken"] = token
        r = athena.get_query_results(**kw)
        for row in r["ResultSet"]["Rows"]:
            vals = [c.get("VarCharValue") for c in row["Data"]]
            if header is None:
                header = vals
            else:
                rows.append(dict(zip(header, vals)))
        token = r.get("NextToken")
        if not token:
            return rows


def _num(v):
    try:
        return float(v)
    except (TypeError, ValueError):
        return 0.0


# ---------- metrics ----------

def _rate(a, b):
    return a / b if b else None


def _pct(x, digits=2):
    return "–" if x is None else f"{x * 100:.{digits}f}%"


def _rates(r, suffix=""):
    g = lambda k: _num(r.get(k + suffix))
    return {
        "send": g("s"),
        "delivery": _rate(g("d"), g("s")),
        "bounce": _rate(g("pb"), g("s")),           # SES / VDM: permanent bounces / sent
        "complaint": _rate(g("c"), g("dco")),       # VDM: complaints / deliveries to FBL ISPs
        "open": _rate(g("o"), g("dop")),            # VDM: opens / deliveries with open tracking
        "click": _rate(g("k"), g("dcl")),
    }


def _sparkline(values):
    vals = [v for v in values if v is not None]
    if not vals:
        return ""
    lo, hi = min(vals), max(vals)
    span = (hi - lo) or 1
    return "".join(" " if v is None else SPARK[int((v - lo) / span * (len(SPARK) - 1))] for v in values)


# ---------- queries ----------

# Athena expression: diagnostic code with e-mail addresses replaced, used as the grouping key. The local part is
# a quoted string or any run of characters that cannot delimit an address in an SMTP reply (so apostrophes,
# plus signs and the like are covered). The same regex is used by the Quick and Grafana datasets.
ADDRESS_SQL_REGEX = r'("(?:[^"\\]|\\.)*"|[^\s<>"(),;:@\[\]]+)@(\[[^\]]*\]|[A-Za-z0-9.-]+)'
PATTERN = f"regexp_replace(r.diagnosticcode, '{ADDRESS_SQL_REGEX}', '***')"

def _prev_day(day):
    return (dt.date.fromisoformat(day) - dt.timedelta(days=1)).isoformat()


def _in_days(days):
    """SQL condition on dt for a set of ISO dates (validated by the listing regex); FALSE for none."""
    return f"dt IN ({', '.join(repr(d) for d in sorted(days))})" if days else "FALSE"


SUMS = ("s", "d", "pb", "tb", "c", "o", "k", "dop", "dcl", "dco")  # per-day totals of the "vdm" query


def _queries(cur_start, cur_end, base_start, base_end, trend_start, today, cover=None, oldest=None):
    """cover: {dimension: days whose file existed when listed, or None if unknown}. The VDM query reads only those
    days, so the numbers and the day counts used to average them always describe the same days. oldest: no query
    reads a partition before this day (files that can expire while the report runs, see build_report)."""
    cover = cover or {}
    def lo(d):  # ISO dates compare as strings
        return max(d, oldest) if oldest else d
    def ev_from(d):
        # Firehose names an object by the arrival time of its EARLIEST record (UTC), so an event that arrived at
        # 00:01 can sit in the previous day's partition: queries on event time read one partition more (R12-01).
        return lo(_prev_day(d))
    not_before = f" AND dt >= '{oldest}'" if oldest else ""
    def days_of(d):
        return f" AND {_in_days(cover[d])}" if cover.get(d) is not None else ""
    others = [f"(dim = '{d}'{days_of(d)})" for d in cover if d != "isp"]
    other_cover = "" if not cover else f" AND ({' OR '.join(others)})" if others else " AND FALSE"
    sums = ("sum(send_volume) s, sum(delivery_volume) d, sum(permanent_bounce_volume) pb, "
            "sum(transient_bounce_volume) tb, sum(complaint_volume) c, sum(open_volume) o, "
            "sum(click_volume) k, sum(delivery_open_volume) dop, sum(delivery_click_volume) dcl, "
            "sum(delivery_complaint_volume) dco")
    def win(a, b, suffix):
        cols = [("s", "send_volume"), ("d", "delivery_volume"), ("pb", "permanent_bounce_volume"),
                ("c", "complaint_volume"), ("dco", "delivery_complaint_volume")]
        return ", ".join(f"sum(if(dt BETWEEN '{a}' AND '{b}', {col}, 0)) {k}{suffix}" for k, col in cols)
    return {
        # One scan for every VDM number (Athena reads the data once for GROUPING SETS): separate queries could each
        # see a different set of files when one expires (lifecycle rule) in between, and then the day coverage, the
        # account totals and the dimension sums would disagree (R8-01). Two groupings come back:
        #   by_day = 1: (dim, dt) - per-day totals; the ISP days are the account trend, since the ISP dimension
        #               covers all mail. A listed file without rows is an export that legitimately holds none (files
        #               close to their lifecycle expiry are not read at all, see build_report).
        #   by_day = 0: (dim, dim_value) - current period (suffix 1) and baseline (suffix 0) per value.
        "vdm": f"SELECT grouping(dim_value) by_day, dim, dim_value, dt, {sums}, "
               f"{win(cur_start, cur_end, '1')}, {win(base_start, base_end, '0')} FROM vdm_metrics "
               f"WHERE ((dim = 'isp' AND dt BETWEEN '{trend_start}' AND '{cur_end}'{days_of('isp')}) "
               f"OR (dim <> 'isp' AND dt BETWEEN '{base_start}' AND '{cur_end}'{other_cover})){not_before} "
               "GROUP BY GROUPING SETS ((dim, dt), (dim, dim_value))",
        # Group by the code with addresses replaced (otherwise every recipient is its own row),
        # and keep up to 3 full example recipients for troubleshooting.
        "bounces": "SELECT bounce.bouncetype bt, bounce.bouncesubtype bst, "
                   f"coalesce(substr({PATTERN}, 1, 160), '(none)') code, "
                   "count(DISTINCT r.emailaddress) n, "
                   "array_join(slice(array_sort(array_agg(DISTINCT r.emailaddress)), 1, 3), chr(31)) samples "
                   "FROM ses_events CROSS JOIN UNNEST(bounce.bouncedrecipients) AS t(r) "
                   f"WHERE dt BETWEEN '{ev_from(cur_start)}' AND '{today}' AND eventtype = 'Bounce' "
                   f"AND substr(bounce.\"timestamp\", 1, 10) BETWEEN '{cur_start}' AND '{cur_end}' "
                   "GROUP BY 1, 2, 3 ORDER BY n DESC LIMIT 5",
        # Cohort by send date (按发送日期): of the mail sent in the window and delivered, how much was opened/clicked
        # by a human (isBotEvent = 'Unlikely') up to now.
        "engagement": f"""WITH d AS (
              SELECT DISTINCT mail.messageid id, substr(mail."timestamp", 1, 10) sd FROM ses_events
              WHERE dt BETWEEN '{ev_from(base_start)}' AND '{today}' AND eventtype = 'Delivery'
                AND substr(mail."timestamp", 1, 10) BETWEEN '{base_start}' AND '{cur_end}'),
            ev AS (
              SELECT mail.messageid id,
                     max(if(eventtype = 'Open', 1, 0)) o_all,
                     max(if(eventtype = 'Open' AND "open".isbotevent = 'Unlikely', 1, 0)) o_h,
                     max(if(eventtype = 'Click' AND click.isbotevent = 'Unlikely', 1, 0)) k_h,
                     max(if(eventtype = 'Click', 1, 0)) k_all
              FROM ses_events WHERE dt BETWEEN '{ev_from(base_start)}' AND '{today}'
                AND eventtype IN ('Open', 'Click') GROUP BY 1)
            SELECT if(d.sd >= '{cur_start}', 'cur', 'base') w, count(*) delivered,
                   sum(coalesce(ev.o_all, 0)) opened_all, sum(coalesce(ev.o_h, 0)) opened_h,
                   sum(coalesce(ev.k_h, 0)) clicked_h, sum(coalesce(ev.k_all, 0)) clicked_all
            FROM d LEFT JOIN ev ON ev.id = d.id GROUP BY 1""",
    }


# ---------- rendering ----------

E = html.escape
TD = 'style="padding:4px 8px;border-bottom:1px solid #eee;font-size:13px"'
TH = 'style="padding:4px 8px;border-bottom:2px solid #ccc;text-align:left;font-size:12px;color:#555"'
# Webmail breaks narrow cells mid-word ("Undetermine / d"). Tested 2026-12-13 with one email holding six variants:
# 163 ignores white-space:nowrap and the nowrap attribute; Sohu ignores the nowrap attribute and deletes <nobr>
# elements together with their text. Only a fixed column width (width attribute + width / min-width style) kept
# words whole in both, so short columns get nowrap plus a width computed from their longest line.
MAX_COL_PX = 360


def _bar(frac, color="#4a90d9"):
    w = max(1, int(round((frac or 0) * 120)))
    return (f'<table cellpadding="0" cellspacing="0" style="display:inline-table"><tr>'
            f'<td style="background:{color};width:{w}px;height:10px;font-size:1px">&nbsp;</td></tr></table>')


def _text_px(s, size):
    """Generous width estimate of one rendered line: CJK and full-width characters 1 em, others 0.62 em."""
    return sum(size if ord(ch) >= 0x2E80 else size * 0.62 for ch in s)


def _col_px(header, cells):
    """Column width that fits the header (12px) and every line of every cell (13px): 8px padding each side + 8px slack."""
    lines = [html.unescape(re.sub(r"<[^>]+>", "", part)) for c in cells for part in re.split(r"<br\s*/?>", c)]
    w = max([_text_px(header, 12)] + [_text_px(line, 13) for line in lines])
    return min(MAX_COL_PX, math.ceil(w) + 24)


def _cell(tag, base, inner, px=None):
    if px is None:
        return f"<{tag} {base}>{inner}</{tag}>"
    style = base[:-1] + f';white-space:nowrap;width:{px}px;min-width:{px}px"'
    return f'<{tag} width="{px}" {style}>{inner}</{tag}>'


def _table(headers, rows, nowrap=()):
    """nowrap: indexes of short columns that must keep words whole (fixed width, see MAX_COL_PX)."""
    px = {i: _col_px(headers[i], [r[i] for r in rows]) for i in nowrap}
    h = "".join(_cell("th", TH, E(x), px.get(i)) for i, x in enumerate(headers))
    b = "".join("<tr>" + "".join(_cell("td", TD, c, px.get(i)) for i, c in enumerate(r)) + "</tr>" for r in rows)
    return f'<table cellpadding="0" cellspacing="0" style="border-collapse:collapse;margin:6px 0 16px">' \
           f"<tr>{h}</tr>{b}</table>"


def _section(title, source, body):
    src = f'<div style="font-size:11px;color:#888">数据来源：{E(source)}</div>' if source else ""
    return f'<h3 style="font-size:15px;margin:18px 0 4px">{E(title)}</h3>{src}{body}'


def _mask_address(addr):
    """Only used when MASK_ADDRESSES is on (for customers that must not e-mail recipient addresses).
    Everything before the last @ is the local part, whatever it contains; without an @ the whole value goes."""
    return "***@" + addr.rsplit("@", 1)[1] if "@" in addr else "***"


def _failed_note(errors, name):
    """What the mail says about a failed query: the query ID only. Athena's reason can quote raw data (addresses,
    object paths), and the mail may go to external inboxes; the reason is in the Lambda log."""
    e = errors.get(name) or {}
    qid = e.get("query_id") if isinstance(e, dict) else None
    return f"查询失败（Athena 查询 ID：{E(qid or '未启动')}，原因见 Lambda 日志）"


def _some(names, n=5):
    return "、".join(names[:n]) + (f" 等 {len(names)} 个" if len(names) > n else "")


def _flag(rate, threshold):
    return rate is not None and rate >= threshold


def build_report(mode="daily", day=None, now=None, deadline=None):
    now = now or dt.datetime.now(dt.timezone.utc)
    today = now.date()
    length = 7 if mode == "weekly" else 1
    cur_end = dt.date.fromisoformat(day) if day else today - dt.timedelta(days=1)
    cur_start = cur_end - dt.timedelta(days=length - 1)
    base_end = cur_start - dt.timedelta(days=1)
    base_start = base_end - dt.timedelta(days=6)
    trend_start = cur_end - dt.timedelta(days=TREND_DAYS - 1)
    # The lifecycle rule deletes a file RetentionDays after it was written, and a file for day D is written on D + 1
    # at the earliest. Days before `oldest` may be deleted while this report runs (between the listing and the
    # scan), so they are never read and count as "已过保留期"; newer files cannot expire during the run. Files are
    # not re-checked after the scan: changing VDM files by hand while a report runs is not supported.
    oldest = (today - dt.timedelta(days=RETENTION_DAYS - EXPIRY_MARGIN_DAYS)).isoformat()
    # List the exported files BEFORE querying: a file that lands after the queries ran is not in these numbers,
    # so it must count as missing, not as "exported, zero sends".
    exported = _exported_days(max(trend_start.isoformat(), oldest), cur_end.isoformat())
    res = _run(_queries(*(d.isoformat() for d in (cur_start, cur_end, base_start, base_end, trend_start, today)),
                        cover=exported, oldest=oldest), deadline)

    vdm = res["vdm"]
    by_day = [r for r in vdm if _num(r["by_day"])]
    trend = {r["dt"]: {k: r[k] for k in SUMS} for r in by_day if r["dim"] == "isp"}
    def days_in(a, b):
        return [(a + dt.timedelta(days=i)).isoformat() for i in range((b - a).days + 1)]
    # Each dimension is its own export file per day; a missing file means "not exported yet", never "nothing
    # sent" (an exported file may hold zeros or no rows). Without a bucket (tests), the ISP rows stand in for all
    # three; a folder that could not be listed is unknown, and then the report is not complete either.
    if exported is None:
        exported = {d: set(trend) for d in DIM_LABEL}
    unknown = [d for d in DIM_LABEL if exported.get(d) is None]
    known = {d: {x for x in exported[d] if x >= oldest} for d in DIM_LABEL if d not in unknown}
    cur_days, base_days = days_in(cur_start, cur_end), days_in(base_start, base_end)
    expired = [x for x in cur_days if x < oldest]  # period days past the retention margin: never complete
    missing = {d: [x for x in cur_days if x >= oldest and x not in known[d]] for d in known}
    missing = {d: v for d, v in missing.items() if v}
    missing_days = sorted({x for v in missing.values() for x in v})
    base_have_dim = {d: sum(x in known[d] for x in base_days) if d in known else None for d in DIM_LABEL}
    # Account totals are the sum over ISPs. Without an ISP listing the rows Athena returned are all we have to sum,
    # but they are not a day count (an exported file may hold no rows), so the baseline average is unknown.
    isp_days = known.get("isp", set(trend))
    base_have = sum(x in isp_days for x in base_days) if "isp" in known else None
    def window_total(a, b):
        agg = {}
        for d_, r in trend.items():
            if a.isoformat() <= d_ <= b.isoformat() and d_ in isp_days:  # the same days as base_have
                for k, v in r.items():
                    if k != "dt":
                        agg[k] = agg.get(k, 0) + _num(v)
        return agg
    cur = _rates(window_total(cur_start, cur_end))
    base = _rates(window_total(base_start, base_end))
    ready = not missing and not unknown and not expired
    period = f"{cur_end}" if length == 1 else f"{cur_start} ~ {cur_end}"
    base_label = "前 7 天日均" if length == 1 else "前一周"
    base_note = "" if base_have in (7, None) else f"，只有 {base_have}/7 天"
    def per_period(total, have):  # baseline volume scaled to the report period, from the days that exist
        return total * length / have if have else None  # None or 0 days: unknown / no baseline, not "ISP's days"
    base_send = per_period(base["send"], base_have)
    # SES events: each window needs its partitions from the day before it starts (see _queries). If those are past
    # the retention margin, what is left is a few late events, not the window: no numbers for it (R12-03).
    ev_cur_ok, ev_base_ok = _prev_day(cur_start.isoformat()) >= oldest, _prev_day(base_start.isoformat()) >= oldest

    # anomalies
    anomalies = []
    if _flag(cur["bounce"], BOUNCE_T):
        anomalies.append(f"账号退信率 {_pct(cur['bounce'])} ≥ 告警阈值 {_pct(BOUNCE_T)}（SES 审查线 5%）")
    if _flag(cur["complaint"], COMPLAINT_T):
        anomalies.append(f"账号投诉率 {_pct(cur['complaint'], 3)} ≥ 告警阈值 {_pct(COMPLAINT_T, 3)}（SES 审查线 0.1%）")
    dim_rows = {}
    no_base = []  # values checked against the absolute lines only: the relative rule had no baseline (R13-01)
    for r in (r for r in vdm if not _num(r["by_day"])):
        c1, c0 = _rates(r, "1"), _rates(r, "0")
        dim_rows.setdefault(r["dim"], []).append((r["dim_value"] or "(unknown)", c1, c0))
        if c1["send"] < MIN_VOLUME * length:
            continue
        who = f"{DIM_LABEL.get(r['dim'], r['dim'])} {r['dim_value']}"
        h = base_have_dim.get(r["dim"])
        bl = base_label + ("" if h is None or h == 7 else f"，只有 {h}/7 天")  # say how thin the baseline is
        # A measured zero baseline (sends, no bounces) counts: 0 -> 2% is a rise. No baseline sends -> no comparison.
        if _flag(c1["bounce"], BOUNCE_T) or (c1["bounce"] is not None and c0["bounce"] is not None
                                             and c1["bounce"] >= 0.01 and c1["bounce"] >= 2 * c0["bounce"]):
            anomalies.append(f"{who}：退信率 {_pct(c1['bounce'])}（{bl} {_pct(c0['bounce'])}）")
        if _flag(c1["complaint"], COMPLAINT_T) or (c1["complaint"] is not None and c0["complaint"] is not None
                                                   and c1["complaint"] >= 0.0005
                                                   and c1["complaint"] >= 2 * c0["complaint"]):
            anomalies.append(f"{who}：投诉率 {_pct(c1['complaint'], 3)}（{bl} {_pct(c0['complaint'], 3)}）")
        # A rate the period has but the baseline has not (no baseline sends, or no deliveries to FBL ISPs): the
        # "2x the baseline" rule could not be applied. No rate in the period (e.g. no FBL ISP) is no rule at all.
        lacking = [n for k, n in (("bounce", "退信率"), ("complaint", "投诉率")) if c1[k] is not None and c0[k] is None]
        if lacking:  # name the rate: the other one may well have been compared, and even alerted (R14-01)
            no_base.append(f"{who} 的{'和'.join(lacking)}")

    parts = []
    # 1. headline
    for d, days_ in missing.items():
        parts.append(f'<p style="color:#b00">VDM 的 {E(DIM_LABEL[d])} 维度还没有 {"、".join(days_)} 的数据'
                     '（导出任务可能还没跑完或失败），相关数字不完整。</p>')
    if expired:
        parts.append(f'<p style="color:#b00">本期 {"、".join(expired)} 的数据已过保留期（RetentionDays = {RETENTION_DAYS} 天，'
                     '文件可能正在被删除），没有纳入统计，相关数字不完整。</p>')
    for d in unknown:
        parts.append(f'<p style="color:#b00">无法确认 VDM 的 {E(DIM_LABEL[d])} 维度导出了哪些天（列出 S3 文件失败），'
                     '相关数字可能不完整。</p>')
    # an incomplete period is not comparable with the baseline
    delta = None if base_send is None or not ready else _rate(cur["send"] - base_send, base_send)
    parts.append(
        f'<p style="font-size:15px"><b>{E(period)}（UTC）</b>发送 <b>{int(cur["send"]):,}</b> 封'
        f'（{base_label} {"–" if base_send is None else f"{int(base_send):,}"}{base_note}，'
        f'{"–" if delta is None else f"{delta * 100:+.0f}%"}），'
        f'送达率 <b>{_pct(cur["delivery"])}</b>，退信率 <b>{_pct(cur["bounce"])}</b>（{base_label} {_pct(base["bounce"])}），'
        f'投诉率 <b>{_pct(cur["complaint"], 3)}</b>（{base_label} {_pct(base["complaint"], 3)}）。</p>')
    # 2. anomalies
    if anomalies:
        body = "<ul>" + "".join(f'<li style="color:#b00">{E(a)}</li>' for a in anomalies) + "</ul>"
        if not ready:
            body += '<p style="color:#b80">数据不完整：缺的日期里可能还有没发现的异常。</p>'
    else:
        body = '<p style="color:#2a7">无异常。</p>' if ready else \
            '<p style="color:#b80">数据不完整，无法判断是否有异常（已有数据里没有发现）。</p>'
        if ready and no_base:
            body = '<p style="color:#2a7">无异常（有的值只检查了绝对阈值，见下）。</p>'
    if no_base:  # the relative rule (2x the baseline) needs a baseline rate (R12-04, R13-01)
        body += (f'<p style="color:#b80">没有可比的{base_label}数据，只检查了绝对阈值'
                 f'（「是基线的 2 倍以上」这条规则无法判断）：{E(_some(no_base))}。</p>')
    parts.append(_section("异常", "VDM 指标；规则见页脚", body))
    # 3. trend
    days = [(trend_start + dt.timedelta(days=i)).isoformat() for i in range(TREND_DAYS)]
    tr = [_rates(trend.get(d_, {})) if d_ in isp_days else None for d_ in days]
    spark = _table(["指标", f"最近 {TREND_DAYS} 天（左旧右新）"], [
        [E(n), f'<span style="font-family:monospace;font-size:15px">{_sparkline([t and t[k] for t in tr])}</span>']
        for n, k in (("发送量", "send"), ("退信率", "bounce"), ("投诉率", "complaint"), ("打开率（VDM 原始）", "open"))])
    max_send = max([t["send"] for t in tr if t] + [1])
    rows = [[E(d_), "已过保留期" if d_ < oldest else "未导出" if "isp" in known else "未知", "–", "–", "–"] if t is None else
            [E(d_), f"{int(t['send']):,} {_bar(t['send'] / max_send)}", _pct(t["delivery"]), _pct(t["bounce"]),
             _pct(t["complaint"], 3)] for d_, t in reversed(list(zip(days, tr)))]
    parts.append(_section(f"最近 {TREND_DAYS} 天趋势", "VDM 指标（全账号）",
                          spark + _table(["日期", "发送", "送达率", "退信率", "投诉率"], rows)))
    # 4. dimensions
    for dim in ("isp", "identity", "configuration-set"):
        items = sorted((x for x in dim_rows.get(dim, []) if x[1]["send"] > 0 or x[2]["send"] > 0),
                       key=lambda x: -x[1]["send"])[:10]
        if not items:
            continue
        have = base_have_dim[dim]
        bl = base_label + ("" if have is None or have == 7 else f"，只有 {have}/7 天")
        rows = [[E(v), f"{int(c1['send']):,}",
                 "–" if per_period(c0["send"], have) is None else f"{int(per_period(c0['send'], have)):,}",
                 _pct(c1["delivery"]),
                 f"{_pct(c1['bounce'])} / {_pct(c0['bounce'])}", f"{_pct(c1['complaint'], 3)} / {_pct(c0['complaint'], 3)}"]
                for v, c1, c0 in items]
        note = (f'<div style="font-size:11px;color:#b00">本期缺 {"、".join(missing[dim])} 的数据，表中数字不完整。</div>'
                if dim in missing else "") + \
               ('<div style="font-size:11px;color:#b00">无法确认这个维度的导出情况，表中数字可能不完整。</div>'
                if dim in unknown else "") + \
               ('<div style="font-size:11px;color:#b00">本期有日期已过保留期，表中数字不完整。</div>' if expired else "")
        parts.append(_section(f"按{DIM_LABEL[dim]} Top 10", "VDM 指标", note +
                              _table([DIM_LABEL[dim], "发送", bl, "送达率", f"退信率（本期 / {bl}）",
                                      f"投诉率（本期 / {bl}）"], rows)))
    # 5. bounce reasons
    b = res.get("bounces")
    errors = res.get("_errors", {})
    def samples(v):
        addrs = [a for a in (v or "").split(SEP) if a]
        return "<br>".join(E(_mask_address(a) if MASK_ADDRESSES else a) for a in addrs)  # one address per line
    body = _table(["类型", "子类型", "诊断码（地址已归并为 ***）", "收件人数", "示例收件人"],
                  [[E(r["bt"] or ""), E(r["bst"] or ""), E(r["code"] or ""), E(r["n"] or "0"), samples(r.get("samples"))]
                   for r in b], nowrap={0, 1, 3, 4}) if b else \
        (f"<p>{_failed_note(errors, 'bounces')}</p>" if b is None else
         "<p>本期没有退信事件。</p>" if ev_cur_ok else "<p>保留期内没有找到本期的退信事件。</p>")
    if b is not None and not ev_cur_ok:
        body = (f'<p style="color:#b80">本期开始前后的 SES 事件已过保留期（只读 {oldest} 起的分区），'
                '下面的退信原因不完整。</p>') + body
    parts.append(_section("退信原因 Top 5", "SES 事件（Firehose，仅覆盖接入的 configuration set）", body))
    # 6. engagement
    eng = {r["w"]: r for r in (res.get("engagement") or [])}
    def er(w, k):
        r = eng.get(w, {})
        return _rate(_num(r.get(k)), _num(r.get("delivered")))
    def ev(w, k):
        # Show whatever Open / Click events exist (also when collection was switched off later); with collection
        # off now and no events in the window, the zero means "not collected", not "nobody opened".
        r = eng.get(w, {})
        has_events = any(_num(r.get(x)) > 0 for x in ("opened_all", "opened_h", "clicked_h", "clicked_all"))
        if not (ev_cur_ok if w == "cur" else ev_base_ok):
            return "–"  # past the retention margin
        return "未采集" if not COLLECT_OPEN_CLICK and not has_events else _pct(er(w, k))
    if res.get("engagement") is None:
        rows = [["打开率 / 点击率（SES 事件）", _failed_note(errors, "engagement"), ""],
                ["打开率（VDM 原始）", _pct(cur["open"]), _pct(base["open"])]]
    else:
        rows = [["打开率（剔除疑似机器）", ev("cur", "opened_h"), ev("base", "opened_h")],
                ["打开率（事件原始）", ev("cur", "opened_all"), ev("base", "opened_all")],
                ["点击率（剔除疑似机器）", ev("cur", "clicked_h"), ev("base", "clicked_h")],
                ["打开率（VDM 原始）", _pct(cur["open"]), _pct(base["open"])]]
    parts.append(_section("互动", "SES 事件（按发送日期分组：当天发出、已送达的邮件，统计到发报时为止）+ VDM 指标",
                          _table(["指标", "本期", base_label], rows) +
                          ("" if ev_cur_ok and ev_base_ok else
                           f'<div style="font-size:11px;color:#b80">「–」：这段时间的 SES 事件已过保留期'
                           f'（只读 {oldest} 起的分区），剩下的邮件不能代表整段时间。</div>') +
                          '<div style="font-size:11px;color:#888">打开率偏高是常态：Apple Mail 隐私保护会预加载邮件图片，'
                          '安全网关也会扫描邮件。看趋势，不看绝对值。</div>'))
    # 7. links + footer
    if LINKS:
        parts.append(_section("自己查", "", "<ul>" + "".join(
            f'<li><a href="{E(l["url"], quote=True)}">{E(l["label"])}</a></li>' for l in LINKS) + "</ul>"))
    parts.append(
        '<hr><div style="font-size:11px;color:#888">全部按 UTC 日期统计。退信率 = 硬退信 / 发送；投诉率 = 投诉 / 可接收投诉反馈的送达'
        '（与 VDM 控制台一致）。VDM 不统计多收件人邮件和邮件模拟器流量；SES 事件只覆盖接入的 configuration set，两边的数字不必相等。'
        f'异常规则：退信率 ≥ {_pct(BOUNCE_T)} 或投诉率 ≥ {_pct(COMPLAINT_T, 3)}；单个 ISP / 身份 / configuration set '
        f'本期发送 ≥ {MIN_VOLUME * length} 封时，退信率 ≥ 1% 且是{base_label}的 2 倍以上，或投诉率 ≥ 0.05% 且是 2 倍以上。</div>')

    flag = "⚠ " if anomalies else ""
    kind = "周报" if length == 7 else "日报"
    subject = (f"{flag}[SES {kind}] {period} 发送 {int(cur['send']):,} · 退信 {_pct(cur['bounce'])} · "
               f"投诉 {_pct(cur['complaint'], 3)}" + ("" if ready else "（数据不完整）"))
    html_body = ('<div style="font-family:-apple-system,Segoe UI,Helvetica,Arial,sans-serif;color:#222;max-width:760px">'
                 + "".join(parts) + "</div>")
    text = (f"{period} (UTC) sends {int(cur['send'])}, delivery {_pct(cur['delivery'])}, bounce {_pct(cur['bounce'])}, "
            f"complaint {_pct(cur['complaint'], 3)}. Anomalies: {len(anomalies)}.\n"
            + (f"No baseline to compare with, absolute thresholds only: {_some(no_base)}.\n" if no_base else "")
            + ("" if ready else f"VDM data incomplete, missing: {json.dumps(missing)}"
               + (f", not verifiable: {', '.join(unknown)}" if unknown else "")
               + (f", past retention: {', '.join(expired)}" if expired else "") + ".\n") + "\n".join(anomalies))
    return subject, html_body, text, {"anomalies": len(anomalies), "vdm_ready": ready, "missing_days": missing_days,
                                      "missing": missing, "unknown_dims": unknown, "expired_days": expired}


SEND_RESERVE_SECONDS = 30  # what the report keeps for building and sending the mail after the queries


def handler(event, context):
    event = event or {}
    deadline = None if context is None else \
        time.time() + context.get_remaining_time_in_millis() / 1000 - SEND_RESERVE_SECONDS
    subject, html_body, text, meta = build_report(event.get("mode", "daily"), event.get("day"), deadline=deadline)
    resp = ses.send_email(
        FromEmailAddress=FROM, Destination={"ToAddresses": TO}, ConfigurationSetName=CONFIG_SET,
        Content={"Simple": {"Subject": {"Data": subject, "Charset": "UTF-8"},
                            "Body": {"Html": {"Data": html_body, "Charset": "UTF-8"},
                                     "Text": {"Data": text, "Charset": "UTF-8"}}}})
    meta["message_id"] = resp["MessageId"]
    print(json.dumps(meta))
    return meta
