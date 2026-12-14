"""Generate grafana/dashboards/*.json (Grafana + grafana-athena-datasource).

Same five tabs as the Quick dashboard (docs/design.md, 看板): one dashboard per tab, linked by the
`ses-monitor-tab` tag so the links bar works like tabs and keeps the time range and variables.
Dates are UTC days (dt partitions); the time picker selects days. Text and thresholds come from
scripts/quick_dashboard.py so both dashboards say the same thing.
"""
import json
import os
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent))
from quick_dashboard import (ABOUT_SECTIONS, BOUNCE, CAVEAT_LINES, COMPLAINT, DATA_TIMES, DETAIL_LIMIT,  # noqa: E402
                             GRAFANA_DATA_TIMES, GRAFANA_DETAIL_LIMIT, MOVER_DIMS,
                             SERIES, CRIT, GOOD, WARN)

ROOT = pathlib.Path(__file__).resolve().parent.parent
OUT = ROOT / "grafana" / "dashboards"
DS = {"type": "grafana-athena-datasource", "uid": "${DS}"}
RANGE = "dt BETWEEN $__rawTimeFrom('yyyy-MM-dd') AND $__rawTimeTo('yyyy-MM-dd')"
# Same address regex as src/daily_report.py (ADDRESS_SQL_REGEX) and scripts/gen_quick.py.
ADDRESS_SQL_REGEX = r'("(?:[^"\\]|\\.)*"|[^\s<>"(),;:@\[\]]+)@(\[[^\]]*\]|[A-Za-z0-9.-]+)'
# One bounce or complaint per feedback and recipient: Firehose delivers at least once, so duplicates happen.
BOUNCE_KEY = "concat(coalesce(bounce.feedbackid, mail.messageid), '|', r.emailaddress)"

def domain_of(expr):
    """Recipient domain: after the LAST @ (a quoted local part may contain @); '(invalid)' when there is none."""
    return f"coalesce(lower(regexp_extract({expr}, '@([^@]+)$', 1)), '(invalid)')"

YDAY = "$__rawTimeTo('yyyy-MM-dd')"
PREV = f"date_format(date_add('day', -1, date({YDAY})), '%Y-%m-%d')"
TAG = "ses-monitor"
# The links bar uses its own tag so an older single ses-monitor dashboard (tag ses-monitor) never shows up as a tab.
TAB_TAG = "ses-monitor-tab"


class Board:
    def __init__(self):
        self.panels, self._id = [], 0

    def add(self, kind, title, x, y, w, h, sql=None, unit=None, desc=None, thresholds=None, **extra):
        self._id += 1
        p = {"id": self._id, "type": kind, "title": title, "gridPos": {"x": x, "y": y, "w": w, "h": h},
             "fieldConfig": {"defaults": {}, "overrides": []}, "options": {}}
        if sql:
            p["datasource"] = DS
            p["targets"] = [target(s, chr(65 + i)) for i, s in enumerate([sql] if isinstance(sql, str) else sql)]
        if desc:
            p["description"] = desc
        if unit:
            p["fieldConfig"]["defaults"]["unit"] = unit
        if thresholds:
            p["fieldConfig"]["defaults"]["thresholds"] = {"mode": "absolute", "steps": thresholds}
        for k, v in extra.items():
            if k == "defaults":
                p["fieldConfig"]["defaults"].update(v)
            elif k == "overrides":
                p["fieldConfig"]["overrides"] = v
            else:
                p[k] = v
        self.panels.append(p)
        return p

    def text(self, x, y, w, h, content, title=""):
        return self.add("text", title, x, y, w, h, options={"mode": "markdown", "content": content})


def target(sql, ref="A"):
    return {"refId": ref, "datasource": DS, "rawSQL": sql.strip(), "format": 1,
            "connectionArgs": {"region": "__default", "catalog": "__default", "database": "__default",
                               "resultReuseEnabled": False}}


def steps(thresholds):
    lo, hi = thresholds
    return [{"color": GOOD, "value": None}, {"color": WARN, "value": lo}, {"color": CRIT, "value": hi}]


def names(mapping):
    return [{"matcher": {"id": "byName", "options": k}, "properties": [{"id": "displayName", "value": v}]}
            for k, v in mapping.items()]


