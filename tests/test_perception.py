from __future__ import annotations

import subprocess

from tools import registry
from tools.perception import env


def test_perception_has_no_tools():
    names = {name for layer in registry.TOOL_LAYERS.values() for name in layer}
    assert not any(name.startswith(("check_", "probe_", "fetch_doc")) for name in names)
    assert len(registry.TOOL_LAYERS) == 3


def test_output_dir_probe(run_dir):
    result = env.check_output_dir(run_dir / "temp")
    assert result["ok"] is True


def test_output_dir_probe_failure(tmp_path, monkeypatch):
    from pathlib import Path

    def boom(self, *args, **kwargs):
        raise OSError("read-only")

    monkeypatch.setattr(Path, "write_text", boom)
    result = env.check_output_dir(tmp_path / "x")
    assert result["ok"] is False


def test_git_probe(monkeypatch):
    class Done:
        returncode = 0
        stdout = "git version 2.44"
        stderr = ""

    monkeypatch.setattr(subprocess, "run", lambda *args, **kwargs: Done())
    result = env.check_git()
    assert result["ok"] is True and "2.44" in result["version"]


def test_ollama_probe_unreachable(monkeypatch):
    import urllib.request

    def boom(*args, **kwargs):
        raise OSError("refused")

    monkeypatch.setattr(urllib.request, "urlopen", boom)
    result = env.check_ollama("missing")
    assert result["ok"] is False and result["detail"]


def test_preflight_blocked(monkeypatch, run_dir):
    monkeypatch.setattr(env, "check_ollama", lambda model=None: {"ok": False, "context_length": 0})
    monkeypatch.setattr(env, "check_chrome", lambda: {"ok": True})
    monkeypatch.setattr(env, "check_git", lambda: {"ok": True})
    monkeypatch.setattr(env, "check_output_dir", lambda path: {"ok": True})
    monkeypatch.setattr("tools.perception.network.check_network", lambda: {"ok": True})
    result = env.preflight(run_dir)
    assert result["blocked"] == "ollama_unreachable"
    assert set(result["checks"]) == {"ollama", "chrome", "git", "network", "output_dir"}
