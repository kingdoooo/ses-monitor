"""Quick Sight dashboard definition and theme for ses-monitor (docs/design.md, 看板).

Five sheets, one question each; a metric with a given grouping appears on one sheet only.
Layouts are explicit 36-column grids: every row is filled, nothing overlaps (tests/test_dashboards.py).
"""

# ---------------- look ----------------
# Categorical order from the dataviz reference palette (dark steps), validated on the tile color #131C2E.
SERIES = ["#338CED", "#E76624", "#00A888", "#D28E05", "#E24D8B", "#0AAC23", "#9887EF", "#EB6263"]
ACCENT, ACCENT2 = SERIES[0], SERIES[1]
GOOD, WARN, CRIT = "#0AAC23", "#FBB315", "#DC3C3D"  # status colors: thresholds only, never series
TEXT, TEXT2 = "#E6E9EF", "#9AA4B5"
PAGE_BG, TILE_BG, BANNER_BG, RAIL_BG = "#0B1220", "#131C2E", "#16233A", "#1A2A45"

BOUNCE = (0.04, 0.05)          # alarm (base stack default), SES review
COMPLAINT = (0.0008, 0.001)

THEME = {
    "DataColorPalette": {"Colors": SERIES, "MinMaxGradient": ["#1B2A44", ACCENT], "EmptyFillColor": "#1E293B"},
    "UIColorPalette": {
        "PrimaryBackground": PAGE_BG, "SecondaryBackground": TILE_BG,
        "PrimaryForeground": TEXT, "SecondaryForeground": TEXT2,
        "Accent": ACCENT, "AccentForeground": "#FFFFFF",
        "Danger": CRIT, "DangerForeground": "#FFFFFF",
        "Warning": WARN, "WarningForeground": PAGE_BG,
        "Success": GOOD, "SuccessForeground": "#FFFFFF",
        "Dimension": ACCENT, "DimensionForeground": "#FFFFFF",
        "Measure": ACCENT2, "MeasureForeground": "#FFFFFF"},
    "Sheet": {"Tile": {"Border": {"Show": False}},
              "TileLayout": {"Gutter": {"Show": True}, "Margin": {"Show": True}}},
}

# Dataset-level calculated fields. Chinese names so legends, tooltips and table headers read naturally.
SENDS, DELIV_RATE, BOUNCE_RATE, SOFT_RATE, COMPL_RATE = "sends", "送达率", "退信率", "软退信率", "投诉率"
OPEN_H, OPEN_R, CLICK_H, CLICK_R, BOT_SHARE = "打开率（剔除疑似机器）", "打开率（原始）", "点击率（剔除疑似机器）", "点击率（原始）", "未检测到真人打开的邮件占比"
BOUNCE_STATUS, COMPL_STATUS = "bounce_status", "complaint_status"
YDAY_BR, PREV_BR, DELTA_BR = "昨天退信率", "前一天退信率", "退信率变化"
DAYS = {"b_alarm": "退信率超告警线天数", "b_review": "退信率超审查线天数",
        "c_alarm": "投诉率超告警线天数", "c_review": "投诉率超审查线天数"}
def _day_rate(days_ago):
    on = f"{{day}} = addDateTime(-{days_ago}, 'DD', truncDate('DD', now()))"
    return f"sumIf({{hard_bounces}}, {on}) / sumIf({{sends}}, {on})"


CALCS = [
    ("vdm", DELIV_RATE, "sum({delivered}) / sum({sends})"),
    ("vdm", BOUNCE_RATE, "sum({hard_bounces}) / sum({sends})"),
    ("vdm", SOFT_RATE, "sum({soft_bounces}) / sum({sends})"),
    ("vdm", COMPL_RATE, "sum({complaints}) / sum({delivered_fbl})"),
    # day_*_rate are per (day, dim) in the dataset SQL, so each day counts once under the dim = isp filter
    ("vdm", DAYS["b_alarm"], f"distinct_countIf({{day}}, {{day_bounce_rate}} >= {BOUNCE[0]})"),
    ("vdm", DAYS["b_review"], f"distinct_countIf({{day}}, {{day_bounce_rate}} >= {BOUNCE[1]})"),
    ("vdm", DAYS["c_alarm"], f"distinct_countIf({{day}}, {{day_complaint_rate}} >= {COMPLAINT[0]})"),
    ("vdm", DAYS["c_review"], f"distinct_countIf({{day}}, {{day_complaint_rate}} >= {COMPLAINT[1]})"),
    # 1 = under the alarm line, 2 = alarm..review, 3 = at or over the SES review line. Conditional formatting
    # accepts one comparison per rule (no AND), so rules compare these with "=".
    # 0 = no rate (nothing sent / no feedback loop): no icon.
    ("vdm", BOUNCE_STATUS, f"ifelse(isNull({{{BOUNCE_RATE}}}), 0, {{{BOUNCE_RATE}}} >= {BOUNCE[1]}, 3, "
                           f"{{{BOUNCE_RATE}}} >= {BOUNCE[0]}, 2, 1)"),
    ("vdm", COMPL_STATUS, f"ifelse(isNull({{{COMPL_RATE}}}), 0, {{{COMPL_RATE}}} >= {COMPLAINT[1]}, 3, "
                          f"{{{COMPL_RATE}}} >= {COMPLAINT[0]}, 2, 1)"),
    ("vdm", YDAY_BR, _day_rate(1)),
    ("vdm", PREV_BR, _day_rate(2)),
    ("vdm", DELTA_BR, f"{{{YDAY_BR}}} - {{{PREV_BR}}}"),
    ("engagement", OPEN_H, "sum({opened_human}) / sum({delivered})"),
    ("engagement", OPEN_R, "sum({opened_raw}) / sum({delivered})"),
    ("engagement", CLICK_H, "sum({clicked_human}) / sum({delivered})"),
    ("engagement", CLICK_R, "sum({clicked_raw}) / sum({delivered})"),
    ("engagement", BOT_SHARE, "(sum({opened_raw}) - sum({opened_human})) / sum({opened_raw})"),
]
DATASET_KEYS = ["vdm", "issues", "engagement"]