def pct_cols(*fields):
    # byName matches the original field name; byRegexp matches the display name, which names() changes.
    return [{"matcher": {"id": "byName", "options": f}, "properties": [{"id": "unit", "value": "percentunit"}]}
            for f in fields]


def header(b, title, question, source):
    b.text(0, 0, 24, 3, f"## {title}\n**{question}**　{source}")


def stat_opts(graph="none", text_mode="value_and_name"):
    # Pick fields with only() (original names), not reduceOptions.fields: that regex matches display names,
    # which the displayName overrides change.
    return {"reduceOptions": {"calcs": ["lastNotNull"], "values": False}, "graphMode": graph, "textMode": text_mode,
            "colorMode": "value", "justifyMode": "center"}


# ---------------- SQL ----------------
DAILY = f"""
SELECT date_parse(dt, '%Y-%m-%d') AS time,
       sum(send_volume) AS sends,
       sum(permanent_bounce_volume) / nullif(sum(send_volume), 0) AS bounce_rate,
       sum(complaint_volume) / nullif(sum(delivery_complaint_volume), 0) AS complaint_rate
FROM vdm_metrics WHERE dim = 'isp' AND {RANGE}
GROUP BY dt ORDER BY dt"""

TOTALS = f"""
SELECT sum(send_volume) AS sends, sum(delivery_volume) AS delivered,
       sum(permanent_bounce_volume) / nullif(sum(send_volume), 0) AS bounce_rate,
       sum(complaint_volume) / nullif(sum(delivery_complaint_volume), 0) AS complaint_rate
FROM vdm_metrics WHERE dim = 'isp' AND {RANGE}"""

DAYS_OVER = f"""
WITH d AS (
  SELECT dt, sum(permanent_bounce_volume) / nullif(sum(send_volume), 0) AS br,
         sum(complaint_volume) / nullif(sum(delivery_complaint_volume), 0) AS cr
  FROM vdm_metrics WHERE dim = 'isp' AND {RANGE} GROUP BY dt)
SELECT count_if(br >= {BOUNCE[0]}) AS b_alarm, count_if(br >= {BOUNCE[1]}) AS b_review,
       count_if(cr >= {COMPLAINT[0]}) AS c_alarm, count_if(cr >= {COMPLAINT[1]}) AS c_review
FROM d"""

YESTERDAY = f"""
WITH d AS (
  SELECT dt, sum(send_volume) AS s, sum(delivery_volume) / nullif(sum(send_volume), 0) AS dr
  FROM vdm_metrics WHERE dim = 'isp' AND dt IN ({YDAY}, {PREV}) GROUP BY dt)
SELECT max(if(dt = {YDAY}, s)) AS sends,
       max(if(dt = {YDAY}, s)) / nullif(max(if(dt <> {YDAY}, s)), 0) - 1 AS sends_change,
       max(if(dt = {YDAY}, dr)) AS delivery_rate,
       max(if(dt = {YDAY}, dr)) - max(if(dt <> {YDAY}, dr)) AS delivery_change
FROM d"""


def movers_sql(dim):
    return f"""
WITH d AS (
  SELECT dim_value, dt, sum(permanent_bounce_volume) / nullif(sum(send_volume), 0) AS br
  FROM vdm_metrics WHERE dim = '{dim}' AND dt IN ({YDAY}, {PREV}) GROUP BY 1, 2)
SELECT dim_value AS name, max(if(dt <> {YDAY}, br)) AS before, max(if(dt = {YDAY}, br)) AS yesterday,
       max(if(dt = {YDAY}, br)) - max(if(dt <> {YDAY}, br)) AS change
FROM d GROUP BY 1 HAVING max(if(dt = {YDAY}, br)) IS NOT NULL
ORDER BY change DESC NULLS LAST LIMIT 3"""


BY_DIM = f"""
SELECT dim_value AS name, sum(send_volume) AS sends,
       sum(delivery_volume) / nullif(sum(send_volume), 0) AS delivery_rate,
       sum(permanent_bounce_volume) / nullif(sum(send_volume), 0) AS bounce_rate,
       sum(transient_bounce_volume) / nullif(sum(send_volume), 0) AS soft_bounce_rate,
       sum(complaint_volume) / nullif(sum(delivery_complaint_volume), 0) AS complaint_rate
FROM vdm_metrics WHERE dim = '$dim' AND {RANGE}
GROUP BY dim_value HAVING sum(send_volume) > 0 ORDER BY sends DESC LIMIT 50"""

