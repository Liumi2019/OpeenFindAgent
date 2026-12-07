from __future__ import annotations

import ast
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]


def _imports(path: Path) -> set[str]:
    tree = ast.parse(path.read_text(encoding="utf-8"))
    names: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, ast.Import):
            names.update(alias.name for alias in node.names)
        elif isinstance(node, ast.ImportFrom) and node.module:
            names.add(node.module)
    return names


def _files(package: str) -> list[Path]:
    return list((ROOT / package).rglob("*.py"))


def test_tools_do_not_import_agent():
    offenders = []
    for path in _files("tools"):
        for name in _imports(path):
            if name == "agent" or name.startswith("agent."):
                offenders.append((path.name, name))
    assert offenders == []


def test_agent_imports_only_whitelisted_tool_modules():
    allowed = {"tools.contract", "tools.registry", "tools.perception", "tools.bootstrap"}
    offenders = []
    for path in _files("agent"):
        for name in _imports(path):
            if name.startswith("tools.") and name not in allowed and not name.startswith("tools.perception."):
                offenders.append((path.name, name))
    assert offenders == []


def test_domains_are_pure_constants():
    offenders = []
    for path in _files("domains"):
        for name in _imports(path):
            if name.startswith(("tools", "agent")):
                offenders.append((path.name, name))
    assert offenders == []


def test_layers_do_not_import_siblings():
    siblings = {"tools.access", "tools.output", "tools.specialized"}
    offenders = []
    for path in _files("tools"):
        owner = next((layer for layer in siblings if layer.replace(".", "/") in str(path).replace("\\", "/")), "")
        for name in _imports(path):
            if name.startswith(tuple(siblings)) and not name.startswith(owner):
                offenders.append((path.name, name))
    assert offenders == []


def test_only_bootstrap_imports_multiple_layers():
    layers = {"tools.access.tools", "tools.output.tools", "tools.specialized.tools"}
    offenders = []
    for path in _files("tools"):
        touched = {name for name in _imports(path) if name in layers}
        if len(touched) > 1 and path.name != "bootstrap.py":
            offenders.append(path.name)
    assert offenders == []


def test_env_reads_only_in_config_layer():
    offenders = []
    for package in ("agent", "tools", "domains"):
        for path in _files(package):
            text = path.read_text(encoding="utf-8")
            if "os.environ" in text or "getenv(" in text:
                offenders.append(str(path.relative_to(ROOT)))
    assert offenders == []


def test_rules_and_web_are_separate():
    rules = ROOT / "agent" / "rules.py"
    web = ROOT / "tools" / "perception" / "web.py"
    rule_imports = _imports(rules)
    web_imports = _imports(web)
    assert not any(name.startswith(("playwright", "requests", "tools.access")) for name in rule_imports)
    assert not any(name == "agent" or name.startswith("agent.") for name in web_imports)


def test_no_skills_runtime_reference():
    for package in ("agent", "tools", "domains"):
        for path in _files(package):
            assert "SKILL_PATH" not in path.read_text(encoding="utf-8")