# ---------------- field helpers ----------------
def col(ds, name):
    return {"DataSetIdentifier": ds, "ColumnName": name}


def pct(dp=2):
    return {"FormatConfiguration": {"PercentageDisplayFormatConfiguration": {
        "DecimalPlacesConfiguration": {"DecimalPlaces": dp}}}}


def d_date(fid, ds, gran="DAY", name="day", fmt="MM/DD"):
    return {"DateDimensionField": {"FieldId": fid, "Column": col(ds, name), "DateGranularity": gran,
                                   "FormatConfiguration": {"DateTimeFormat": fmt}}}


def asc(field):
    return [{"FieldSort": {"FieldId": next(iter(field.values()))["FieldId"], "Direction": "ASC"}}]


def d_cat(fid, ds, name):
    return {"CategoricalDimensionField": {"FieldId": fid, "Column": col(ds, name)}}


def m_sum(fid, ds, name):
    return {"NumericalMeasureField": {"FieldId": fid, "Column": col(ds, name),
                                      "AggregationFunction": {"SimpleNumericalAggregation": "SUM"}}}


def m_calc(fid, ds, name, dp=2, percent=True):
    f = {"NumericalMeasureField": {"FieldId": fid, "Column": col(ds, name)}}
    if percent:
        f["NumericalMeasureField"]["FormatConfiguration"] = pct(dp)
    return f


def m_count(fid, ds, name, distinct=False):
    return {"CategoricalMeasureField": {"FieldId": fid, "Column": col(ds, name),
                                        "AggregationFunction": "DISTINCT_COUNT" if distinct else "COUNT"}}


def label(text):
    return {"Visibility": "VISIBLE", "FormatText": {"PlainText": text}}


HIDDEN = {"Visibility": "HIDDEN"}
LEGEND = {"Visibility": "VISIBLE", "Position": "TOP", "Title": HIDDEN}


def _titled(kind, vid, title, subtitle, body):
    v = {"VisualId": vid, "Title": label(title), **body}
    if subtitle:
        v["Subtitle"] = label(subtitle)
    return {kind: v}


STATUS = [(1, GOOD, "CIRCLE"), (2, WARN, "TRIANGLE"), (3, CRIT, "SQUARE")]


def status_rules(fid, status_field):
    """Icon per status (see BOUNCE_STATUS): mutually exclusive single comparisons."""
    return [{"Cell": {"FieldId": fid, "TextFormat": {"Icon": {"CustomCondition": {
        "Expression": f"{{{status_field}}} = {n}", "IconOptions": {"Icon": icon}, "Color": c}}}}}
        for n, c, icon in STATUS]


# ---------------- visual builders ----------------
def kpi(vid, title, value, trend=None, subtitle=None, comparison="PERCENT_DIFFERENCE", sparkline=True):
    wells = {"Values": [value]}
    if not trend:
        # Quick: without TrendGroups / TargetValues only the primary value font size may be set.
        opts = {"PrimaryValueFontConfiguration": {"FontSize": {"Relative": "EXTRA_LARGE"}}}
    else:
        opts = {"PrimaryValueDisplayType": "ACTUAL",
                "VisualLayoutOptions": {"StandardLayout": {"Type": "VERTICAL"}}}
        wells["TrendGroups"] = [trend]
        opts.update({"Comparison": {"ComparisonMethod": comparison}, "TrendArrows": {"Visibility": "VISIBLE"},
                     "SecondaryValue": {"Visibility": "VISIBLE"}})
        if sparkline:
            opts["Sparkline"] = {"Visibility": "VISIBLE", "Type": "AREA", "Color": ACCENT}
    return _titled("KPIVisual", vid, title, subtitle,
                   {"ChartConfiguration": {"FieldWells": wells, "KPIOptions": opts}})


def gauge(vid, title, value, status_field, thresholds, subtitle):
    hi = thresholds[1]
    arc = [(f"{{{status_field}}} = {n}", c) for n, c, _ in STATUS]
    return _titled("GaugeChartVisual", vid, title, subtitle, {
        "ChartConfiguration": {
            "FieldWells": {"Values": [value]},
            "GaugeChartOptions": {"PrimaryValueDisplayType": "ACTUAL",
                                  "ArcAxis": {"Range": {"Min": 0, "Max": hi * 2}},
                                  "Arc": {"ArcThickness": "LARGE"}}},
        "ConditionalFormatting": {"ConditionalFormattingOptions": [
            {"Arc": {"ForegroundColor": {"Solid": {"Expression": x, "Color": c}}}} for x, c in arc]}})


def line(vid, title, x, values, subtitle=None, ref_lines=(), dashed=(), legend=False, max_label=False):
    cfg = {"FieldWells": {"LineChartAggregatedFieldWells": {"Category": [x], "Values": values}},
           "Type": "LINE", "SortConfiguration": {"CategorySort": asc(x)},
           "XAxisLabelOptions": HIDDEN, "PrimaryYAxisLabelOptions": HIDDEN,
           "Legend": LEGEND if legend else HIDDEN}
    if ref_lines:
        cfg["ReferenceLines"] = [{
            "Status": "ENABLED",
            "DataConfiguration": {"StaticConfiguration": {"Value": v}, "AxisBinding": "PRIMARY_YAXIS"},
            "LabelConfiguration": {"CustomLabelConfiguration": {"CustomLabel": text}, "FontColor": color,
                                   "HorizontalPosition": "RIGHT", "VerticalPosition": "ABOVE"},
            "StyleConfiguration": {"Pattern": "DASHED", "Color": color}} for v, text, color in ref_lines]
    if dashed:
        cfg["Series"] = [{"FieldSeriesItem": {"FieldId": fid, "AxisBinding": "PRIMARY_YAXIS", "Settings": {
            "LineStyleSettings": {"LineStyle": "DASHED"}}}} for fid in dashed]
    if max_label:
        cfg["DataLabels"] = {"Visibility": "VISIBLE", "DataLabelTypes": [{"MaximumLabelType": {"Visibility": "VISIBLE"}}]}
    return _titled("LineChartVisual", vid, title, subtitle, {"ChartConfiguration": cfg})