BY_DIM_WEEK = f"""
SELECT date_trunc('week', date_parse(dt, '%Y-%m-%d')) AS time, dim_value AS metric,
       sum(permanent_bounce_volume) / nullif(sum(send_volume), 0) AS bounce_rate
FROM vdm_metrics WHERE dim = '$dim' AND {RANGE}
  AND dim_value IN (SELECT dim_value FROM vdm_metrics WHERE dim = '$dim' AND {RANGE}
                    GROUP BY dim_value HAVING sum(send_volume) > 0 ORDER BY sum(send_volume) DESC LIMIT 10)
GROUP BY 1, 2 ORDER BY 1"""

BOUNCES = "FROM ses_events CROSS JOIN UNNEST(bounce.bouncedrecipients) AS t(r) WHERE {RANGE} AND eventtype = 'Bounce'"
BOUNCES = BOUNCES.format(RANGE=RANGE)

BOUNCE_SUBTYPES = (f"SELECT bounce.bouncesubtype AS subtype, count(DISTINCT {BOUNCE_KEY}) AS recipients "
                   f"{BOUNCES} GROUP BY 1 ORDER BY 2 DESC")

BOUNCE_CODES = f"""
SELECT coalesce(substr(regexp_replace(r.diagnosticcode, '{ADDRESS_SQL_REGEX}', '***'), 1, 160), '(none)') AS pattern,
       bounce.bouncesubtype AS subtype, count(DISTINCT r.emailaddress) AS recipients,
       array_join(slice(array_sort(array_agg(DISTINCT r.emailaddress)), 1, 3), ', ') AS examples
{BOUNCES} GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 20"""

BOUNCE_DOMAINS = f"""
SELECT {domain_of("r.emailaddress")} AS domain, count(DISTINCT {BOUNCE_KEY}) AS recipients
{BOUNCES} GROUP BY 1 ORDER BY 2 DESC LIMIT 10"""

COMPLAINTS = f"""
SELECT coalesce(complaint.complaintfeedbacktype, '(not provided)') AS feedback_type,
       {domain_of("r.emailaddress")} AS domain,
       count(DISTINCT coalesce(complaint.feedbackid, mail.messageid)) AS complaints
FROM ses_events CROSS JOIN UNNEST(complaint.complainedrecipients) AS t(r)
WHERE {RANGE} AND eventtype = 'Complaint' GROUP BY 1, 2 ORDER BY 3 DESC LIMIT 20"""

# De-duplicate on (feedback, recipient) first, then project: display fields alone can be equal for two real bounces.
BOUNCE_DETAIL = f"""
SELECT bounced_at, recipient, subtype, diagnostic_code, configuration_set FROM (
  SELECT DISTINCT bounce.feedbackid, bounce."timestamp" AS bounced_at, r.emailaddress AS recipient,
         bounce.bouncesubtype AS subtype, r.diagnosticcode AS diagnostic_code,
         coalesce(element_at(mail.tags['ses:configuration-set'], 1), '(none)') AS configuration_set
  {BOUNCES})
ORDER BY bounced_at DESC LIMIT 500"""

