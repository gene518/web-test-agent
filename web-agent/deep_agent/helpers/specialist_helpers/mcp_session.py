"""Specialist 的 Playwright MCP 会话收尾辅助。

本模块从 `BaseSpecialistAgent` 中拆出“阶段结束时关闭本次执行的 Playwright MCP 会话”，
调用方是 `BaseSpecialistAgent.execute()` 的统一收尾路径和 `_prepare_execution` 的失败回收路径。
目的是保证无论阶段成功、失败还是被取消，Playwright MCP 子进程（Chromium）都能被释放。
"""

from __future__ import annotations

from pathlib import Path
from typing import Any

from deep_agent.core.runtime_logging import build_trace_context, get_logger, log_title
from deep_agent.tools.playwright import PLAYWRIGHT_TEST_MCP_SERVER_NAME


logger = get_logger(__name__)


class SpecialistMCPSessionMixin:
    """为 Specialist 提供关闭当前执行 Playwright MCP 会话的兜底能力。

    由 `BaseSpecialistAgent` 通过 mixin 继承使用，依赖实例上的 `agent_type`
    与 `_mcp_manager`（`MCPToolsManager`）。关闭失败只记日志，不影响阶段已确认的结果。
    """

    agent_type: str
    _mcp_manager: Any

    async def _close_playwright_mcp_session(
        self,
        *,
        workspace_dir: Path | None,
        mcp_session_id: str | None = None,
        trace_context: dict[str, Any] | None = None,
        reason: str | None = None,
    ) -> None:
        """在阶段结束时关闭当前 workspace 对应的 Playwright MCP 会话。

        调用方：Plan / Generator / Healer 的 runtime helper 在每条收尾路径上调用，
        无论阶段成功、异常退出还是产物校验失败，都会尝试关闭该会话。
        目的：避免 Playwright MCP 子进程（Chromium）在阶段结束后驻留，释放端口、
        浏览器上下文和内存；提示词也要求模型主动关闭，这里是兜底机制，任一路径都能释放。
        """

        node_name = f"{self.agent_type}_node"
        resolved_trace = trace_context or build_trace_context(
            None,
            node_name=node_name,
            event_name="playwright_mcp_close",
        )
        try:
            closed = await self._mcp_manager.close_session(
                PLAYWRIGHT_TEST_MCP_SERVER_NAME,
                workspace_dir=workspace_dir,
                session_id=mcp_session_id,
            )
        except Exception:  # noqa: BLE001
            # 关闭失败不应影响阶段已经确认的最终结果；只记录日志方便线上排查。
            logger.exception(
                "%s event=playwright_mcp_close_failed trace=%s workspace_dir=%s mcp_session_id=%s reason=%s",
                log_title("关闭", "MCP关闭", node_name=node_name),
                resolved_trace,
                workspace_dir,
                mcp_session_id,
                reason,
            )
            return

        logger.info(
            "%s event=playwright_mcp_close trace=%s workspace_dir=%s mcp_session_id=%s closed=%s reason=%s",
            log_title("关闭", "MCP关闭", node_name=node_name),
            resolved_trace,
            workspace_dir,
            mcp_session_id,
            closed,
            reason,
        )