def bar(vid, title, category, value, orientation, subtitle=None, limit=None, actions=None):
    cfg = {"FieldWells": {"BarChartAggregatedFieldWells": {"Category": [category], "Values": [value]}},
           "Orientation": orientation, "Legend": HIDDEN,
           "CategoryLabelOptions": HIDDEN, "ValueLabelOptions": HIDDEN}
    if not limit:
        cfg["SortConfiguration"] = {"CategorySort": asc(category)}
    else:
        vfid = next(iter(value.values()))["FieldId"]
        cfg["SortConfiguration"] = {"CategorySort": [{"FieldSort": {"FieldId": vfid, "Direction": "DESC"}}],
                                    "CategoryItemsLimit": {"ItemsLimit": limit, "OtherCategories": "EXCLUDE"}}
        cfg["DataLabels"] = {"Visibility": "VISIBLE"}
    v = _titled("BarChartVisual", vid, title, subtitle, {"ChartConfiguration": cfg})
    if actions:
        v["BarChartVisual"]["Actions"] = actions
    return v


def table(vid, title, group_by, values, sort_fid, labels, subtitle=None, bars=(), formatting=(), actions=None,
          widths=None):
    cfg = {"FieldWells": {"TableAggregatedFieldWells": {"GroupBy": group_by, "Values": values}},
           "SortConfiguration": {"RowSort": [{"FieldSort": {"FieldId": sort_fid, "Direction": "DESC"}}]},
           "FieldOptions": {"SelectedFieldOptions": [
               {"FieldId": f, "CustomLabel": t, **({"Width": widths[f]} if widths and f in widths else {})}
               for f, t in labels.items()]},
           "TableOptions": {"HeaderStyle": {"BackgroundColor": BANNER_BG,
                                            "FontConfiguration": {"FontColor": TEXT}}}}
    if bars:
        cfg["TableInlineVisualizations"] = [{"DataBars": {"FieldId": f, "PositiveColor": ACCENT}} for f in bars]
    v = _titled("TableVisual", vid, title, subtitle, {"ChartConfiguration": cfg})
    if formatting:
        v["TableVisual"]["ConditionalFormatting"] = {"ConditionalFormattingOptions": list(formatting)}
    if actions:
        v["TableVisual"]["Actions"] = actions
    return v


def pivot(vid, title, rows, columns, value, field, cap, subtitle=None, row_label=None):
    fid = next(iter(value.values()))["FieldId"]
    rid = next(iter(rows[0].values()))["FieldId"]
    return _titled("PivotTableVisual", vid, title, subtitle, {
        "ChartConfiguration": {
            "FieldWells": {"PivotTableAggregatedFieldWells": {"Rows": rows, "Columns": columns, "Values": [value]}},
            "TableOptions": {"SingleMetricVisibility": "HIDDEN", "ColumnNamesVisibility": "HIDDEN",
                             "ColumnHeaderStyle": {"BackgroundColor": BANNER_BG}, "DefaultCellWidth": "110px"},
            "FieldOptions": {"SelectedFieldOptions": [{"FieldId": rid, "CustomLabel": row_label or "维度值"}]}},
        "ConditionalFormatting": {"ConditionalFormattingOptions": [{"Cell": {"FieldId": fid, "TextFormat": {
            "BackgroundColor": {"Gradient": {"Expression": "{" + field + "}", "Color": {"Stops": [
                {"GradientOffset": 0, "DataValue": 0, "Color": "#1B2A44"},
                {"GradientOffset": 100, "DataValue": cap, "Color": ACCENT2}]}}}}}}]}})


def donut(vid, title, category, value, subtitle=None, limit=5):
    vfid = next(iter(value.values()))["FieldId"]
    return _titled("PieChartVisual", vid, title, subtitle, {"ChartConfiguration": {
        "FieldWells": {"PieChartAggregatedFieldWells": {"Category": [category], "Values": [value]}},
        "SortConfiguration": {"CategorySort": [{"FieldSort": {"FieldId": vfid, "Direction": "DESC"}}],
                              "CategoryItemsLimit": {"ItemsLimit": limit, "OtherCategories": "INCLUDE"}},
        "DonutOptions": {"ArcOptions": {"ArcThickness": "MEDIUM"}, "DonutCenterOptions": {"LabelVisibility": "VISIBLE"}},
        "CategoryLabelOptions": HIDDEN, "ValueLabelOptions": HIDDEN,
        "Legend": {"Visibility": "VISIBLE", "Position": "RIGHT", "Title": HIDDEN},
        "DataLabels": {"Visibility": "VISIBLE", "LabelContent": "PERCENT", "Position": "OUTSIDE"}}})


def insight(vid, title, ds, computations, narrative):
    return {"InsightVisual": {"VisualId": vid, "Title": label(title), "DataSetIdentifier": ds,
                              "InsightConfiguration": {"Computations": computations,
                                                       "CustomNarrative": {"Narrative": narrative}}}}


def total(cid, value):
    return {"TotalAggregation": {"ComputationId": cid, "Name": cid, "Value": value}}


