"""Inline Lambda sources into the templates: templates/*.yaml -> dist/*.yaml.

A line `ZipFile: __INLINE__:src/<file>.py` becomes a YAML block scalar with the file content.
"""
import pathlib
import re
import sys

ROOT = pathlib.Path(__file__).resolve().parent.parent
PAT = re.compile(r"^(?P<indent>\s*)ZipFile: __INLINE__:(?P<path>\S+)\s*$")


def build(src: pathlib.Path) -> pathlib.Path:
    out_lines = []
    for line in src.read_text(encoding="utf-8").splitlines():
        m = PAT.match(line)
        if not m:
            out_lines.append(line)
            continue
        indent = m["indent"]
        code = (ROOT / m["path"]).read_text(encoding="utf-8")
        out_lines.append(f"{indent}ZipFile: |")
        out_lines.extend((indent + "  " + c) if c.strip() else "" for c in code.splitlines())
    dst = ROOT / "dist" / src.name
    dst.parent.mkdir(exist_ok=True)
    dst.write_text("\n".join(out_lines) + "\n", encoding="utf-8")
    return dst


if __name__ == "__main__":
    for t in sorted((ROOT / "templates").glob("*.yaml")):
        d = build(t)
        size = d.stat().st_size
        print(f"{d.relative_to(ROOT)}  {size} bytes" + ("  (> 51200: deploy via S3 / console upload)" if size > 51200 else ""))
    sys.exit(0)
