import json

from codekit.cc_distribute import (CENTRAL_POLICY, build_marketplace, build_plugin, combine_managed, lint_plugin,
                                   policy_check, team_settings)


def test_plugin_and_marketplace_layout(tmp_path):
    d = build_plugin(tmp_path)
    assert lint_plugin(d) == []
    assert (d / "skills" / "changelog-entry" / "SKILL.md").exists() and (d / "servers" / "fx_server.py").exists()
    m = build_marketplace(tmp_path)
    mj = json.loads((m / ".claude-plugin" / "marketplace.json").read_text())
    assert mj["plugins"][0]["source"] == "./plugins/claudekit-dev"
    assert team_settings(m)["enabledPlugins"] == {"claudekit-dev@acme-claude-tools": True}
    (d / "hooks" / "hooks.json").write_text('{"x": "/Users/me/guard.py"}')
    (d / ".claude-plugin" / "skills").mkdir()
    assert len(lint_plugin(d)) == 2


def test_combine_managed():
    src = {"remote": {"permissions": {"deny": ["Read(./.env)"]}, "allowManagedHooksOnly": False},
           "file": {"allowManagedHooksOnly": True, "env": {"A": "1"}, "strictKnownMarketplaces": [{"name": "x"}]}}
    first, used = combine_managed(src)
    assert used == "remote" and "env" not in first
    merged, used = combine_managed(src, "merge")
    assert merged["allowManagedHooksOnly"] is True          # the strictest lock wins
    assert merged["env"] == {"A": "1"} and merged["permissions"]["deny"] == ["Read(./.env)"]
    assert combine_managed({}) == ({}, "none")


def test_policy_check():
    p = CENTRAL_POLICY
    assert policy_check(p, {"kind": "provider", "provider": "bedrock"})[0] == "blocked"
    assert policy_check(p, {"kind": "marketplace", "name": "random-community"})[0] == "blocked"
    assert policy_check(p, {"kind": "marketplace", "name": "acme-claude-tools"})[0] == "allowed"
    assert policy_check(p, {"kind": "mode", "mode": "bypassPermissions"})[0] == "blocked"
    assert policy_check(p, {"kind": "mcp_server", "name": "random"})[0] == "blocked"
    assert policy_check(p, {"kind": "plugin_hook"})[0] == "allowed"
    assert policy_check({**p, "allowManagedHooksOnly": True}, {"kind": "plugin_hook"})[0] == "blocked"
