from __future__ import annotations

import pytest

from tools import registry
from tools.bootstrap import ALL_TOOLS, REGISTRY


def test_layers_declared():
    assert set(registry.TOOL_LAYERS) == {"access", "output", "specialized"}
    assert REGISTRY.layer("search_projects") == "access"
    assert REGISTRY.layer("generate_report") == "output"
    assert REGISTRY.layer("download_projects") == "specialized"


def test_every_tool_has_exactly_one_layer():
    names = [name for layer in registry.TOOL_LAYERS.values() for name in layer]
    assert len(names) == len(set(names))
    assert set(names) == {tool.name for tool in ALL_TOOLS}


def test_build_rejects_missing_tool():
    with pytest.raises(registry.ToolBindingError):
        registry.build({"access": (), "output": (), "specialized": ()})


def test_bind_unknown_tool():
    with pytest.raises(registry.ToolBindingError):
        REGISTRY.bind_step_tool("nope")


def test_path_whitelist(run_dir):
    inside = registry.check_path_allowed(run_dir / "temp" / "a.json")
    assert str(inside).startswith(str(run_dir))
    with pytest.raises(registry.PathNotAllowed):
        registry.check_path_allowed(run_dir.parent / "outside.json")


def test_site_whitelist():
    registry.check_site_allowed("https://github.com/search")
    with pytest.raises(PermissionError):
        registry.check_site_allowed("https://example.com")


def test_param_budget():
    for tool in ALL_TOOLS:
        assert len(registry.model_param_names(tool)) <= 3
        registry.check_param_budget(tool)
