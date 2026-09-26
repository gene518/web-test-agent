from __future__ import annotations

import sys
import tempfile
import unittest
from pathlib import Path
from types import SimpleNamespace
from unittest.mock import patch

from langchain_core.messages import AIMessage, ToolMessage
from langchain_core.tools import BaseTool

from deep_agent.core.config import AppSettings
from deep_agent.agent.plan import PLAN_RUNTIME_CONFIG, PlanAgent
from deep_agent.helpers.artifacts import build_stage_summary
from deep_agent.tools.playwright import PLAYWRIGHT_TEST_MCP_SERVER_NAME


def _test_specialist_model() -> dict[str, str]:
    """返回 Plan 测试所需的最小 Specialist 模型配置，避免依赖本机 `.env`。"""

    return {
        "family": "generic",
        "channel": "generic_openai",
        "model": "test-specialist",
    }


def _canonical_stage_summary(result: dict) -> str:
    """按阶段 Finalizer 的规范兜底格式检查 Plan 原始结果。"""

    stage_result = result["stage_result"]
    return build_stage_summary(
        stage="plan",
        status=stage_result["status"],
        artifact=stage_result.get("artifact"),
        fallback_message=stage_result.get("fallback_message"),
    )["text"]


class DummyTool(BaseTool):
    name: str
    description: str = "dummy"

    def _run(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return "ok"

    async def _arun(self, *args, **kwargs):  # noqa: ANN002, ANN003
        return "ok"


class FakeMCPManager:
    def __init__(self, tools: list[BaseTool]) -> None:
        self.tools = tools
        self.requests: list[tuple[str, object, tuple[str, ...] | None]] = []
        self.closed_sessions: list[tuple[str, object]] = []

    async def get_tools(
        self, server_name, workspace_dir=None, allowed_tool_ids=None, session_id=None
    ):  # noqa: ANN001, ARG002
        normalized_ids = None if allowed_tool_ids is None else tuple(allowed_tool_ids)
        self.requests.append((server_name, workspace_dir, normalized_ids))
        return self.tools

    async def close_session(self, server_name, workspace_dir=None, session_id=None):  # noqa: ANN001, ARG002
        """记录 Plan runtime 收尾时的关闭调用，供测试断言。"""

        self.closed_sessions.append((server_name, workspace_dir))
        return True


class FakeEventAgent:
    def __init__(self, events: list[dict], *, before_event=None) -> None:  # noqa: ANN001
        self.events = events
        self.before_event = before_event
        self.inputs: list[tuple[dict, dict | None, str]] = []

    async def astream_events(self, input_data, config=None, version="v2"):  # noqa: ANN001
        self.inputs.append((input_data, config, version))
        for event in self.events:
            if self.before_event is not None:
                self.before_event(event)
            yield event


def _write_planner_payload(project_dir: Path, payload: dict) -> None:
    """模拟 Playwright MCP 在成功事件前把 planner payload 写入工作区。"""

    plan_file = project_dir / payload["fileName"]
    lines = [f"# {payload['name']}", "", "## Test Scenarios"]
    for suite_index, suite in enumerate(payload["suites"], start=1):
        lines.extend(["", f"### {suite_index}. {suite['name']}"])
        for case_index, test_case in enumerate(suite["tests"], start=1):
            lines.extend(
                [
                    "",
                    f"#### {suite_index}.{case_index}. {test_case['name']}",
                    "",
                    f"**File:** `{test_case['file']}`",
                ]
            )
    plan_file.parent.mkdir(parents=True, exist_ok=True)
    plan_file.write_text("\n".join(lines) + "\n", encoding="utf-8")


class PlanExecutionTestCase(unittest.IsolatedAsyncioTestCase):
    def setUp(self) -> None:
        self.temp_dir = tempfile.TemporaryDirectory()
        self.root_path = Path(self.temp_dir.name)
        self.settings = AppSettings(
            _env_file=None,
            default_automation_project_root=str(self.root_path / "projects"),
            specialist_llm=_test_specialist_model(),
        )
        self.tools = [
            DummyTool(name="browser_navigate"),
            DummyTool(name="browser_close"),
            DummyTool(name="planner_setup_page"),
            DummyTool(name="planner_save_plan"),
        ]

    def tearDown(self) -> None:
        self.temp_dir.cleanup()

    async def test_plan_execute_reads_events_and_requires_planner_save(self) -> None:
        fake_manager = FakeMCPManager(self.tools)
        project_dir = self.root_path / "project"
        planner_payload = {
            "overview": "登录页测试概览",
            "name": "demo",
            "fileName": "test_case/aaaplanning_demo/aaa_demo.md",
            "suites": [
                {
                    "name": "登录场景",
                    "seedFile": "test_case/specs/seed.spec.ts",
                    "tests": [
                        {
                            "name": "a_login_success",
                            "file": "test_case/aaaplanning_demo/a_login_success.spec.ts",
                            "steps": [
                                {"perform": "打开登录页", "expect": ["显示登录表单"]},
                            ],
                        }
                    ],
                }
            ],
        }
        fake_agent = FakeEventAgent(
            [
                {
                    "event": "on_chat_model_start",
                    "name": "model",
                    "data": {"input": {"messages": []}},
                    "parent_ids": [],
                },
                {
                    "event": "on_tool_start",
                    "name": "planner_setup_page",
                    "data": {"input": {}},
                    "parent_ids": ["root"],
                },
                {
                    "event": "on_tool_end",
                    "name": "planner_setup_page",
                    "data": {"output": "ok"},
                    "parent_ids": ["root"],
                },
                {
                    "event": "on_tool_start",
                    "name": "planner_save_plan",
                    "data": {"input": planner_payload},
                    "parent_ids": ["root"],
                },
                {
                    "event": "on_tool_end",
                    "name": "planner_save_plan",
                    "data": {"output": "saved"},
                    "parent_ids": ["root"],
                },
                {
                    "event": "on_chain_end",
                    "name": "plan-specialist",
                    "data": {
                        "output": {"messages": [AIMessage(content="测试计划已保存")]}
                    },
                    "parent_ids": [],
                },
            ],
            before_event=lambda event: (
                _write_planner_payload(project_dir, planner_payload)
                if event.get("name") == "planner_save_plan"
                and event.get("event") == "on_tool_end"
                else None
            ),
        )
        agent = PlanAgent(self.settings, mcp_manager=fake_manager)
        state = {
            "messages": [],
            "extracted_params": {
                "project_name": "project",
                "url": "https://example.com",
                "project_dir": str(project_dir),
            },
        }

        fake_model = object()
        with (
            patch(
                "deep_agent.agent.base_agent.init_chat_model", return_value=fake_model
            ),
            patch(
                "deep_agent.agent.base_agent.create_deep_agent", return_value=fake_agent
            ) as create_agent_mock,
        ):
            result = await agent.execute(state)

        self.assertEqual(len(fake_agent.inputs), 1)
        input_data, config, version = fake_agent.inputs[0]
        self.assertEqual(input_data, {"messages": []})
        self.assertEqual(version, "v2")
        self.assertEqual(config["recursion_limit"], 999)
        self.assertEqual(
            fake_manager.requests,
            [
                (
                    PLAYWRIGHT_TEST_MCP_SERVER_NAME,
                    project_dir.resolve(),
                    PLAN_RUNTIME_CONFIG.allowed_playwright_test_mcp_tools,
                )
            ],
        )
        self.assertIn("Plan 阶段", _canonical_stage_summary(result))
        self.assertIn("aaa_demo.md", _canonical_stage_summary(result))
        self.assertIn("a_login_success", _canonical_stage_summary(result))
        self.assertIn("待生成脚本规划", _canonical_stage_summary(result))
        self.assertIn("可选后续操作", _canonical_stage_summary(result))
        self.assertEqual(
            result["artifact_history"][0]["output_files"],
            ["test_case/aaaplanning_demo/aaa_demo.md"],
        )
        self.assertEqual(
            result["latest_artifacts"]["plan"]["planned_test_case_files"],
            ["test_case/aaaplanning_demo/a_login_success.spec.ts"],
        )
        self.assertEqual(
            result["latest_artifacts"]["plan"]["saved_test_case_files"], []
        )
        self.assertEqual(create_agent_mock.call_args.kwargs["model"], fake_model)
        self.assertNotIn("middleware", create_agent_mock.call_args.kwargs)
        permissions = create_agent_mock.call_args.kwargs["permissions"]
        write_allow_rules = [
            rule
            for rule in permissions
            if rule.operations == ["write"] and rule.mode == "allow"
        ]
        # 期望路径按平台区分：Windows 走 `FilesystemBackend(virtual_mode=True)` + 虚拟路径命名空间 `/`，
        # mac/Linux 仍使用 workspace 真实绝对路径；断言同时覆盖两种分支，避免只在某一个平台通过。
        if sys.platform.startswith("win"):
            expected_write_allow_paths = ["/", "/**"]
        else:
            expected_write_allow_paths = [
                str(project_dir.resolve()),
                f"{project_dir.resolve()}/**",
            ]
        self.assertEqual(write_allow_rules[0].paths, expected_write_allow_paths)
        # 阶段结束后必须兜底关闭当前 workspace 的 Playwright MCP 会话，
        # 避免 Chromium 子进程驻留。
        self.assertEqual(
            fake_manager.closed_sessions,
            [("playwright-test", project_dir.resolve())],
        )

    async def test_plan_execute_accepts_write_file_when_markdown_exists_by_node_end(
        self,
    ) -> None:
        fake_manager = FakeMCPManager(self.tools)
        project_dir = self.root_path / "write-file-project"
        relative_plan_path = "test_case/aaaplanning_demo/aaa_demo.md"
        plan_file = project_dir / relative_plan_path
        plan_markdown = "\n".join(
            [
                "# demo Plan",
                "",
                "## Test Scenarios",
                "",
                "### 1. 登录场景",
                "**Seed:** `test_case/specs/seed.spec.ts`",
                "",
                "#### 1.1. a_login_success",
                "",
                "**File:** `test_case/aaaplanning_demo/a_login_success.spec.ts`",
                "",
                "**Steps:**",
                "1. 打开登录页",
                "   - expect:",
                "     - 显示登录表单",
                "",
            ]
        )

        class FakeWriteFilePlanAgent:
            async def astream_events(self, input_data, config=None, version="v2"):  # noqa: ANN001
                yield {
                    "event": "on_tool_start",
                    "name": "write_file",
                    "data": {
                        "input": {
                            "file_path": str(plan_file.resolve()),
                            "content": plan_markdown,
                        }
                    },
                    "parent_ids": ["root"],
                }
                plan_file.parent.mkdir(parents=True, exist_ok=True)
                plan_file.write_text(plan_markdown, encoding="utf-8")
                yield {
                    "event": "on_tool_end",
                    "name": "write_file",
                    "data": {"output": f"Updated file {plan_file.resolve()}"},
                    "parent_ids": ["root"],
                }
                yield {
                    "event": "on_chain_end",
                    "name": "plan-specialist",
                    "data": {
                        "output": {"messages": [AIMessage(content="测试计划已保存")]}
                    },
                    "parent_ids": [],
                }

        agent = PlanAgent(self.settings, mcp_manager=fake_manager)
        state = {
            "messages": [],
            "extracted_params": {
                "project_name": "write-file-project",
                "url": "https://example.com",
                "project_dir": str(project_dir),
            },
        }

        with (
            patch("deep_agent.agent.base_agent.init_chat_model", return_value=object()),
            patch(
                "deep_agent.agent.base_agent.create_deep_agent",
                return_value=FakeWriteFilePlanAgent(),
            ),
        ):
            result = await agent.execute(state)

        self.assertIn("Plan 阶段", _canonical_stage_summary(result))
        self.assertNotIn("状态：exception", _canonical_stage_summary(result))
        self.assertEqual(
            result["latest_artifacts"]["plan"]["output_files"],
            [relative_plan_path],
        )
        self.assertEqual(
            result["latest_artifacts"]["plan"]["planned_test_case_files"],
            ["test_case/aaaplanning_demo/a_login_success.spec.ts"],
        )

    async def test_plan_execute_preserves_streamed_messages_without_root_chain_output(
        self,
    ) -> None:
        fake_manager = FakeMCPManager(self.tools)
        project_dir = self.root_path / "streamed-project"
        planner_payload = {
            "overview": "登录页测试概览",
            "name": "demo",
            "fileName": "test_case/aaaplanning_demo/aaa_demo.md",
            "suites": [
                {
                    "name": "登录场景",
                    "seedFile": "test_case/specs/seed.spec.ts",
                    "tests": [
                        {
                            "name": "a_login_success",
                            "file": "test_case/aaaplanning_demo/a_login_success.spec.ts",
                            "steps": [
                                {"perform": "打开登录页", "expect": ["显示登录表单"]},
                            ],
                        }
                    ],
                }
            ],
        }
        streamed_tool_call = AIMessage(
            content="",
            id="ai-tool-call",
            tool_calls=[
                {
                    "name": "write_todos",
                    "args": {
                        "todos": [{"content": "初始化页面", "status": "in_progress"}]
                    },
                    "id": "call-write-todos",
                    "type": "tool_call",
                }
            ],
        )
        streamed_tool_result = ToolMessage(
            content="Updated todo list to [{'content': '初始化页面', 'status': 'in_progress'}]",
            tool_call_id="call-write-todos",
            id="tool-write-todos",
            name="write_todos",
            status="success",
        )
        streamed_planner_result = ToolMessage(
            content="Test plan saved to test_case/aaaplanning_demo/aaa_demo.md",
            tool_call_id="call-save-plan",
            id="tool-save-plan",
            name="planner_save_plan",
            status="success",
        )
        streamed_final_ai = AIMessage(
            content="已生成并保存测试计划。",
            id="ai-final",
        )
        fake_agent = FakeEventAgent(
            [
                {
                    "event": "on_chat_model_end",
                    "name": "plan-specialist",
                    "data": {"output": streamed_tool_call},
                    "parent_ids": ["root"],
                },
                {
                    "event": "on_tool_end",
                    "name": "write_todos",
                    "data": {
                        "output": SimpleNamespace(
                            update={"messages": [streamed_tool_result]}
                        )
                    },
                    "parent_ids": ["root"],
                },
                {
                    "event": "on_tool_start",
                    "name": "planner_save_plan",
                    "data": {"input": planner_payload},
                    "parent_ids": ["root"],
                },
                {
                    "event": "on_tool_end",
                    "name": "planner_save_plan",
                    "data": {"output": streamed_planner_result},
                    "parent_ids": ["root"],
                },
                {
                    "event": "on_chat_model_end",
                    "name": "plan-specialist",
                    "data": {"output": streamed_final_ai},
                    "parent_ids": ["root"],
                },
                {
                    "event": "on_chain_end",
                    "name": "plan-specialist",
                    "data": {"output": "done"},
                    "parent_ids": [],
                },
            ],
            before_event=lambda event: (
                _write_planner_payload(project_dir, planner_payload)
                if event.get("name") == "planner_save_plan"
                and event.get("event") == "on_tool_end"
                else None
            ),
        )
        agent = PlanAgent(self.settings, mcp_manager=fake_manager)
        state = {
            "messages": [],
            "requested_pipeline": ["plan"],
            "pipeline_cursor": 0,
            "extracted_params": {
                "project_name": "streamed-project",
                "url": "https://example.com",
                "project_dir": str(project_dir),
            },
        }

        with (
            patch("deep_agent.agent.base_agent.init_chat_model", return_value=object()),
            patch(
                "deep_agent.agent.base_agent.create_deep_agent", return_value=fake_agent
            ),
        ):
            result = await agent.execute(state)

        # Plan 执行节点只返回原始结果，后继 FinalizeStageNode 负责总结。
        self.assertEqual(result["messages"], [])
        self.assertIn("Plan 阶段", _canonical_stage_summary(result))
        display_ids = [message.id for message in result["display_messages"]]
        self.assertTrue(display_ids[0].startswith("display-plan-start-"))
        self.assertEqual(display_ids[1], "tool-write-todos")
        self.assertTrue(
            display_ids[2].startswith("display-tool-start-planner_save_plan-")
        )
        self.assertEqual(display_ids[3], "tool-save-plan")
        self.assertNotIn("ai-tool-call", display_ids)
        self.assertEqual(result["display_messages"][1].name, "write_todos")
        self.assertIn(
            "正在调用工具 `planner_save_plan`", result["display_messages"][2].content
        )
        self.assertEqual(result["display_messages"][3].name, "planner_save_plan")

    async def test_plan_execute_passes_custom_recursion_limit(self) -> None:
        fake_manager = FakeMCPManager(self.tools)
        project_dir = self.root_path / "project-custom-limit"
        planner_payload = {
            "overview": "登录页测试概览",
            "name": "demo",
            "fileName": "test_case/aaaplanning_demo/aaa_demo.md",
            "suites": [
                {
                    "name": "登录场景",
                    "seedFile": "test_case/specs/seed.spec.ts",
                    "tests": [
                        {
                            "name": "a_login_success",
                            "file": "test_case/aaaplanning_demo/a_login_success.spec.ts",
                            "steps": [
                                {"perform": "打开登录页", "expect": ["显示登录表单"]},
                            ],
                        }
                    ],
                }
            ],
        }
        fake_agent = FakeEventAgent(
            [
                {
                    "event": "on_tool_start",
                    "name": "planner_save_plan",
                    "data": {"input": planner_payload},
                    "parent_ids": ["root"],
                },
                {
                    "event": "on_tool_end",
                    "name": "planner_save_plan",
                    "data": {"output": "saved"},
                    "parent_ids": ["root"],
                },
                {
                    "event": "on_chain_end",
                    "name": "plan-specialist",
                    "data": {
                        "output": {"messages": [AIMessage(content="测试计划已保存")]}
                    },
                    "parent_ids": [],
                },
            ],
            before_event=lambda event: (
                _write_planner_payload(project_dir, planner_payload)
                if event.get("name") == "planner_save_plan"
                and event.get("event") == "on_tool_end"
                else None
            ),
        )
        settings = AppSettings(
            _env_file=None,
            default_automation_project_root=str(self.root_path / "projects"),
            specialist_recursion_limit=123,
            specialist_llm=_test_specialist_model(),
        )
        agent = PlanAgent(settings, mcp_manager=fake_manager)
        state = {
            "messages": [],
            "extracted_params": {
                "project_name": "project-custom-limit",
                "url": "https://example.com",
                "project_dir": str(project_dir),
            },
        }

        with (
            patch("deep_agent.agent.base_agent.init_chat_model", return_value=object()),
            patch(
                "deep_agent.agent.base_agent.create_deep_agent", return_value=fake_agent
            ),
        ):
            result = await agent.execute(state)

        self.assertIn("aaa_demo.md", _canonical_stage_summary(result))
        self.assertEqual(fake_agent.inputs[0][1]["recursion_limit"], 123)

    async def test_plan_execute_returns_failure_message_when_plan_was_not_saved(
        self,
    ) -> None:
        fake_manager = FakeMCPManager(self.tools)
        fake_agent = FakeEventAgent(
            [
                {
                    "event": "on_tool_start",
                    "name": "planner_setup_page",
                    "data": {"input": {}},
                    "parent_ids": ["root"],
                },
                {
                    "event": "on_tool_end",
                    "name": "planner_setup_page",
                    "data": {"output": "ok"},
                    "parent_ids": ["root"],
                },
                {
                    "event": "on_chain_end",
                    "name": "plan-specialist",
                    "data": {
                        "output": {"messages": [AIMessage(content="仅分析，没有保存")]}
                    },
                    "parent_ids": [],
                },
            ]
        )
        agent = PlanAgent(self.settings, mcp_manager=fake_manager)
        project_dir = self.root_path / "project-failure"
        state = {
            "messages": [],
            "extracted_params": {
                "project_name": "project-failure",
                "url": "https://example.com",
                "project_dir": str(project_dir),
            },
        }

        with (
            patch("deep_agent.agent.base_agent.init_chat_model", return_value=object()),
            patch(
                "deep_agent.agent.base_agent.create_deep_agent", return_value=fake_agent
            ),
        ):
            result = await agent.execute(state)

        self.assertEqual(fake_manager.requests[0][0], PLAYWRIGHT_TEST_MCP_SERVER_NAME)
        self.assertIn(
            "Plan Agent 执行过程中遇到未处理异常", _canonical_stage_summary(result)
        )
        self.assertIn("planner_save_plan", _canonical_stage_summary(result))
        # 失败路径同样要兜底关闭 Playwright MCP 会话，避免浏览器子进程残留。
        self.assertEqual(
            fake_manager.closed_sessions,
            [("playwright-test", project_dir.resolve())],
        )

    async def test_plan_rejects_success_event_when_plan_file_was_not_written(
        self,
    ) -> None:
        """MCP 的成功事件不能替代最终工作区文件校验。"""

        project_dir = self.root_path / "plan-false-success"
        planner_payload = {
            "overview": "登录页测试概览",
            "name": "demo",
            "fileName": "test_case/aaaplanning_demo/aaa_demo.md",
            "suites": [
                {
                    "name": "登录场景",
                    "seedFile": "test_case/specs/seed.spec.ts",
                    "tests": [
                        {
                            "name": "a_login_success",
                            "file": "test_case/aaaplanning_demo/a_login_success.spec.ts",
                            "steps": [
                                {"perform": "打开登录页", "expect": ["显示登录表单"]}
                            ],
                        }
                    ],
                }
            ],
        }
        fake_agent = FakeEventAgent(
            [
                {
                    "event": "on_tool_start",
                    "name": "planner_save_plan",
                    "data": {"input": planner_payload},
                    "parent_ids": ["root"],
                },
                {
                    "event": "on_tool_end",
                    "name": "planner_save_plan",
                    "data": {"output": {"status": "success", "content": "saved"}},
                    "parent_ids": ["root"],
                },
            ]
        )
        agent = PlanAgent(self.settings, mcp_manager=FakeMCPManager(self.tools))

        with (
            patch("deep_agent.agent.base_agent.init_chat_model", return_value=object()),
            patch(
                "deep_agent.agent.base_agent.create_deep_agent", return_value=fake_agent
            ),
        ):
            result = await agent.execute(
                {
                    "messages": [],
                    "extracted_params": {
                        "project_name": "plan-false-success",
                        "url": "https://example.com",
                        "project_dir": str(project_dir),
                    },
                }
            )

        self.assertIn("状态：exception", _canonical_stage_summary(result))
        self.assertIn("未真实写入工作区", _canonical_stage_summary(result))
        self.assertNotIn("plan", result.get("latest_artifacts", {}))

    async def test_plan_execute_rejects_invalid_planner_payload_even_when_tool_succeeds(
        self,
    ) -> None:
        fake_manager = FakeMCPManager(self.tools)
        fake_agent = FakeEventAgent(
            [
                {
                    "event": "on_tool_start",
                    "name": "planner_save_plan",
                    "data": {
                        "input": {
                            "overview": "invalid plan",
                            "name": "Demo Plan",
                            "fileName": "test_case/aaaplanning_demo/aaa_demo.md",
                            "suites": [],
                        }
                    },
                    "parent_ids": ["root"],
                },
                {
                    "event": "on_tool_end",
                    "name": "planner_save_plan",
                    "data": {"output": "saved"},
                    "parent_ids": ["root"],
                },
            ]
        )
        agent = PlanAgent(self.settings, mcp_manager=fake_manager)
        state = {
            "messages": [],
            "extracted_params": {
                "project_name": "invalid-project",
                "url": "https://example.com",
                "project_dir": str(self.root_path / "invalid-project"),
            },
        }

        with (
            patch("deep_agent.agent.base_agent.init_chat_model", return_value=object()),
            patch(
                "deep_agent.agent.base_agent.create_deep_agent", return_value=fake_agent
            ),
        ):
            result = await agent.execute(state)

        self.assertIn("Plan 阶段", _canonical_stage_summary(result))
        self.assertIn("状态：exception", _canonical_stage_summary(result))
        self.assertIn("planner_save_plan.suites", _canonical_stage_summary(result))

    async def test_plan_execute_rejects_plan_markdown_outside_aaaplanning_directory(
        self,
    ) -> None:
        fake_manager = FakeMCPManager(self.tools)
        fake_agent = FakeEventAgent(
            [
                {
                    "event": "on_tool_start",
                    "name": "planner_save_plan",
                    "data": {
                        "input": {
                            "overview": "invalid plan path",
                            "name": "demo",
                            "fileName": "test_case/aaa_demo.md",
                            "suites": [
                                {
                                    "name": "登录场景",
                                    "seedFile": "test_case/specs/seed.spec.ts",
                                    "tests": [
                                        {
                                            "name": "a_login_success",
                                            "file": "test_case/aaaplanning_demo/a_login_success.spec.ts",
                                            "steps": [
                                                {
                                                    "perform": "打开登录页",
                                                    "expect": ["显示登录表单"],
                                                }
                                            ],
                                        }
                                    ],
                                }
                            ],
                        }
                    },
                    "parent_ids": ["root"],
                },
                {
                    "event": "on_tool_end",
                    "name": "planner_save_plan",
                    "data": {"output": "saved"},
                    "parent_ids": ["root"],
                },
            ]
        )
        agent = PlanAgent(self.settings, mcp_manager=fake_manager)
        state = {
            "messages": [],
            "extracted_params": {
                "project_name": "invalid-plan-path",
                "url": "https://example.com",
                "project_dir": str(self.root_path / "invalid-plan-path"),
            },
        }

        with (
            patch("deep_agent.agent.base_agent.init_chat_model", return_value=object()),
            patch(
                "deep_agent.agent.base_agent.create_deep_agent", return_value=fake_agent
            ),
        ):
            result = await agent.execute(state)

        self.assertIn("状态：exception", _canonical_stage_summary(result))
        self.assertIn("aaaplanning_{plan-name}", _canonical_stage_summary(result))

    async def test_plan_execute_rejects_case_file_outside_matching_aaaplanning_directory(
        self,
    ) -> None:
        fake_manager = FakeMCPManager(self.tools)
        fake_agent = FakeEventAgent(
            [
                {
                    "event": "on_tool_start",
                    "name": "planner_save_plan",
                    "data": {
                        "input": {
                            "overview": "invalid case path",
                            "name": "demo",
                            "fileName": "test_case/aaaplanning_demo/aaa_demo.md",
                            "suites": [
                                {
                                    "name": "登录场景",
                                    "seedFile": "test_case/specs/seed.spec.ts",
                                    "tests": [
                                        {
                                            "name": "a_login_success",
                                            "file": "test_case/demo/a_login_success.spec.ts",
                                            "steps": [
                                                {
                                                    "perform": "打开登录页",
                                                    "expect": ["显示登录表单"],
                                                }
                                            ],
                                        }
                                    ],
                                }
                            ],
                        }
                    },
                    "parent_ids": ["root"],
                },
                {
                    "event": "on_tool_end",
                    "name": "planner_save_plan",
                    "data": {"output": "saved"},
                    "parent_ids": ["root"],
                },
            ]
        )
        agent = PlanAgent(self.settings, mcp_manager=fake_manager)
        state = {
            "messages": [],
            "extracted_params": {
                "project_name": "invalid-case-path",
                "url": "https://example.com",
                "project_dir": str(self.root_path / "invalid-case-path"),
            },
        }

        with (
            patch("deep_agent.agent.base_agent.init_chat_model", return_value=object()),
            patch(
                "deep_agent.agent.base_agent.create_deep_agent", return_value=fake_agent
            ),
        ):
            result = await agent.execute(state)

        self.assertIn("状态：exception", _canonical_stage_summary(result))
        self.assertIn(
            "test_case/aaaplanning_demo/a_login_success.spec.ts",
            _canonical_stage_summary(result),
        )

    async def test_plan_event_truncation_uses_debug_max_chars(self) -> None:
        agent = PlanAgent(
            AppSettings(agent_debug_max_chars=12),
            mcp_manager=FakeMCPManager(self.tools),
        )

        self.assertEqual(agent.log_truncate("x" * 20), "xxxxxxxxxxxx...")