def filter_action(aid, name, fields, targets):
    return [{"CustomActionId": aid, "Name": name, "Status": "ENABLED", "Trigger": "DATA_POINT_CLICK",
             "ActionOperations": [{"FilterOperation": {
                 "SelectedFieldsConfiguration": {"SelectedFields": fields},
                 "TargetVisualsConfiguration": {"SameSheetTargetVisualConfiguration": {"TargetVisuals": targets}}}}]}]


# ---------------- text ----------------
def _esc(s):
    return s.replace("&", "&amp;").replace("<", "&lt;").replace(">", "&gt;")


def big(s, size="16px", color=TEXT):
    return f'<inline font-size="{size}" color="{color}">{_esc(s)}</inline>'


def banner(title, question, source):
    return ("<text-box>"
            f'<block align="left">{big(title, "28px")}</block>'
            f'<block align="left">{big(question, "15px", TEXT2)}</block>'
            f'<block align="left">{big(source, "12px", TEXT2)}</block>'
            "</text-box>")


def text_box(heading, lines):
    body = "".join(f"<li>{_esc(line_)}</li>" for line_ in lines)
    return f'<text-box><block align="left">{big(heading, "18px")}</block><ul>{body}</ul></text-box>'


def expr(e, size="28px", color=TEXT):
    return f'<inline font-size="{size}" color="{color}"><expression>{e}</expression></inline>'


# ---------------- sheets ----------------
S1, S2, S3, S4, S5 = "overview", "by-dimension", "issues", "engagement", "about"


def _layout(items):
    """items: (element_id, element_type, column, row, column_span, row_span, background_or_None)."""
    elements = []
    for eid, etype, c, r, w, h, bg in items:
        e = {"ElementId": eid, "ElementType": etype, "ColumnIndex": c, "RowIndex": r, "ColumnSpan": w, "RowSpan": h}
        if bg:
            e["BackgroundStyle"] = {"Visibility": "VISIBLE", "Color": bg}
        elements.append(e)
    return [{"Configuration": {"GridLayout": {
        "Elements": elements, "CanvasSizeOptions": {"ScreenCanvasSizeOptions": {"ResizeOption": "RESPONSIVE"}}}}}]


def _date_control(sheet):
    # The date filter spans all sheets, so each sheet shows a cross-sheet control on the same filter.
    return {"CrossSheet": {"FilterControlId": f"ctl-date-{sheet}", "SourceFilterId": "f-date"}}


def sheet_overview():
    v = "vdm"
    day = lambda fid: d_date(fid, v)  # noqa: E731
    rail_sum = (
        "<narrative>"
        f"<block>{big('所选期间', '13px', TEXT2)}</block>"
        f"<block>共发送 {expr('Sends.totalAggregate.formattedValue')} 封</block>"
        f"<block>送达 {expr('Delivered.totalAggregate.formattedValue', '22px')} 封</block>"
        f"<block>{big('VDM 全账号数据，不含邮箱模拟器。' + REFRESH_NOTE, '12px', TEXT2)}</block>"
        "</narrative>")
    rail_days = (
        "<narrative>"
        f"<block>{big('超线天数（所选期间）', '13px', TEXT2)}</block>"
        f"<block>退信率 ≥ 告警线 {BOUNCE[0]:.0%}：{expr('BounceAlarm.totalAggregate.formattedValue', '22px', WARN)} 天</block>"
        f"<block>退信率 ≥ SES 审查线 {BOUNCE[1]:.0%}：{expr('BounceReview.totalAggregate.formattedValue', '22px', CRIT)} 天</block>"
        f"<block>投诉率 ≥ 告警线 {COMPLAINT[0]:.2%}：{expr('ComplaintAlarm.totalAggregate.formattedValue', '22px', WARN)} 天</block>"
        f"<block>投诉率 ≥ SES 审查线 {COMPLAINT[1]:.1%}：{expr('ComplaintReview.totalAggregate.formattedValue', '22px', CRIT)} 天</block>"
        "</narrative>")
    visuals = [
        insight("ins-ov-sum", "概况", v, [total("Sends", m_sum("ins-ov-s", v, "sends")),
                                         total("Delivered", m_sum("ins-ov-d", v, "delivered"))], rail_sum),
        insight("ins-ov-days", "离 SES 审查线有多远", v, [
            total("BounceAlarm", m_calc("ins-ov-ba", v, DAYS["b_alarm"], percent=False)),
            total("BounceReview", m_calc("ins-ov-br", v, DAYS["b_review"], percent=False)),
            total("ComplaintAlarm", m_calc("ins-ov-ca", v, DAYS["c_alarm"], percent=False)),
            total("ComplaintReview", m_calc("ins-ov-cr", v, DAYS["c_review"], percent=False))], rail_days),
        kpi("k-sends", "发送量 · 昨天", m_sum("k-sends-v", v, "sends"), day("k-sends-t"),
            "与前一天比", sparkline=False),
        kpi("k-deliv", "送达率 · 昨天", m_calc("k-deliv-v", v, DELIV_RATE), day("k-deliv-t"),
            "与前一天比（百分点）", comparison="DIFFERENCE"),
        gauge("g-bounce", "退信率 · 所选期间", m_calc("g-bounce-v", v, BOUNCE_RATE), BOUNCE_STATUS, BOUNCE,
              f"弧线中点 = SES 审查线 {BOUNCE[1]:.0%}"),
        gauge("g-compl", "投诉率 · 所选期间", m_calc("g-compl-v", v, COMPL_RATE, 3), COMPL_STATUS, COMPLAINT,
              f"弧线中点 = SES 审查线 {COMPLAINT[1]:.1%}"),
        bar("c-sends", "每日发送量", day("c-sends-d"), m_sum("c-sends-v", v, "sends"), "VERTICAL"),
        line("l-bounce", "每日退信率", day("l-bounce-d"), [m_calc("l-bounce-v", v, BOUNCE_RATE)],
             "硬退信 / 发送", max_label=True,
             ref_lines=[(BOUNCE[1], f"SES 审查线 {BOUNCE[1]:.0%}", CRIT), (BOUNCE[0], f"告警 {BOUNCE[0]:.0%}", WARN)]),
        line("l-compl", "每日投诉率", day("l-compl-d"), [m_calc("l-compl-v", v, COMPL_RATE, 3)],
             "投诉 / 可反馈的送达", max_label=True,
             ref_lines=[(COMPLAINT[1], f"SES 审查线 {COMPLAINT[1]:.1%}", CRIT),
                        (COMPLAINT[0], f"告警 {COMPLAINT[0]:.2%}", WARN)]),
    ]
    layout = [
        ("tb-ov", "TEXT_BOX", 0, 0, 24, 2, BANNER_BG), (f"ctl-date-{S1}", "FILTER_CONTROL", 24, 0, 12, 2, BANNER_BG),
        ("ins-ov-sum", "VISUAL", 0, 2, 12, 6, RAIL_BG), ("ins-ov-days", "VISUAL", 0, 8, 12, 7, RAIL_BG),
        ("k-sends", "VISUAL", 12, 2, 6, 4, None), ("k-deliv", "VISUAL", 18, 2, 6, 4, None),
        ("g-bounce", "VISUAL", 24, 2, 6, 4, None), ("g-compl", "VISUAL", 30, 2, 6, 4, None),
        ("c-sends", "VISUAL", 12, 6, 24, 4, None),
        ("l-bounce", "VISUAL", 12, 10, 12, 5, None), ("l-compl", "VISUAL", 24, 10, 12, 5, None),
    ]
    text = [{"SheetTextBoxId": "tb-ov", "Content": banner(
        "SES 送达健康总览", "整体送达健康吗？要不要现在处理？", "数据：VDM 每日导出（全账号）· 日期为 UTC")}]
    return {"SheetId": S1, "Name": "总览", "Visuals": visuals, "TextBoxes": text,
            "FilterControls": [_date_control(S1)], "Layouts": _layout(layout)}


