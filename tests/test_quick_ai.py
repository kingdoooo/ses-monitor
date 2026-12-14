"""AI tier of the quick template: TopicV2 + Space + published chat agent, only when Tier = AI."""
import pathlib
import sys

sys.path.insert(0, str(pathlib.Path(__file__).resolve().parent.parent / "scripts"))
import gen_quick  # noqa: E402

T = gen_quick.template()
RES = T["Resources"]
AI = {"Topic": "AWS::QuickSight::TopicV2", "Space": "AWS::QuickSight::Space", "Agent": "AWS::QuickSight::Agent"}


def getatt(lid, attr="Arn"):
    return {"Fn::GetAtt": [lid, attr]}


def test_ai_resources_exist_only_in_ai_tier():
    for lid, typ in AI.items():
        assert RES[lid]["Type"] == typ
        assert RES[lid]["Condition"] == "AiTier", lid
    others = [k for k, v in RES.items() if v.get("Condition") == "AiTier" and k not in AI]
    assert others == ["DataSetEvents"], others  # only the topic reads the events dataset (R1-07)
    for name, out in T["Outputs"].items():
        refs = str(out["Value"])
        if any(f"'{lid}'" in refs for lid in AI):
            assert out.get("Condition") == "AiTier", name


def test_topic_covers_every_dataset_and_explains_the_data():
    p = RES["Topic"]["Properties"]
    assert p["DataSets"] == [{"DataSetArn": getatt(f"DataSet{k.capitalize()}")} for k in gen_quick.DATASETS]
    text = p["CustomInstructions"]["CustomInstructionsString"]
    for must in ("UTC", "dim", "hard_bounces", "delivered_fbl", "4%", "0.08%", "5%", "0.1%"):
        assert must in text, must
    assert "Permissions" not in p  # TopicV2 has no permissions API; the creator owns it


def test_space_holds_topic_and_dashboard():
    p = RES["Space"]["Properties"]
    assert {"ResourceType": "TOPIC", "ResourceArn": getatt("Topic")} in p["Resources"]
    assert {"ResourceType": "DASHBOARD", "ResourceArn": getatt("Dashboard")} in p["Resources"]
    # the owner must be able to upload documents (the runbook); without these the UI says "Access denied"
    for a in ("CreateDocument", "ListDocument", "GetDocument", "DeleteDocument", "ListSpaceFolderMembers"):
        assert f"quicksight:{a}" in gen_quick.SPACE_OWNER, a
    assert set(gen_quick.SPACE_VIEWER) <= set(gen_quick.SPACE_OWNER)
    assert "quicksight:CreateDocument" not in gen_quick.SPACE_VIEWER


def test_agent_is_published_on_the_space_with_three_starter_prompts():
    p = RES["Agent"]["Properties"]
    assert p["AgentLifecycle"] == "PUBLISHED"
    assert p["Spaces"] == [getatt("Space")]
    assert 1 <= len(p["StarterPrompts"]) <= 3
    assert "昨天哪个 ISP 退信最多" in " ".join(p["StarterPrompts"])  # acceptance question (docs/design.md)
    prompt = p["CustomPromptInput"]["NewPrompt"]
    for k in ("Identity", "Tone", "OutputStyle", "ResponseLength"):
        assert 5 <= len(prompt[k]) <= 350000, k
    assert "runbook" in str(prompt["CustomInstructions"]).lower()


def test_runbook_is_embedded_in_the_agent_instructions():
    # Uploading files to a space needs a Quick Index in that Region (an account admin setup), so the runbook
    # travels inside the agent's custom instructions instead (limit 350000 characters).
    root = pathlib.Path(gen_quick.__file__).resolve().parent.parent
    instr = RES["Agent"]["Properties"]["CustomPromptInput"]["NewPrompt"]["CustomInstructions"]
    assert instr["Fn::If"][0] == "RunbookZh"
    zh, en = instr["Fn::If"][1], instr["Fn::If"][2]
    assert (root / "quick" / "runbook-zh.md").read_text(encoding="utf-8").strip() in zh
    assert (root / "quick" / "runbook-en.md").read_text(encoding="utf-8").strip() in en
    assert all(len(x) <= 350000 for x in (zh, en))
    assert T["Parameters"]["RunbookLanguage"]["AllowedValues"] == ["zh", "en"]
    assert "uploaded" not in zh and "upload" not in RES["Space"]["Metadata"]["com.aws.cloudformation.Context"]["why"]


def test_names_and_descriptions_are_ascii():
    for lid in AI:
        p = RES[lid]["Properties"]
        for k in ("Name", "Description"):
            v = p[k]["Fn::Sub"] if isinstance(p[k], dict) else p[k]
            assert v.isascii(), (lid, k)


def test_tier_description_no_longer_says_not_built():
    assert "not built" not in T["Parameters"]["Tier"]["Description"]
    assert "not built" not in T["Description"]


# ---------- review round 9 (R9-03, R9-04) ----------
def _assistant_texts():
    topic = RES["Topic"]["Properties"]["CustomInstructions"]["CustomInstructionsString"]
    return {"topic": topic, "agent-zh": gen_quick.agent_instructions("zh"), "agent-en": gen_quick.agent_instructions("en")}


def test_the_assistant_calls_4_percent_the_default_not_this_deployments_alarm_line():
    # A deployment can set BounceRateThreshold = 0.02: 3% is then above its alarm line, below the default 4%.
    for name, text in _assistant_texts().items():
        assert "alarms at bounce rate 4%" not in text and "the alarm lines (4%" not in text, name
        assert "BounceRateThreshold" in text and "ComplaintRateThreshold" in text, name
    zh, en = (pathlib.Path(gen_quick.ROOT, "quick", f"runbook-{x}.md").read_text(encoding="utf-8") for x in ("zh", "en"))
    assert "本方案默认告警" in zh and "| 本方案告警 |" not in zh
    assert "This solution alarms by default" in en and "| This solution alarms |" not in en


def test_the_diagnostic_code_is_described_as_an_excerpt():
    # The issues dataset keeps the first 200 characters; the full reply is in saved Athena query 03.
    assert "substr(r.diagnosticcode, 1, 200)" in gen_quick.DATASETS["issues"]["sql"]
    topic = _assistant_texts()["topic"]
    assert "full diagnostic code" not in topic
    assert "first 200 characters" in topic and "query 03" in topic


def test_dashboard_labels_say_the_diagnostic_code_is_cut_at_200_characters():
    import quick_dashboard
    src = pathlib.Path(quick_dashboard.__file__).read_text(encoding="utf-8")
    assert '"t-detail-c": "诊断码原文",' not in src and "前 200 字，全文用保存查询 03" in src



def test_the_topic_gives_each_diagnostic_column_its_own_200_character_boundary():
    # diagnostic_code: first 200 characters of the reply; diagnostic_pattern: the whole reply with addresses
    # replaced, then cut, so it can keep text that lies past character 200 of the reply (R10-04).
    topic = " ".join(_assistant_texts()["topic"].split())  # the instructions wrap lines
    assert "Replies that differ only after 200 characters look the same here" not in topic
    assert "first 200 characters of the receiving server's reply" in topic
    assert "the whole reply with addresses replaced by ***, then cut to 200 characters" in topic
