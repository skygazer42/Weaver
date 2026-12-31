from langchain.agents import create_agent
from langchain.agents.middleware.todo import (
    WRITE_TODOS_SYSTEM_PROMPT,
    WRITE_TODOS_TOOL_DESCRIPTION,
)
from langchain_core.language_models.fake_chat_models import GenericFakeChatModel
from langchain_core.messages import AIMessage, HumanMessage
from langgraph.checkpoint.memory import InMemorySaver

from agent.workflows import agent_factory
from common.config import Settings
from tools.automation.str_replace_tool import str_replace


class _ToolCallingModel(GenericFakeChatModel):
    def bind_tools(self, tools, **kwargs):
        return self


def test_build_middlewares_include_retry_and_limit_by_default(monkeypatch):
    settings_with_defaults = Settings(_env_file=None, openai_api_key="fixture")
    monkeypatch.setattr(agent_factory, "settings", settings_with_defaults)

    middlewares = agent_factory._build_middlewares()
    names = {type(middleware).__name__ for middleware in middlewares}

    assert "ProviderSafeToolSelectorMiddleware" in names
    assert "ToolRetryMiddleware" in names
    assert "ToolCallLimitMiddleware" in names
    assert "TodoListMiddleware" in names

    selector = next(
        middleware
        for middleware in middlewares
        if type(middleware).__name__ == "ProviderSafeToolSelectorMiddleware"
    )
    assert "write_todos" in selector.always_include


def test_build_middlewares_keep_todo_defaults_when_settings_blank(monkeypatch):
    settings_with_defaults = Settings(
        _env_file=None,
        openai_api_key="fixture",
        enable_todo_middleware=True,
        todo_system_prompt="",
        todo_tool_description="",
    )
    monkeypatch.setattr(agent_factory, "settings", settings_with_defaults)

    middlewares = agent_factory._build_middlewares()
    todo_middleware = next(
        middleware
        for middleware in middlewares
        if type(middleware).__name__ == "TodoListMiddleware"
    )

    assert todo_middleware.system_prompt == WRITE_TODOS_SYSTEM_PROMPT
    assert todo_middleware.tool_description == WRITE_TODOS_TOOL_DESCRIPTION


def test_tool_approval_pauses_str_replace(monkeypatch, tmp_path):
    settings_with_approval = Settings(
        _env_file=None,
        openai_api_key="fixture",
        tool_approval=True,
    )
    monkeypatch.setattr(agent_factory, "settings", settings_with_approval)
    approval = next(
        middleware
        for middleware in agent_factory._build_middlewares()
        if type(middleware).__name__ == "HumanInTheLoopMiddleware"
    )

    target = tmp_path / "notes.txt"
    target.write_text("original", encoding="utf-8")
    call = {
        "name": str_replace.name,
        "args": {"path": str(target), "search": "original", "replace": "changed"},
        "id": "call-1",
        "type": "tool_call",
    }
    agent = create_agent(
        _ToolCallingModel(
            messages=iter([AIMessage(content="", tool_calls=[call]), AIMessage(content="done")])
        ),
        [str_replace],
        middleware=[approval],
        checkpointer=InMemorySaver(),
    )

    result = agent.invoke(
        {"messages": [HumanMessage(content="edit the notes")]},
        {"configurable": {"thread_id": "approval"}},
    )

    assert target.read_text(encoding="utf-8") == "original"
    request = result["__interrupt__"][0].value["action_requests"][0]
    assert request["name"] == "str_replace"


def test_non_openai_selector_prefers_json_mode(monkeypatch):
    settings_with_defaults = Settings(
        _env_file=None,
        openai_base_url="https://api.deepseek.com/v1",
    )
    monkeypatch.setattr(agent_factory, "settings", settings_with_defaults)

    assert agent_factory._tool_selector_methods() == (
        "json_mode",
        "function_calling",
        "json_schema",
    )