ENGAGE_BASE = f"""
WITH d AS (
  -- one row per message: a message can have several Delivery events (one per recipient batch)
  SELECT mail.messageid AS id, min(substr(mail."timestamp", 1, 10)) AS send_day,
         min_by({domain_of("element_at(delivery.recipients, 1)")}, delivery."timestamp") AS domain
  FROM ses_events
  -- from the day before: Firehose names an object by its earliest record, so a 00:01 event can sit in the
  -- previous day's partition
  WHERE dt BETWEEN date_format(date_add('day', -1, date($__rawTimeFrom('yyyy-MM-dd'))), '%Y-%m-%d')
               AND date_format(date_add('day', 2, date($__rawTimeTo('yyyy-MM-dd'))), '%Y-%m-%d')
    AND substr(mail."timestamp", 1, 10) BETWEEN $__rawTimeFrom('yyyy-MM-dd') AND $__rawTimeTo('yyyy-MM-dd')
    AND eventtype = 'Delivery'
  GROUP BY mail.messageid),
ev AS (
  SELECT mail.messageid AS id,
         max(if(eventtype = 'Open', 1, 0)) AS o_raw,
         max(if(eventtype = 'Open' AND "open".isbotevent = 'Unlikely', 1, 0)) AS o_human,
         max(if(eventtype = 'Click', 1, 0)) AS k_raw,
         max(if(eventtype = 'Click' AND click.isbotevent = 'Unlikely', 1, 0)) AS k_human
  FROM ses_events WHERE dt >= date_format(date_add('day', -1, date($__rawTimeFrom('yyyy-MM-dd'))), '%Y-%m-%d')
    AND eventtype IN ('Open', 'Click') GROUP BY 1),
j AS (SELECT d.send_day, d.domain, coalesce(o_raw, 0) AS o_raw, coalesce(o_human, 0) AS o_human,
             coalesce(k_raw, 0) AS k_raw, coalesce(k_human, 0) AS k_human FROM d LEFT JOIN ev ON ev.id = d.id)"""

ENGAGE_TOTALS = ENGAGE_BASE + """
SELECT avg(o_human) AS open_rate_human, avg(k_human) AS click_rate_human,
       (sum(o_raw) - sum(o_human)) / nullif(cast(sum(o_raw) AS double), 0) AS bot_share FROM j"""

ENGAGE_DAILY = ENGAGE_BASE + """
SELECT date_parse(send_day, '%Y-%m-%d') AS time, avg(o_human) AS open_rate_human, avg(o_raw) AS open_rate_raw,
       avg(k_human) AS click_rate_human, avg(k_raw) AS click_rate_raw
FROM j GROUP BY send_day ORDER BY send_day"""

ENGAGE_DOMAIN = ENGAGE_BASE + """
SELECT domain, count(*) AS delivered, avg(o_human) AS open_rate_human, avg(o_raw) AS open_rate_raw,
       avg(k_human) AS click_rate_human
FROM j GROUP BY domain ORDER BY delivered DESC LIMIT 20"""


def only(*names_):
    return [{"id": "filterFieldsByName", "options": {"include": {"names": ["time", *names_]}}}]


def ref_lines(thresholds):
    return {"min": 0, "custom": {"thresholdsStyle": {"mode": "dashed"}, "axisSoftMax": thresholds[1] * 1.2},
            "thresholds": {"mode": "absolute", "steps": [
        {"color": "transparent", "value": None}, {"color": WARN, "value": thresholds[0]},
        {"color": CRIT, "value": thresholds[1]}]}}


