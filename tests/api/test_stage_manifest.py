from api.csip import parse_skills_stages, is_option_b, build_stage_manifest_prompt

def test_parse_stages_from_frontmatter():
    frontmatter = {
        "csip": {
            "stages": [
                {"id": "desk_research", "label": "桌面研究", "gate": "gate_1"},
                {"id": "final_report", "label": "最终报告"},
            ]
        }
    }
    stages = parse_skills_stages(frontmatter)
    assert len(stages) == 2
    assert stages[0]["id"] == "desk_research"
    assert stages[0]["gate"] == "gate_1"
    assert stages[1]["gate"] is None

def test_build_stage_manifest_prompt():
    stages = [
        {"id": "desk_research", "label": "桌面研究", "gate": "gate_1"},
        {"id": "final_report", "label": "最终报告", "gate": None},
    ]
    prompt = build_stage_manifest_prompt("datavibe", stages)
    assert "desk_research" in prompt
    assert "桌面研究" in prompt
    assert "gate_1" in prompt
    assert "[STATE:" in prompt

def test_no_stages_returns_empty_list():
    frontmatter = {}
    stages = parse_skills_stages(frontmatter)
    assert stages == []

def test_is_option_b_detection():
    assert is_option_b({"csip": {"stages": []}}) == True
    assert is_option_b({}) == False
    assert is_option_b({"csip": {}}) == False