MOVER_DIMS = [("isp", "ISP"), ("identity", "发件身份"), ("configuration-set", "configuration set")]


def sheet_by_dimension():
    v = "vdm"
    visuals = []
    for key, name in MOVER_DIMS:
        vid = f"t-mv-{key}"
        visuals.append(table(
            vid, f"{name}：退信率上升最多（昨天比前一天，日期范围要包含这两天）", [d_cat(f"{vid}-g", v, "dim_value")],
            [m_calc(f"{vid}-p", v, PREV_BR), m_calc(f"{vid}-y", v, YDAY_BR), m_calc(f"{vid}-d", v, DELTA_BR)],
            f"{vid}-d", {f"{vid}-g": name, f"{vid}-p": "前一天", f"{vid}-y": "昨天", f"{vid}-d": "变化"},
            widths={f"{vid}-g": "220px", f"{vid}-p": "110px", f"{vid}-y": "110px", f"{vid}-d": "110px"}))
    labels = {"t-dim-g": "维度值", "t-dim-s": "发送量", "t-dim-d": "送达率", "t-dim-b": "退信率",
              "t-dim-sb": "软退信率", "t-dim-c": "投诉率"}
    visuals.append(table(
        "t-dim", "排名（按发送量）", [d_cat("t-dim-g", v, "dim_value")],
        [m_sum("t-dim-s", v, "sends"), m_calc("t-dim-d", v, DELIV_RATE), m_calc("t-dim-b", v, BOUNCE_RATE),
         m_calc("t-dim-sb", v, SOFT_RATE), m_calc("t-dim-c", v, COMPL_RATE, 3)],
        "t-dim-s", labels, "● 低于告警线　▲ 告警线到审查线之间　■ 超过 SES 审查线", bars=["t-dim-s"],
        widths={"t-dim-g": "320px", "t-dim-s": "260px", "t-dim-d": "200px", "t-dim-b": "200px",
                "t-dim-sb": "200px", "t-dim-c": "200px"},
        formatting=status_rules("t-dim-b", BOUNCE_STATUS) + status_rules("t-dim-c", COMPL_STATUS)))
    visuals.append(pivot("pv-dim", "每周退信率（发送量前 10）", [d_cat("pv-dim-r", v, "dim_value")],
                         [d_date("pv-dim-w", v, "WEEK")], m_calc("pv-dim-v", v, BOUNCE_RATE), BOUNCE_RATE, BOUNCE[1],
                         f"颜色越深越接近 SES 审查线 {BOUNCE[1]:.0%}；列是每周的第一天（UTC，周日开始）"))
    layout = [
        ("tb-dim", "TEXT_BOX", 0, 0, 20, 3, BANNER_BG), ("pc-dim", "PARAMETER_CONTROL", 20, 0, 8, 3, BANNER_BG),
        (f"ctl-date-{S2}", "FILTER_CONTROL", 28, 0, 8, 3, BANNER_BG),
        ("t-mv-isp", "VISUAL", 0, 3, 12, 5, None), ("t-mv-identity", "VISUAL", 12, 3, 12, 5, None),
        ("t-mv-configuration-set", "VISUAL", 24, 3, 12, 5, None),
        ("t-dim", "VISUAL", 0, 8, 36, 8, None),
        ("pv-dim", "VISUAL", 0, 16, 36, 8, None),
    ]
    text = [{"SheetTextBoxId": "tb-dim", "Content": banner(
        "分维度定位", "问题出在哪个 ISP、发件身份或 configuration set？", "数据：VDM 每日导出（全账号）· 右侧选择排名表和周表的维度")}]
    controls = [{"List": {
        "ParameterControlId": "pc-dim", "Title": "维度", "SourceParameterName": "dim", "Type": "SINGLE_SELECT",
        "SelectableValues": {"Values": [k for k, _ in MOVER_DIMS]},
        "DisplayOptions": {"SearchOptions": {"Visibility": "HIDDEN"}, "SelectAllOptions": {"Visibility": "HIDDEN"}}}}]
    return {"SheetId": S2, "Name": "分维度", "Visuals": visuals, "TextBoxes": text, "ParameterControls": controls,
            "FilterControls": [_date_control(S2)], "Layouts": _layout(layout)}