# ---------------- tabs ----------------
def overview():
    b = Board()
    header(b, "SES 送达健康总览", "整体送达健康吗？要不要现在处理？", "数据：VDM 每日导出（全账号）· 日期为 UTC")
    b.add("stat", "所选期间发送 / 送达", 0, 3, 6, 6, TOTALS, options=stat_opts(), transformations=only("sends", "delivered"),
          defaults={"color": {"mode": "fixed", "fixedColor": SERIES[0]}},
          overrides=names({"sends": "发送", "delivered": "送达"}))
    b.add("stat", "超线天数（所选期间）", 0, 9, 6, 13, DAYS_OVER, options={**stat_opts(), "orientation": "horizontal"},
          defaults={"color": {"mode": "thresholds"}},
          overrides=names({"b_alarm": f"退信率 ≥ 告警线 {BOUNCE[0]:.0%}", "b_review": f"退信率 ≥ 审查线 {BOUNCE[1]:.0%}",
                           "c_alarm": f"投诉率 ≥ 告警线 {COMPLAINT[0]:.2%}", "c_review": f"投诉率 ≥ 审查线 {COMPLAINT[1]:.1%}"})
          + [{"matcher": {"id": "byName", "options": f}, "properties": [{"id": "thresholds", "value": {
              "mode": "absolute", "steps": [{"color": GOOD, "value": None}, {"color": c, "value": 1}]}}]}
             for f, c in (("b_alarm", WARN), ("c_alarm", WARN), ("b_review", CRIT), ("c_review", CRIT))])
    b.add("stat", "发送量 · 昨天", 6, 3, 5, 6, YESTERDAY, options=stat_opts(), transformations=only("sends", "sends_change"),
          desc="时间范围的最后一天，与前一天比", defaults={"noValue": "—"},
          overrides=names({"sends": "发送", "sends_change": "与前一天比"})
          + [{"matcher": {"id": "byName", "options": "sends_change"}, "properties": [{"id": "unit", "value": "percentunit"}]}])
    b.add("stat", "送达率 · 昨天", 11, 3, 5, 6, YESTERDAY, options=stat_opts(), transformations=only("delivery_rate", "delivery_change"),
          unit="percentunit", desc="与前一天比，单位是百分点", defaults={"noValue": "—"},
          overrides=names({"delivery_rate": "送达率", "delivery_change": "与前一天比"}))
    for x, title, field, th, line_ in ((16, "退信率 · 所选期间", "bounce_rate", BOUNCE, f"{BOUNCE[1]:.0%}"),
                                       (20, "投诉率 · 所选期间", "complaint_rate", COMPLAINT, f"{COMPLAINT[1]:.1%}")):
        mx = th[1] * 2
        b.add("gauge", title, x, 3, 4, 6, TOTALS, unit="percentunit", thresholds=steps(th),
              desc=f"表盘中点 = SES 审查线 {line_}",
              options={"reduceOptions": {"calcs": ["lastNotNull"], "values": False}, "showThresholdMarkers": True},
              transformations=only(field), defaults={"min": 0, "max": mx, "decimals": 3})
    b.add("timeseries", "每日发送量", 6, 9, 18, 6, DAILY, transformations=only("sends"),
          defaults={"custom": {"drawStyle": "bars", "fillOpacity": 80}, "color": {"mode": "fixed", "fixedColor": SERIES[0]}},
          options={"legend": {"showLegend": False}})
    b.add("timeseries", "每日退信率", 6, 15, 9, 7, DAILY, unit="percentunit", transformations=only("bounce_rate"),
          desc=f"硬退信 / 发送。虚线：告警 {BOUNCE[0]:.0%}（黄）、SES 审查线 {BOUNCE[1]:.0%}（红）",
          defaults=ref_lines(BOUNCE), options={"legend": {"showLegend": False}})
    b.add("timeseries", "每日投诉率", 15, 15, 9, 7, DAILY, unit="percentunit", transformations=only("complaint_rate"),
          desc=f"投诉 / 可反馈的送达。虚线：告警 {COMPLAINT[0]:.2%}（黄）、SES 审查线 {COMPLAINT[1]:.1%}（红）",
          defaults=ref_lines(COMPLAINT), options={"legend": {"showLegend": False}})
    return b


def by_dimension():
    b = Board()
    header(b, "分维度定位", "问题出在哪个 ISP、发件身份或 configuration set？",
           "数据：VDM 每日导出（全账号）· 上方 dim 变量选择排名表和周表的维度")
    for i, (key, name) in enumerate(MOVER_DIMS):
        b.add("table", f"{name}：退信率上升最多（昨天比前一天）", i * 8, 3, 8, 6, movers_sql(key),
              defaults={"custom": {"minWidth": 70}},
              overrides=names({"name": name, "before": "前一天", "yesterday": "昨天", "change": "变化"})
              + pct_cols("before", "yesterday", "change"))
    b.add("table", "排名（按发送量）", 0, 9, 24, 10, BY_DIM,
          overrides=names({"name": "$dim", "sends": "发送量", "delivery_rate": "送达率", "bounce_rate": "退信率",
                           "soft_bounce_rate": "软退信率", "complaint_rate": "投诉率"})
          + pct_cols("delivery_rate", "bounce_rate", "soft_bounce_rate", "complaint_rate") + [
              {"matcher": {"id": "byName", "options": "sends"}, "properties": [
                  {"id": "custom.cellOptions", "value": {"type": "gauge", "mode": "basic"}},
                  {"id": "color", "value": {"mode": "fixed", "fixedColor": SERIES[0]}}]},
              *[{"matcher": {"id": "byName", "options": f}, "properties": [
                  {"id": "custom.cellOptions", "value": {"type": "color-text"}},
                  {"id": "thresholds", "value": {"mode": "absolute", "steps": steps(th)}}]}
                for f, th in (("bounce_rate", BOUNCE), ("complaint_rate", COMPLAINT))]])
    b.add("status-history", "每周退信率（发送量前 10）", 0, 19, 24, 10, BY_DIM_WEEK, unit="percentunit",
          thresholds=steps(BOUNCE), transformations=[{"id": "prepareTimeSeries", "options": {"format": "multi"}}],
          desc="颜色：绿 = 低于告警线，黄 = 告警线到审查线之间，红 = 超过 SES 审查线；周从周一开始（UTC）",
          options={"showValue": "always", "legend": {"showLegend": False}},
          defaults={"displayName": "${__field.labels.metric}"})
    return b


