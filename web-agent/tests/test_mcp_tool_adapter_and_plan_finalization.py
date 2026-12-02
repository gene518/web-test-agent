"""覆盖从大类中拆出的 MCP 工具转换模块与 Generator 计划迁移模块。"""

from __future__ import annotations

import asyncio
from pathlib import Path
from types import SimpleNamespace

import pytest

from deep_agent.agent.generator.plan_finalization import finalize_generated_plan_files
from deep_agent.tools.mcp_tool_adapter import list_mcp_tools, parse_tool_id


class _PagedSession:
    """按游标分页返回工具定义的假 MCP 会话。"""

    def __init__(self, pages: list[SimpleNamespace]) -> None:
        self._pages = pages
        self.cursors: list[str | None] = []

    async def list_tools(self, cursor: str | None = None) -> SimpleNamespace:
        self.cursors.append(cursor)
        return self._pages[len(self.cursors) - 1]


def test_list_mcp_tools_follows_next_cursor_until_exhausted() -> None:
    session = _PagedSession(
        [
            SimpleNamespace(tools=[SimpleNamespace(name="a")], nextCursor="p2"),
            SimpleNamespace(tools=[], nextCursor="p3"),
            SimpleNamespace(tools=[SimpleNamespace(name="b")], nextCursor=None),
        ]
    )

    tools = asyncio.run(list_mcp_tools(session))

    assert [tool.name for tool in tools] == ["a", "b"]
    assert session.cursors == [None, "p2", "p3"]


def test_parse_tool_id_requires_server_prefix() -> None:
    assert parse_tool_id(server_name="pw", tool_id="pw/browser_click") == "browser_click"
    with pytest.raises(RuntimeError, match="必须使用 `pw/` 前缀"):
        parse_tool_id(server_name="pw", tool_id="other/browser_click")


def test_finalize_plan_moves_planning_file_and_is_idempotent(tmp_path: Path) -> None:
    planning_file = tmp_path / "test_case/aaaplanning_login/aaa_login.md"
    planning_file.parent.mkdir(parents=True)
    planning_file.write_text("# 登录计划", encoding="utf-8")

    first = finalize_generated_plan_files(
        tmp_path,
        ["test_case/aaaplanning_login/aaa_login.md", str(planning_file)],
    )
    second = finalize_generated_plan_files(
        tmp_path, ["test_case/aaaplanning_login/aaa_login.md"]
    )

    assert first == ["test_case/login/aaa_login.md"]
    assert second == ["test_case/login/aaa_login.md"]
    assert not planning_file.parent.exists()
    assert (tmp_path / "test_case/login/aaa_login.md").read_text(encoding="utf-8") == "# 登录计划"


def test_finalize_plan_keeps_non_planning_files_and_rejects_escape(tmp_path: Path) -> None:
    assert finalize_generated_plan_files(tmp_path, ["test_case/login/aaa_login.md"]) == [
        "test_case/login/aaa_login.md"
    ]
    with pytest.raises(RuntimeError, match="不在项目目录"):
        finalize_generated_plan_files(tmp_path, ["../outside.md"])


def test_finalize_plan_reports_missing_source_and_target(tmp_path: Path) -> None:
    with pytest.raises(RuntimeError, match="都不存在"):
        finalize_generated_plan_files(
            tmp_path, ["test_case/aaaplanning_gone/aaa_gone.md"]
        )
