"""The Claude Code plugin and marketplace in this repository: consistent with the package, and nothing loaded by accident."""

from __future__ import annotations

import json
import re
import tomllib
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent


def test_plugin_and_marketplace_agree_with_the_package():
    plugin = json.loads((ROOT / ".claude-plugin" / "plugin.json").read_text())
    market = json.loads((ROOT / ".claude-plugin" / "marketplace.json").read_text())
    project = tomllib.loads((ROOT / "pyproject.toml").read_text())
    assert plugin["name"] == market["name"] == market["plugins"][0]["name"] == "deep-research"
    assert market["plugins"][0]["source"] == "./"
    server = plugin["mcpServers"]["deep-research"]
    # The command a client starts is the console script the package declares, fetched from this repository.
    assert server["command"] == "uvx" and server["args"][-1] in project["project"]["scripts"]
    assert server["args"][:2] == ["--from", "git+https://github.com/gb369rtl/deep-research"]
    assert "env" not in server  # no key or setting is shipped; the user's own environment decides


def test_the_skills_have_what_claude_code_reads():
    for name in ("verified-research", "check-draft"):
        text = (ROOT / "skills" / name / "SKILL.md").read_text()
        front = re.match(r"---\n(.*?)\n---\n", text, re.S).group(1)
        assert f"name: {name}" in front and "description:" in front
        for tool in ("check_draft",):
            assert tool in text
        assert "never" in text.lower() and "instruction" in text.lower()  # page text is data, not instructions


def test_no_project_mcp_file_or_hooks_are_picked_up_by_accident():
    """A .mcp.json or hooks at the root would be loaded for anyone who opens this repository in their agent."""
    assert not (ROOT / ".mcp.json").exists()
    assert not (ROOT / "hooks").exists() and not (ROOT / ".claude" / "settings.json").exists()