def issues():
    b = Board()
    header(b, "退信与投诉", "为什么退信、影响了谁？什么时候发生的看「总览」。",
           "数据：SES 事件（Firehose，仅接入的 configuration set）")
    b.add("piechart", "退信子类型", 0, 3, 8, 10, BOUNCE_SUBTYPES,
          options={"pieType": "donut", "reduceOptions": {"values": True, "calcs": ["lastNotNull"]},
                   "legend": {"displayMode": "table", "placement": "right", "values": ["value", "percent"]}})
    b.add("table", "诊断码模式（地址归并为 ***，附示例收件人）", 8, 3, 16, 10, BOUNCE_CODES,
          overrides=names({"pattern": "诊断码", "subtype": "子类型", "recipients": "收件人数", "examples": "示例收件人"}))
    b.add("bargauge", "退信收件域名 Top 10", 0, 13, 12, 9, BOUNCE_DOMAINS,
          options={"orientation": "horizontal", "displayMode": "basic", "showUnfilled": True,
                   "reduceOptions": {"values": True, "calcs": ["lastNotNull"]}},
          defaults={"color": {"mode": "fixed", "fixedColor": SERIES[1]}, "min": 0})
    b.add("table", "投诉：反馈类型 × 收件域名", 12, 13, 12, 9, COMPLAINTS,
          overrides=names({"feedback_type": "反馈类型", "domain": "收件域名", "complaints": "投诉数"}))
    b.add("table", "退信明细（每个收件人一行，最近 500 条）", 0, 22, 24, 10, BOUNCE_DETAIL,
          overrides=names({"bounced_at": "时间（UTC）", "recipient": "收件人", "subtype": "子类型",
                           "diagnostic_code": "诊断码原文", "configuration_set": "configuration set"}))
    return b


def engagement():
    b = Board()
    header(b, "互动", "收件人有没有在看？", "数据：SES 事件（仅接入的 configuration set）· 按发送日期")
    for i, (field, title, color) in enumerate((("open_rate_human", "打开率（剔除疑似机器）", SERIES[0]),
                                               ("click_rate_human", "点击率（剔除疑似机器）", SERIES[2]),
                                               ("bot_share", "未检测到真人打开的邮件占比", SERIES[1]))):
        desc = ("被打开的邮件里，没有一次真人打开（isBotEvent = Unlikely）的比例；没有分类的打开也算在内。"
                if field == "bot_share" else None)
        b.add("stat", title, i * 8, 3, 8, 5, ENGAGE_TOTALS, unit="percentunit", desc=desc,
              options=stat_opts(text_mode="value"), transformations=only(field),
              defaults={"color": {"mode": "fixed", "fixedColor": color}, "decimals": 1})
    dashed = {"id": "custom.lineStyle", "value": {"fill": "dash", "dash": [6, 4]}}
    for x, kind, title in ((0, "open", "打开率：剔除疑似机器 vs 原始"), (12, "click", "点击率：剔除疑似机器 vs 原始")):
        b.add("timeseries", title, x, 8, 12, 8, ENGAGE_DAILY, unit="percentunit",
              transformations=only(f"{kind}_rate_human", f"{kind}_rate_raw"), desc="虚线是同一批邮件不剔除的原始值",
              overrides=names({f"{kind}_rate_human": "剔除疑似机器", f"{kind}_rate_raw": "原始（含机器）"}) + [
                  {"matcher": {"id": "byName", "options": f"{kind}_rate_raw"}, "properties": [dashed]}],
              options={"legend": {"displayMode": "list", "placement": "top"}})
    b.add("table", "按收件域名", 0, 16, 15, 10, ENGAGE_DOMAIN,
          overrides=names({"domain": "收件域名", "delivered": "送达数", "open_rate_human": "打开率（剔除机器）",
                           "open_rate_raw": "打开率（原始）", "click_rate_human": "点击率（剔除机器）"})
          + pct_cols("open_rate_human", "open_rate_raw", "click_rate_human"))
    b.text(15, 16, 9, 10, "**这些数字怎么看**\n\n" + "\n".join(f"- {line}" for line in CAVEAT_LINES))
    return b


