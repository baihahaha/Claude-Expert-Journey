"""Offline tests for skill_kit (M04.5): no API calls."""
import json

import pytest

from integrationkit import skill_kit as k


def test_project_skill_passes_lint_and_flags_only_expected_risks():
    assert k.lint(k.SKILL_DIR) == []
    rules = {f.rule for f in k.risk_scan(k.SKILL_DIR)}
    assert rules == {"executable_script", "mcp_reference"}
    meta, body = k.parse_skill(k.SKILL_DIR)
    assert meta["name"] == k.SKILL_DIR.name and len(meta["description"]) <= 1024
    assert k.tokens_estimate(body) < 5000


def test_script_matches_ground_truth_and_rejects_bad_input():
    rc, res, err = k.run_local(k.FIGURES)
    assert rc == 0 and err == ""
    assert {r["company_id"]: r["rating"] for r in res} == k.EXPECTED
    cbge = next(r for r in res if r["company_id"] == "CBGE")
    assert "gap 400" in cbge["checks"][0]["reason"]
    assert k.run_local("{bad")[0] == 2
    rc, _, err = k.run_local([{"company_id": "X"}])
    assert rc == 2 and "missing fields" in err


def test_null_never_passes_silently():
    f = dict(k.FIGURES[0], nearest_maturity=None, revolver_limit=None)
    res = k.run_local([f])[1][0]
    st = {c["check"]: c["status"] for c in res["checks"]}
    assert st["maturity_wall"] == st["revolver_utilisation"] == "not_assessed"


def test_bad_skill_is_caught(tmp_path):
    d = k.write_bad_skill(tmp_path)
    errors = {f.rule for f in k.lint(d) if f.level == "error"}
    assert errors == {"name"}
    warns = {f.rule for f in k.lint(d) if f.level == "warn"}
    assert {"description_voice", "description_when", "paths", "nesting"} <= warns
    risks = {f.rule for f in k.risk_scan(d) if f.level == "High"}
    assert {"network_access", "hardcoded_credentials", "instruction_manipulation", "executable_script"} <= risks


def test_variant_changes_policy_not_identity(tmp_path):
    v2 = k.make_variant(tmp_path)
    assert k.parse_skill(v2)[0]["name"] == k.parse_skill(k.SKILL_DIR)[0]["name"]
    assert k.bundle_digest(v2) != k.bundle_digest(k.SKILL_DIR)
    brwf = k.run_local(k.FIGURES, v2)[1][1]
    assert brwf["rubric_version"] == 2 and "threshold 75%" in json.dumps(brwf)


class FakeSkills:
    def __init__(self, existing=()):
        self.existing, self.created, self.versions_created = list(existing), 0, 0
        outer = self

        class V:
            def create(self, skill_id, files):
                outer.versions_created += 1
                return type("V", (), {"id": f"skver_{outer.versions_created + 1}"})()
        self.versions = V()

    def list(self, source):
        return self.existing

    def create(self, files, display_name):
        self.created += 1
        return type("S", (), {"id": "skill_new", "latest_version_id": "skver_1"})()


def test_ensure_skill_is_idempotent_and_recovers(tmp_path):
    state = tmp_path / "state.json"
    c = type("C", (), {"skills": FakeSkills()})()
    a = k.ensure_skill(c, state_file=state)
    b = k.ensure_skill(c, state_file=state)
    assert (a.action, b.action) == ("created", "reused") and c.skills.created == 1
    v2 = k.make_variant(tmp_path / "v2")
    r2 = k.ensure_skill(c, v2, state_file=state)
    assert r2.action == "new_version" and r2.skill_id == a.skill_id and r2.version != a.version
    # state lost, skill already in the workspace: adopt it instead of colliding on the name
    lost = tmp_path / "lost.json"
    found = type("S", (), {"id": "skill_old", "display_name": k.SKILL_DIR.name})()
    c2 = type("C", (), {"skills": FakeSkills([found])})()
    r3 = k.ensure_skill(c2, state_file=lost)
    assert r3.action == "adopted+new_version" and r3.skill_id == "skill_old" and c2.skills.created == 0


def test_container_and_surface_entries():
    ref = k.SkillRef("screening-credit-filings", "skill_x", "skver_y", "d", "reused")
    assert ref.entry() == {"type": "custom", "skill_id": "skill_x", "version": "skver_y"}
    assert ref.entry(pin=False)["version"] == "latest"
    assert k.container([ref.entry()], "container_1")["id"] == "container_1"
    with pytest.raises(ValueError):
        k.container([ref.entry()] * 21)
    ma = k.managed_agent_skills([ref], prebuilt=("xlsx",))
    assert ma == [{"type": "custom", "skill_id": "skill_x", "version": "skver_y"}, {"type": "anthropic", "skill_id": "xlsx"}]


def test_install_for_sdk(tmp_path):
    p = k.install_for_sdk(tmp_path)
    assert (p / "SKILL.md").exists() and p.parent.as_posix().endswith(".claude/skills")


def test_trace_parsing_from_blocks():
    class B:
        def __init__(self, **kw):
            self.__dict__.update(kw)

    class C(dict):
        def model_dump(self):
            return dict(self)
    content = [
        B(type="server_tool_use", id="1", name="text_editor_code_execution",
          input={"command": "view", "path": "/skills/screening-credit-filings/SKILL.md"}),
        B(type="text_editor_code_execution_tool_result", tool_use_id="1",
          content=C(type="text_editor_code_execution_view_result", content="---\nname: x")),
        B(type="server_tool_use", id="2", name="bash_code_execution",
          input={"command": "cd /skills/screening-credit-filings && python scripts/screen.py /tmp/f.json"}),
        B(type="bash_code_execution_tool_result", tool_use_id="2",
          content=C(type="bash_code_execution_result", stdout='[{"company_id": "CBGE", "rating": "DATA"}]',
                    stderr="", return_code=0, content=[{"type": "bash_code_execution_output", "file_id": "file_1"}])),
    ]
    run = k.SkillRun("", k._parse_steps(content), None, {}, 0, 1, "end_turn", 0)
    assert run.loaded("screening-credit-filings") and run.ran_script()
    assert run.ratings() == {"CBGE": "DATA"} and run.file_ids() == ["file_1"]
