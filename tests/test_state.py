from __future__ import annotations

from agent.state import DEFAULT_TASK_STATE, STATE_VERSION, initial_state
from agent.graph import build_graph


def test_state_version():
    assert STATE_VERSION == 7


def test_task_state_fields():
    keys = {"messages", "goal", "intent", "plan", "progress", "artifacts", "evaluation", "attempts"}
    assert keys == set(DEFAULT_TASK_STATE) | {"messages"}


def test_defaults_shape():
    assert DEFAULT_TASK_STATE["progress"]["current_idx"] == 0
    assert DEFAULT_TASK_STATE["progress"]["awaiting_confirm"] is False
    assert DEFAULT_TASK_STATE["intent"]["decision"] == "new"
    assert DEFAULT_TASK_STATE["artifacts"]["analysis_path"] == ""
    assert DEFAULT_TASK_STATE["artifacts"]["proposal"] == {}
    assert DEFAULT_TASK_STATE["artifacts"]["pending_plan"] == []
    assert DEFAULT_TASK_STATE["evaluation"]["passed"] is False
    assert DEFAULT_TASK_STATE["attempts"]["recovery"] == []


def test_initial_state_is_isolated():
    first = initial_state("a")
    first["plan"].append({"idx": 1})
    assert DEFAULT_TASK_STATE["plan"] == []
    second = initial_state("b")
    assert second["goal"] == "b" and second["plan"] == []


def test_graph_state_schema_has_six_nodes():
    from tests.conftest import FakeModel
    from domains.github_finder import profile
    from agent.prompts import build_system_prompt
    from tools.bootstrap import REGISTRY

    graph = build_graph(
        FakeModel(), REGISTRY, None, str(build_system_prompt(profile)), profile
    )
    nodes = {name for name in graph.get_graph().nodes if not name.startswith("__")}
    assert nodes == {"intent", "plan", "act", "tools", "evaluate", "recover", "respond"}