def sheet_issues():
    i = "issues"
    detail = "t-detail"
    visuals = [
        donut("p-sub", "退信子类型", d_cat("p-sub-c", i, "bounce_subtype"), m_count("p-sub-v", i, "message_id"),
              "中间是退信收件人总数"),
        table("t-code", "诊断码模式（点一行筛选下方明细）",
              [d_cat("t-code-g", i, "diagnostic_pattern"), d_cat("t-code-s", i, "bounce_subtype")],
              [m_count("t-code-v", i, "recipient", distinct=True)], "t-code-v",
              {"t-code-g": "诊断码（前 200 字，地址归并为 ***）", "t-code-s": "子类型", "t-code-v": "收件人数"},
              widths={"t-code-g": "760px", "t-code-s": "200px", "t-code-v": "140px"},
              actions=filter_action("a-code", "筛选明细", ["t-code-g", "t-code-s"], [detail])),
        bar("b-dom", "退信收件域名 Top 10（点一下筛选明细）", d_cat("b-dom-c", i, "recipient_domain"),
            m_count("b-dom-v", i, "message_id"), "HORIZONTAL", limit=10,
            actions=filter_action("a-dom", "筛选明细", ["b-dom-c"], [detail])),
        table("t-cmp", "投诉：反馈类型 × 收件域名",
              [d_cat("t-cmp-f", i, "feedback_type"), d_cat("t-cmp-d", i, "recipient_domain")],
              [m_count("t-cmp-v", i, "message_id")], "t-cmp-v",
              {"t-cmp-f": "反馈类型", "t-cmp-d": "收件域名", "t-cmp-v": "投诉收件人数"},
              widths={"t-cmp-f": "260px", "t-cmp-d": "420px", "t-cmp-v": "140px"}),
        table(detail, "退信明细（每个收件人一行）",
              [d_date("t-detail-d", i, fmt="YYYY-MM-DD"), d_cat("t-detail-r", i, "recipient"), d_cat("t-detail-s", i, "bounce_subtype"),
               d_cat("t-detail-c", i, "diagnostic_code"), d_cat("t-detail-cs", i, "configuration_set")],
              [m_count("t-detail-n", i, "message_id")], "t-detail-n",
              {"t-detail-d": "日期", "t-detail-r": "收件人", "t-detail-s": "子类型", "t-detail-c": "诊断码原文（前 200 字，全文用保存查询 03）",
               "t-detail-cs": "configuration set", "t-detail-n": "次数"},
              widths={"t-detail-d": "130px", "t-detail-r": "300px", "t-detail-s": "160px", "t-detail-c": "900px",
                      "t-detail-cs": "220px", "t-detail-n": "90px"}),
    ]
    layout = [
        ("tb-iss", "TEXT_BOX", 0, 0, 28, 2, BANNER_BG), (f"ctl-date-{S3}", "FILTER_CONTROL", 28, 0, 8, 2, BANNER_BG),
        ("p-sub", "VISUAL", 0, 2, 12, 7, None), ("t-code", "VISUAL", 12, 2, 24, 7, None),
        ("b-dom", "VISUAL", 0, 9, 18, 6, None), ("t-cmp", "VISUAL", 18, 9, 18, 6, None),
        (detail, "VISUAL", 0, 15, 36, 8, None),
    ]
    text = [{"SheetTextBoxId": "tb-iss", "Content": banner(
        "退信与投诉", "为什么退信、影响了谁？什么时候发生的看「总览」。",
        "数据：SES 事件（Firehose，仅接入的 configuration set）· 最近 EventsLookbackDays 天明细（最多 90 天）")}]
    return {"SheetId": S3, "Name": "退信与投诉", "Visuals": visuals, "TextBoxes": text,
            "FilterControls": [_date_control(S3)], "Layouts": _layout(layout)}


CAVEAT_LINES = [
    "SES 用 1×1 透明图片记录打开：图片被下载就算一次，测的是图片被加载，不是有人看了。",
    "偏高：Apple Mail 隐私保护会在后台预加载图片，邮件一到就算打开；企业安全网关会预扫描邮件和链接。",
    "偏低：有的客户端默认不加载图片；纯文本邮件没有跟踪图片。",
    "「剔除疑似机器」用 SES 事件里的 isBotEvent = Unlikely；虚线是同一批邮件不剔除的原始值。",
    "看趋势和收件域名之间的相对差异，不看绝对值。点击率比打开率可靠，但也会被安全网关的链接扫描抬高。"]
CAVEAT = text_box("这些数字怎么看", CAVEAT_LINES)