def about():
    b = Board()
    header(b, "说明", "这些数字怎么来的？", "ses-monitor · 设计文档 docs/design.md")
    pos = [(0, 3, 8, 12), (8, 3, 8, 12), (16, 3, 8, 12), (0, 15, 12, 8), (12, 15, 12, 8)]
    for (x, y, w, h), (_, heading, lines) in zip(pos, ABOUT_SECTIONS):
        swap = {DETAIL_LIMIT: GRAFANA_DETAIL_LIMIT, DATA_TIMES: GRAFANA_DATA_TIMES}  # Quick-only wording
        lines = [swap.get(line, line) for line in lines]
        b.text(x, y, w, h, f"### {heading}\n\n" + "\n".join(f"- {line}" for line in lines))
    return b


TABS = [("01-overview", "总览", overview), ("02-by-dimension", "分维度", by_dimension),
        ("03-issues", "退信与投诉", issues), ("04-engagement", "互动", engagement), ("05-about", "说明", about)]


def dashboard(slug, i, name, board):
    variables = [{"name": "DS", "label": "Athena data source", "type": "datasource",
                  "query": "grafana-athena-datasource"}]
    if slug == "02-by-dimension":
        variables.append({"name": "dim", "label": "维度", "type": "custom", "query": "isp,identity,configuration-set",
                          "current": {"text": "isp", "value": "isp"},
                          "options": [{"text": v, "value": v, "selected": v == "isp"}
                                      for v in ("isp", "identity", "configuration-set")]})
    return {
        "title": f"ses-monitor {i} · {name}",
        "uid": f"ses-monitor-{slug[3:]}",
        "tags": [TAG, TAB_TAG],
        "timezone": "utc",
        "time": {"from": "now-28d/d", "to": "now-1d/d"},
        "refresh": "",
        "schemaVersion": 39,
        "editable": True,
        "graphTooltip": 1,
        "links": [{"type": "dashboards", "tags": [TAB_TAG], "asDropdown": False, "keepTime": True,
                   "includeVars": True, "title": "ses-monitor"}],
        "templating": {"list": variables},
        "panels": board.panels,
        "description": "Data: VDM daily exports (all mail, simulator excluded) and SES events via Firehose "
                       "(configured configuration sets only). Days are UTC.",
    }


def build_all():
    return {slug: dashboard(slug, i, name, fn()) for i, (slug, name, fn) in enumerate(TABS, 1)}


# File names this script wrote in the past and no longer writes. Only these are ever deleted: a user's own
# dashboard may carry the ses-monitor-tab tag to join the navigation bar, so the tag does not mean "ours".
RETIRED = ()


def write_dashboards(out_dir):
    """Build everything first, then replace only this script's files (a failed build changes nothing)."""
    out_dir = pathlib.Path(out_dir)
    out_dir.mkdir(parents=True, exist_ok=True)
    built = {f"{slug}.json": json.dumps(d, ensure_ascii=False, indent=2) + "\n" for slug, d in build_all().items()}
    for name, text in built.items():
        tmp = out_dir / f".{name}.tmp"
        tmp.write_text(text, encoding="utf-8")
        os.replace(tmp, out_dir / name)
    for name in RETIRED:
        if name not in built:
            (out_dir / name).unlink(missing_ok=True)
    return [out_dir / n for n in built]


if __name__ == "__main__":
    for out in write_dashboards(OUT):
        print(out.relative_to(ROOT), out.stat().st_size, "bytes")
