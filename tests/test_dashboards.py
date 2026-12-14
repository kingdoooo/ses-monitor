"""Structure checks for the generated Quick and Grafana dashboards (docs/design.md, 看板)."""
import importlib.util
import json
import pathlib

import pytest

ROOT = pathlib.Path(__file__).resolve().parent.parent


def _load(name):
    spec = importlib.util.spec_from_file_location(name, ROOT / "scripts" / f"{name}.py")
    mod = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(mod)
    return mod


gen_quick = _load("gen_quick")
gen_grafana = _load("gen_grafana")

SHEET_NAMES = ["总览", "分维度", "退信与投诉", "互动", "说明"]


# ---------------- Quick ----------------
@pytest.fixture(scope="module")
def definition():
    return gen_quick.definition()


def _visuals(sheet):
    return [next(iter(v.values())) for v in sheet.get("Visuals", [])]


def _measures(node):
    """Yield (dataset, column) for every measure field under node."""
    if isinstance(node, dict):
        for key in ("NumericalMeasureField", "CategoricalMeasureField"):
            if key in node:
                c = node[key]["Column"]
                yield c["DataSetIdentifier"], c["ColumnName"]
        for v in node.values():
            yield from _measures(v)
    elif isinstance(node, list):
        for v in node:
            yield from _measures(v)


def test_quick_has_five_named_sheets(definition):
    assert [s["Name"] for s in definition["Sheets"]] == SHEET_NAMES


def _dims(node):
    """Yield (column, granularity) for every dimension field under node (actions excluded)."""
    if isinstance(node, dict):
        for key in ("DateDimensionField", "CategoricalDimensionField"):
            if key in node:
                yield node[key]["Column"]["ColumnName"], node[key].get("DateGranularity")
        for k, v in node.items():
            if k != "Actions":
                yield from _dims(v)
    elif isinstance(node, list):
        for v in node:
            yield from _dims(v)


def test_quick_no_metric_grouping_on_two_sheets(definition):
    """The same measure broken down the same way must not appear on two tabs (a breakdown is not a repeat)."""
    seen = {}
    for sheet in definition["Sheets"]:
        for v in _visuals(sheet):
            dims = frozenset(_dims(v))
            for m in set(_measures(v)):
                key = (m, dims)
                assert seen.get(key, sheet["Name"]) == sheet["Name"], f"{key} is on {seen[key]} and {sheet['Name']}"
                seen[key] = sheet["Name"]


def test_quick_layout_matches_elements(definition):
    for sheet in definition["Sheets"]:
        ids = {v["VisualId"] for v in _visuals(sheet)}
        ids |= {t["SheetTextBoxId"] for t in sheet.get("TextBoxes", [])}
        ids |= {next(iter(c.values()))["FilterControlId"] for c in sheet.get("FilterControls", [])}
        ids |= {next(iter(c.values()))["ParameterControlId"] for c in sheet.get("ParameterControls", [])}
        elements = sheet["Layouts"][0]["Configuration"]["GridLayout"]["Elements"]
        assert sorted(e["ElementId"] for e in elements) == sorted(ids), sheet["Name"]


def test_quick_grid_rows_are_full_and_do_not_overlap(definition):
    for sheet in definition["Sheets"]:
        elements = sheet["Layouts"][0]["Configuration"]["GridLayout"]["Elements"]
        cells = {}
        for e in elements:
            for r in range(e["RowIndex"], e["RowIndex"] + e["RowSpan"]):
                for c in range(e["ColumnIndex"], e["ColumnIndex"] + e["ColumnSpan"]):
                    assert c < 36, f"{sheet['Name']}: {e['ElementId']} past column 36"
                    assert (r, c) not in cells, f"{sheet['Name']}: {e['ElementId']} overlaps {cells[(r, c)]}"
                    cells[(r, c)] = e["ElementId"]
        rows = {r for r, _ in cells}
        for r in range(max(rows) + 1):
            filled = sum(1 for c in range(36) if (r, c) in cells)
            assert filled == 36, f"{sheet['Name']}: row {r} has {filled}/36 columns"


def test_quick_filter_scopes_reference_existing_visuals(definition):
    ids = {s["SheetId"]: {v["VisualId"] for v in _visuals(s)} for s in definition["Sheets"]}
    for fg in definition["FilterGroups"]:
        scope = fg["ScopeConfiguration"]
        for sc in scope.get("SelectedSheets", {}).get("SheetVisualScopingConfigurations", []):
            for vid in sc.get("VisualIds", []):
                assert vid in ids[sc["SheetId"]], f"{fg['FilterGroupId']}: {vid} not on {sc['SheetId']}"


def test_quick_calculated_fields_are_used(definition):
    used = {m for s in definition["Sheets"] for m in _measures(s.get("Visuals", []))}
    text = json.dumps(definition, ensure_ascii=False)
    for cf in definition["CalculatedFields"]:
        key = (cf["DataSetIdentifier"], cf["Name"])
        assert key in used or "{" + cf["Name"] + "}" in text, f"unused calculated field {key}"


def test_quick_template_has_theme():
    res = gen_quick.template()["Resources"]
    assert res["Theme"]["Type"] == "AWS::QuickSight::Theme"
    assert res["Dashboard"]["Properties"]["ThemeArn"] == {"Fn::GetAtt": ["Theme", "Arn"]}


# ---------------- Grafana ----------------
@pytest.fixture(scope="module")
def grafana():
    return gen_grafana.build_all()


def test_grafana_one_dashboard_per_tab(grafana):
    assert [d["title"].split(" · ", 1)[1] for d in grafana.values()] == SHEET_NAMES
    assert len({d["uid"] for d in grafana.values()}) == 5


def test_grafana_dashboards_link_each_other(grafana):
    for d in grafana.values():
        links = [l for l in d["links"] if l["type"] == "dashboards"]
        # links select by a tag only the five tabs carry, never the old single dashboard's "ses-monitor" tag
        assert links and links[0]["tags"] == ["ses-monitor-tab"] and "ses-monitor-tab" in d["tags"]
        assert links[0]["keepTime"] and links[0]["includeVars"] and not links[0]["asDropdown"]


def test_grafana_panel_titles_unique_across_tabs(grafana):
    titles = [p["title"] for d in grafana.values() for p in d["panels"] if p["type"] not in ("row", "text")]
    dupes = {t for t in titles if titles.count(t) > 1}
    assert not dupes, dupes


def test_grafana_panels_fit_24_columns(grafana):
    for d in grafana.values():
        for p in d["panels"]:
            g = p["gridPos"]
            assert g["x"] + g["w"] <= 24, (d["title"], p["title"])


def test_grafana_panels_pick_fields_by_original_name(grafana):
    """reduceOptions.fields matches display names; with displayName overrides it silently shows No data."""
    for d in grafana.values():
        for p in d["panels"]:
            assert "fields" not in p.get("options", {}).get("reduceOptions", {}), (d["title"], p["title"])
            # byRegexp also matches display names, which the displayName overrides change
            assert "byRegexp" not in json.dumps(p["fieldConfig"]), (d["title"], p["title"])