def sheet_engagement():
    e = "engagement"
    day = lambda fid: d_date(fid, e)  # noqa: E731
    visuals = [
        kpi("k-open", "打开率（剔除疑似机器）", m_calc("k-open-v", e, OPEN_H)),
        kpi("k-click", "点击率（剔除疑似机器）", m_calc("k-click-v", e, CLICK_H)),
        kpi("k-bot", BOT_SHARE, m_calc("k-bot-v", e, BOT_SHARE),
            subtitle="被打开的邮件里，没有一次真人打开（isBotEvent = Unlikely）的比例；没有分类的打开也算在内"),
        line("l-open", "打开率：剔除疑似机器 vs 原始", day("l-open-d"),
             [m_calc("l-open-h", e, OPEN_H), m_calc("l-open-r", e, OPEN_R)], "按发送日期", dashed=["l-open-r"],
             legend=True),
        line("l-click", "点击率：剔除疑似机器 vs 原始", day("l-click-d"),
             [m_calc("l-click-h", e, CLICK_H), m_calc("l-click-r", e, CLICK_R)], "按发送日期", dashed=["l-click-r"],
             legend=True),
        table("t-eng", "按收件域名", [d_cat("t-eng-g", e, "recipient_domain")],
              [m_sum("t-eng-n", e, "delivered"), m_calc("t-eng-h", e, OPEN_H), m_calc("t-eng-r", e, OPEN_R),
               m_calc("t-eng-k", e, CLICK_H)], "t-eng-n",
              {"t-eng-g": "收件域名", "t-eng-n": "送达数", "t-eng-h": "打开率（剔除机器）", "t-eng-r": "打开率（原始）",
               "t-eng-k": "点击率（剔除机器）"}, bars=["t-eng-n"],
              widths={"t-eng-g": "300px", "t-eng-n": "220px", "t-eng-h": "180px", "t-eng-r": "160px",
                      "t-eng-k": "180px"}),
    ]
    layout = [
        ("tb-eng", "TEXT_BOX", 0, 0, 28, 2, BANNER_BG), (f"ctl-date-{S4}", "FILTER_CONTROL", 28, 0, 8, 2, BANNER_BG),
        ("k-open", "VISUAL", 0, 2, 12, 4, None), ("k-click", "VISUAL", 12, 2, 12, 4, None),
        ("k-bot", "VISUAL", 24, 2, 12, 4, None),
        ("l-open", "VISUAL", 0, 6, 18, 6, None), ("l-click", "VISUAL", 18, 6, 18, 6, None),
        ("t-eng", "VISUAL", 0, 12, 24, 8, None), ("tb-caveat", "TEXT_BOX", 24, 12, 12, 8, RAIL_BG),
    ]
    text = [{"SheetTextBoxId": "tb-eng", "Content": banner(
        "互动", "收件人有没有在看？", "数据：SES 事件（仅接入的 configuration set）· 按发送日期")},
        {"SheetTextBoxId": "tb-caveat", "Content": CAVEAT}]
    return {"SheetId": S4, "Name": "互动", "Visuals": visuals, "TextBoxes": text,
            "FilterControls": [_date_control(S4)], "Layouts": _layout(layout)}


# Lines that differ between Quick and Grafana: gen_grafana.py swaps each for its GRAFANA_ counterpart.
REFRESH_NOTE = ("SPICE 模式按 quick 栈参数 RefreshTimeUtc 每天刷新一次（默认 UTC 01:30）。当天的数据要靠 06:20 的补导补齐时"
                "（导出告警），只要补导成功的时间晚于最近一次刷新，就要在 Quick 里手动刷新数据集；把 RefreshTimeUtc 设在补导"
                "完成之后（例如 07:30）可以避免。直连（DIRECT_QUERY）模式不受影响。")
DATA_TIMES = "日期全部是 UTC。数据每天 UTC 00:20 导出、06:20 补导。" + REFRESH_NOTE
GRAFANA_DATA_TIMES = "日期全部是 UTC。数据每天 UTC 00:20 导出、06:20 补导；Grafana 直接查 Athena，导出完成就能看到。"
DETAIL_LIMIT = "退信明细只取最近 EventsLookbackDays 天（最多 90 天，quick 栈参数）；更早的逐封记录去 Athena 查。"
GRAFANA_DETAIL_LIMIT = "退信明细面板显示所选时间范围内最近 500 条；更多、更早的逐封记录去 Athena 查。"
ABOUT_SECTIONS = [
    ("tb-ab-who", "谁看哪一页", [
        "运营 / 营销：「总览」看健康度和趋势，「互动」看打开和点击。",
        "研发 / 运维：「分维度」定位是哪个 ISP、发件身份或 configuration set，「退信与投诉」看原因和收件人。",
        "从「总览」发现异常 → 到「分维度」找是谁 → 到「退信与投诉」看为什么。"]),
    ("tb-ab-src", "数据从哪来", [
        "VDM 每日导出：全账号、所有邮件（不含邮箱模拟器），按 ISP / 发件身份 / configuration set 汇总。总览和分维度用它。",
        "SES 事件（Firehose）：只覆盖接入了 configuration set 的邮件，有逐封明细。退信与投诉、互动用它。",
        "两边覆盖范围不同，数字对不上是正常的。",
        DATA_TIMES]),
    ("tb-ab-metrics", "指标口径", [
        "送达率 = 送达 / 发送；退信率 = 硬退信 / 发送；软退信率 = 软退信 / 发送。",
        "投诉率 = 投诉 / 可反馈的送达（只有提供反馈环的邮箱计入分母）。",
        "打开率、点击率 = 打开（或点击）过的邮件数 / 送达数，按发送日期归属（当天发出、已送达的邮件）。",
        f"告警线：退信 {BOUNCE[0]:.0%}、投诉 {COMPLAINT[0]:.2%}（base 栈默认值）；SES 审查线：退信 {BOUNCE[1]:.0%}、投诉 {COMPLAINT[1]:.1%}。"]),
    ("tb-ab-limits", "看板的限制", [
        "看板上的告警线固定画默认值；base 栈改了告警阈值时，看板不会跟着变。",
        DETAIL_LIMIT,
        "VDM 的打开 / 点击含机器预取，所以「互动」只用 SES 事件。"]),
    ("tb-ab-debug", "排障入口", [
        "Athena 保存的查询（workgroup 与 base 栈同名）：03 退信明细、04 投诉明细、05 一封邮件的全部事件、06 一个收件人的全部事件。",
        "运维手册：quick/runbook-zh.md（常见退信原因和处理建议）。",
        "每日日报邮件里有同样的异常判断（超阈值或超过自身前 7 天均值 2 倍）。"]),
]


