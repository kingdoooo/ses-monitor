"""Saved Athena queries in the base template must name their tables with the database.

Opening a saved query in the Athena console does not switch the editor's Database
selector, so an unqualified `FROM ses_events` runs against whatever database the
user last picked and fails with TABLE_NOT_FOUND (seen in the sandbox, 2026-12-12).
"""
import pathlib
import re

TEMPLATE = pathlib.Path(__file__).resolve().parent.parent / "templates" / "ses-monitor-base.yaml"
TABLES = ("ses_events", "vdm_metrics", "vdm_messages")


def _named_query_blocks():
    text = TEMPLATE.read_text(encoding="utf-8")
    # top-level resources are indented two spaces; split on them and keep the NamedQuery ones
    for block in re.split(r"\n(?=  [A-Za-z][A-Za-z0-9]*:\n)", text):
        if "Type: AWS::Athena::NamedQuery" in block:
            yield block


def test_there_are_saved_queries():
    assert len(list(_named_query_blocks())) == 8


def test_saved_query_tables_are_qualified_with_the_database():
    for block in _named_query_blocks():
        name = block.strip().split(":", 1)[0]
        assert "QueryString: !Sub |" in block, name
        for table in TABLES:
            unqualified = re.findall(rf"\b(?:FROM|JOIN)\s+{table}\b", block)
            assert not unqualified, f"{name}: {unqualified}"
        assert re.search(r'\b(?:FROM|JOIN)\s+"\$\{GlueDatabase\}"\.', block), name


def test_database_name_is_a_quoted_identifier():
    # GlueDatabaseName may be any lowercase word, including SQL keywords such as "select" (R1-34).
    for block in _named_query_blocks():
        sql = block.split("QueryString: !Sub |", 1)[1]
        assert re.findall(r'(?<!")\$\{GlueDatabase\}', sql) == [], block.strip().split(":", 1)[0]


def test_saved_query_names_are_chinese_and_list_every_parameter_in_order():
    # Users see the name and description in the Athena console (2026-12-13: they must be in Chinese). The
    # console asks for the positional ? values in order, so the name lists one hint per ? in that order.
    numbers = []
    for block in _named_query_blocks():
        lid = block.strip().split(":", 1)[0]
        name = re.search(r'\n      Name: "(.+)"\n', block).group(1)
        desc = re.search(r'\n      Description: "(.+)"\n', block).group(1)
        m = re.fullmatch(r"(\d\d) (.+)（(.+)）", name)
        assert m, (lid, name)
        numbers.append(m.group(1))
        assert re.search(r"[一-鿿]", m.group(2)) and re.search(r"[一-鿿]", desc), lid
        sql = block.split("QueryString: !Sub |", 1)[1]
        assert len(m.group(3).split("，")) == sql.count("?"), (lid, name)
        assert len(name) <= 128 and len(desc) <= 1024, lid
    assert sorted(numbers) == [f"{i:02d}" for i in range(1, 9)]


def test_send_day_query_reads_the_partition_before_the_start_day():
    # Firehose names an object by its earliest record: a 00:01 event can sit in the previous day's partition.
    block = next(b for b in _named_query_blocks() if "08 按发送日" in b)
    sql = block.split("QueryString: !Sub |", 1)[1]
    assert sql.count("dt >= date_format(date_add('day', -1, date(?)), '%Y-%m-%d')") == 2
    assert "WHERE dt >= ? AND" not in sql
