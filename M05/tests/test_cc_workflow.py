import json

from codekit.cc_headless import make_repo
from codekit.cc_workflow import acceptance, add_spec, context_profile, diff_lines, regressions, reset, spec_files_touched


def test_spec_fails_before_and_passes_with_reference(tmp_path):
    repo = make_repo(tmp_path)
    assert acceptance(repo) == (0, 0) or acceptance(repo)[0] == 0      # no __add__ yet
    add_spec(repo)
    tb = repo / "claudekit" / "token_budget.py"
    ref = '''
    def __add__(self, other):
        if not isinstance(other, Cost):
            return NotImplemented
        lines = {k: v * self.multiplier for k, v in self.lines.items()}
        for k, v in other.lines.items():
            lines[k] = lines.get(k, 0.0) + v * other.multiplier
        return Cost(lines, 1.0, self.tier if self.tier == other.tier else "mixed")

    def __radd__(self, other):
        return self if other == 0 else NotImplemented
'''
    s = tb.read_text()
    anchor = "        return sum(self.lines.values()) * self.multiplier\n"
    tb.write_text(s.replace(anchor, anchor + ref, 1))
    assert acceptance(repo) == (5, 5)
    assert regressions(repo)
    assert diff_lines(repo) > 5 and not spec_files_touched(repo)
    reset(repo)
    assert diff_lines(repo) == 0


def test_context_profile():
    lines = [json.dumps({"type": "assistant", "message": {"content": [{"type": "tool_use"}], "usage":
                         {"input_tokens": 10, "cache_read_input_tokens": 90}}}),
             json.dumps({"type": "assistant", "parent_tool_use_id": "x", "message": {"content": [
                 {"type": "tool_use"}, {"type": "tool_use"}]}})]
    assert context_profile(lines) == {"main tool calls": 1, "subagent tool calls": 2,
                                      "main context tokens (last turn)": 100}