def sheet_about():
    text = [{"SheetTextBoxId": "tb-ab", "Content": banner(
        "说明", "这些数字怎么来的？", "ses-monitor · 设计文档 docs/design.md")}]
    text += [{"SheetTextBoxId": k, "Content": text_box(h, lines)} for k, h, lines in ABOUT_SECTIONS]
    layout = [
        ("tb-ab", "TEXT_BOX", 0, 0, 36, 2, BANNER_BG),
        ("tb-ab-who", "TEXT_BOX", 0, 2, 12, 4, RAIL_BG), ("tb-ab-src", "TEXT_BOX", 12, 2, 12, 4, RAIL_BG),
        ("tb-ab-metrics", "TEXT_BOX", 24, 2, 12, 4, RAIL_BG),
        ("tb-ab-limits", "TEXT_BOX", 0, 6, 18, 3, RAIL_BG), ("tb-ab-debug", "TEXT_BOX", 18, 6, 18, 3, RAIL_BG),
    ]
    return {"SheetId": S5, "Name": "说明", "TextBoxes": text, "Layouts": _layout(layout)}


# ---------------- filters ----------------
def _category_filter(fid, ds, column, values):
    return {"CategoryFilter": {"FilterId": fid, "Column": col(ds, column), "Configuration": {
        "FilterListConfiguration": {"MatchOperator": "CONTAINS", "CategoryValues": values}}}}


def _scoped(gid, sheet, vids, flt):
    return {"FilterGroupId": gid, "CrossDataset": "SINGLE_DATASET", "Status": "ENABLED",
            "ScopeConfiguration": {"SelectedSheets": {"SheetVisualScopingConfigurations": [
                {"SheetId": sheet, "Scope": "SELECTED_VISUALS", "VisualIds": vids}]}},
            "Filters": [flt]}


def filter_groups(sheets):
    vids = {s["SheetId"]: [next(iter(v.values()))["VisualId"] for v in s.get("Visuals", [])] for s in sheets}
    groups = [{
        "FilterGroupId": "fg-date", "CrossDataset": "ALL_DATASETS", "Status": "ENABLED",
        "ScopeConfiguration": {"AllSheets": {}},
        "Filters": [{"TimeRangeFilter": {
            "FilterId": "f-date", "Column": col("vdm", "day"), "NullOption": "NON_NULLS_ONLY",
            "TimeGranularity": "DAY", "IncludeMinimum": True, "IncludeMaximum": False,
            "RangeMinimumValue": {"RollingDate": {"Expression": "addDateTime(-28, 'DD', truncDate('DD', now()))"}},
            "RangeMaximumValue": {"RollingDate": {"Expression": "truncDate('DD', now())"}},
            "DefaultFilterControlConfiguration": {
                "Title": "日期范围（UTC）",
                "ControlOptions": {"DefaultDateTimePickerOptions": {"Type": "DATE_RANGE"}}}}}]},
        # VDM rows repeat per dimension; the overview reads the ISP rows (they cover all mail).
        _scoped("fg-isp-overview", S1, vids[S1], _category_filter("f-isp-overview", "vdm", "dim", ["isp"])),
        _scoped("fg-dim", S2, ["t-dim", "pv-dim"], {"CategoryFilter": {
            "FilterId": "f-dim", "Column": col("vdm", "dim"), "Configuration": {"CustomFilterConfiguration": {
                "MatchOperator": "EQUALS", "ParameterName": "dim", "NullOption": "NON_NULLS_ONLY"}}}}),
        _scoped("fg-dim-top", S2, ["pv-dim"], {"TopBottomFilter": {
            "FilterId": "f-dim-top", "Column": col("vdm", "dim_value"), "Limit": 10,
            "AggregationSortConfigurations": [{"Column": col("vdm", "sends"), "SortDirection": "DESC",
                                               "AggregationFunction": {"NumericalAggregationFunction": {"SimpleNumericalAggregation": "SUM"}}}]}}),
        *[_scoped(f"fg-mv-{key}", S2, [f"t-mv-{key}"], _category_filter(f"f-mv-{key}", "vdm", "dim", [key]))
          for key, _ in MOVER_DIMS],
        # VDM lists every ISP it knows; rows with no sends only add noise to the rankings.
        _scoped("fg-has-sends", S2, vids[S2], {"NumericRangeFilter": {
            "FilterId": "f-has-sends", "Column": col("vdm", "sends"), "IncludeMinimum": False,
            "RangeMinimum": {"StaticValue": 0}, "NullOption": "NON_NULLS_ONLY"}}),
        _scoped("fg-bounce", S3, ["p-sub", "t-code", "b-dom", "t-detail"],
                _category_filter("f-bounce", "issues", "kind", ["Bounce"])),
        _scoped("fg-complaint", S3, ["t-cmp"], _category_filter("f-complaint", "issues", "kind", ["Complaint"])),
    ]
    return groups


def definition(dataset_arn):
    """dataset_arn(key) -> the DataSetArn value (an intrinsic in the template, a string for API validation)."""
    sheets = [sheet_overview(), sheet_by_dimension(), sheet_issues(), sheet_engagement(), sheet_about()]
    return {
        "DataSetIdentifierDeclarations": [{"Identifier": k, "DataSetArn": dataset_arn(k)} for k in DATASET_KEYS],
        "CalculatedFields": [{"DataSetIdentifier": ds, "Name": n, "Expression": e} for ds, n, e in CALCS],
        "ParameterDeclarations": [{"StringParameterDeclaration": {
            "ParameterValueType": "SINGLE_VALUED", "Name": "dim", "DefaultValues": {"StaticValues": ["isp"]}}}],
        "FilterGroups": filter_groups(sheets),
        "Sheets": sheets,
    }
