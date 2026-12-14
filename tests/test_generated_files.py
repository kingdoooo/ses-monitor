"""Committed generated files must equal what the generators produce now (review round 1: R1-26).

scripts/build.py copies the committed templates into dist/, so an edit to quick/runbook-*.md, scripts/gen_quick.py,
scripts/quick_dashboard.py or scripts/gen_grafana.py that was not followed by regenerating would otherwise ship
the old agent instructions or dashboards. Fix a failure by running the generators (see README)."""
import json
import pathlib
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
sys.path.insert(0, str(ROOT / "scripts"))
import gen_grafana  # noqa: E402
import gen_quick  # noqa: E402


def test_quick_template_is_up_to_date():
    committed = (ROOT / "templates" / "ses-monitor-quick.yaml").read_text(encoding="utf-8")
    assert committed == gen_quick.render(), "run: uv run --with pyyaml python scripts/gen_quick.py"


def test_grafana_dashboards_are_up_to_date():
    for slug, d in gen_grafana.build_all().items():
        committed = (ROOT / "grafana" / "dashboards" / f"{slug}.json").read_text(encoding="utf-8")
        assert committed == json.dumps(d, ensure_ascii=False, indent=2) + "\n", f"run: python3 scripts/gen_grafana.py ({slug})"
