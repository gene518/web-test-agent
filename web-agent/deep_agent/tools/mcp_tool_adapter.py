"""MCP 工具定义到 LangChain Tool 的转换与错误包装。

本模块从 `MCPToolsManager` 中拆出与“会话生命周期”无关的纯工具处理逻辑：
分页拉取工具定义、按白名单筛选并转换成 LangChain Tool、调用 provider 的
`post_process_tool` 钩子，以及把工具执行错误、参数错误统一包装成模型可见的结构化结果。

调用方只有 `MCPToolsManager`：它负责会话建立、缓存和关闭，再调用这里的函数完成工具层处理。
拆分的目的，是让管理器类保持在规范要求的 500 行以内，并让两类职责可以独立阅读和测试。
"""

from __future__ import annotations

from collections.abc import Sequence
from typing import TYPE_CHECKING, Any

from langchain_core.tools import BaseTool, ToolException
from langchain_mcp_adapters.tools import convert_mcp_tool_to_langchain_tool
from pydantic import ValidationError
from pydantic.v1 import ValidationError as ValidationErrorV1

from deep_agent.core.runtime_logging import get_logger, log_title
from deep_agent.tools.tool_error_handling import (
    DEFAULT_MCP_TOOL_ERROR_POLICY,
    MCPToolErrorPolicy,
    build_structured_tool_error,
    normalize_tool_error_message,
)

if TYPE_CHECKING:
    from deep_agent.tools.mcp_manager import MCPServerProvider, _CachedToolsSession


logger = get_logger(__name__)

# 分页拉取工具定义的最大页数，防止异常 server 一直返回 nextCursor 导致死循环。
_MAX_TOOL_LIST_PAGES = 1000


async def list_mcp_tools(session: Any) -> list[Any]:
    """列出指定 MCP session 暴露的全部工具定义。

    由 `MCPToolsManager` 在新建会话后调用一次。这里自己处理分页而不是假设一次拉全，
    目的是适配工具较多或 server 采用分页返回的场景。
    """

    current_cursor: str | None = None
    all_tools: list[Any] = []
    for _ in range(_MAX_TOOL_LIST_PAGES):
        page = await session.list_tools(cursor=current_cursor)
        if page.tools:
            all_tools.extend(page.tools)
        if not page.nextCursor:
            return all_tools
        current_cursor = page.nextCursor

    raise RuntimeError(f"列举 MCP 工具时超过最大分页次数 {_MAX_TOOL_LIST_PAGES}。")


def parse_tool_id(*, server_name: str, tool_id: str) -> str:
    """把带 server 前缀的工具标识解析成 MCP 原始工具名。

    由 `build_allowed_tools` 调用。强制校验 `server/tool` 前缀的目的，是避免不同 server
    的工具标识混用，导致 Agent 误拿到错误来源的工具。
    """

    expected_prefix = f"{server_name}/"
    if not tool_id.startswith(expected_prefix):
        raise RuntimeError(
            f"MCP 工具标识 `{tool_id}` 非法，必须使用 `{expected_prefix}` 前缀。"
        )
    return tool_id[len(expected_prefix) :]


def build_allowed_tools(
    cached_session: _CachedToolsSession,
    *,
    server_name: str,
    allowed_tool_ids: Sequence[str] | None,
) -> list[BaseTool]:
    """按精确工具标识返回当前 Agent 可见、已转换好的 LangChain Tool。

    由 `MCPToolsManager.get_tools` 调用。把“server 全量暴露了什么工具”和“当前 Agent
    实际允许看到什么工具”分开处理，降低越权调用风险；转换结果缓存在会话对象上，
    同一会话内重复申请不会重复转换。

    Args:
        cached_session: 已建立的会话缓存，提供原始工具定义和已转换工具缓存。
        server_name: MCP server 名称，用于校验工具标识前缀。
        allowed_tool_ids: `server/tool` 形式的白名单；`None` 表示返回全部工具，空序列表示不返回工具。
    """

    if allowed_tool_ids is None:
        requested_tool_names = cached_session.tool_names
        missing_tool_ids: list[str] = []
    else:
        if not allowed_tool_ids:
            return []
        # 先把 `server/tool_name` 解析成原始工具名，在真正转换前把白名单合法性校验掉。
        requested_tool_names = tuple(
            parse_tool_id(server_name=server_name, tool_id=tool_id)
            for tool_id in allowed_tool_ids
        )
        missing_tool_ids = [
            tool_id
            for tool_id, tool_name in zip(
                allowed_tool_ids, requested_tool_names, strict=True
            )
            if tool_name not in cached_session.tool_specs_by_name
        ]

    if missing_tool_ids:
        raise RuntimeError(
            f"MCP server `{server_name}` 缺少以下工具："
            f"{', '.join(missing_tool_ids)}。请检查当前 MCP 工具白名单配置。"
        )

    allowed_tools: list[BaseTool] = []
    for tool_name in requested_tool_names:
        tool = cached_session.loaded_tools_by_name.get(tool_name)
        if tool is None:
            # 主链路：把 MCP 原始工具定义转换成 LangChain Tool，上层才能直接交给 Deep Agent 使用。
            tool = convert_mcp_tool_to_langchain_tool(
                cached_session.session,
                cached_session.tool_specs_by_name[tool_name],
                server_name=server_name,
                tool_name_prefix=False,
            )
            patch_tool_error_handlers(tool, provider=cached_session.provider)
            tool = apply_provider_post_process(
                tool,
                provider=cached_session.provider,
                workspace_dir=cached_session.workspace_dir,
            )
            # provider 的 post_process 可能包成新的 StructuredTool，
            # 这里对最终对外暴露的 tool 再补一次错误处理器，保证行为统一。
            patch_tool_error_handlers(tool, provider=cached_session.provider)
            cached_session.loaded_tools_by_name[tool_name] = tool
        allowed_tools.append(tool)

    return allowed_tools


def apply_provider_post_process(
    tool: BaseTool,
    *,
    provider: MCPServerProvider,
    workspace_dir: str | None,
) -> BaseTool:
    """调用 provider 的 `post_process_tool` 钩子；provider 未实现时原样返回。

    由 `build_allowed_tools` 调用，工具级业务规则（例如 Playwright 的计划保存路径校验）
    都通过这个钩子落到各自 provider 目录，不写进通用编排层。
    """

    post_process = getattr(provider, "post_process_tool", None)
    if post_process is None:
        return tool
    return post_process(tool, workspace_dir=workspace_dir)


def resolve_tool_error_policy(provider: MCPServerProvider) -> MCPToolErrorPolicy:
    """返回 provider 对应的工具错误策略，未声明时使用默认策略。"""

    policy = getattr(provider, "tool_error_policy", None)
    if policy is None:
        return DEFAULT_MCP_TOOL_ERROR_POLICY
    return policy


def patch_tool_error_handlers(tool: BaseTool, *, provider: MCPServerProvider) -> None:
    """为 MCP 工具统一补齐结构化错误包装。

    由 `build_allowed_tools` 调用。只在工具对象级别补 `handle_tool_error` 和
    `handle_validation_error`，目的是把工具调用失败从“直接抛异常打断图执行”改成
    “返回模型可见的错误结果”，而不需要重写 LangGraph 的 `ToolNode`。
    """

    tool_error_policy = resolve_tool_error_policy(provider)
    tool.handle_tool_error = (
        lambda exc, *, tool_name=tool.name: wrap_tool_exception(  # type: ignore[assignment]
            exc,
            tool_name=tool_name,
            tool_error_policy=tool_error_policy,
        )
    )
    tool.handle_validation_error = (
        lambda exc, *, tool_name=tool.name: wrap_validation_error(  # type: ignore[assignment]
            exc,
            tool_name=tool_name,
            tool_error_policy=tool_error_policy,
        )
    )


def wrap_tool_exception(
    exc: ToolException,
    *,
    tool_name: str,
    tool_error_policy: MCPToolErrorPolicy,
) -> str:
    """把工具执行错误变成结构化 JSON 字符串，错误类型由 provider 策略分类。"""

    error_message = normalize_tool_error_message(exc)
    return wrap_tool_failure(
        tool_name=tool_name,
        tool_error_policy=tool_error_policy,
        error_type=tool_error_policy.classify_tool_error(error_message),
        error_message=error_message,
    )


def wrap_validation_error(
    exc: ValidationError | ValidationErrorV1,
    *,
    tool_name: str,
    tool_error_policy: MCPToolErrorPolicy,
) -> str:
    """把工具参数校验错误变成结构化 JSON 字符串，错误类型固定为参数非法。"""

    return wrap_tool_failure(
        tool_name=tool_name,
        tool_error_policy=tool_error_policy,
        error_type="TOOL_ARGS_INVALID",
        error_message=normalize_tool_error_message(exc),
    )


def wrap_tool_failure(
    *,
    tool_name: str,
    tool_error_policy: MCPToolErrorPolicy,
    error_type: str,
    error_message: str,
) -> str:
    """统一生成结构化工具失败结果，并记录包装日志。

    包装本身失败时退回默认策略生成 `UNKNOWN_TOOL_ERROR`，保证模型始终拿到可读结果。
    """

    try:
        wrapped_error = build_structured_tool_error(
            tool_name=tool_name,
            error_type=error_type,
            error_message=error_message,
            tool_error_policy=tool_error_policy,
        )
    except Exception as wrap_exc:  # noqa: BLE001
        logger.exception(
            "%s 结构化工具错误包装失败 tool_name=%s",
            log_title("工具", "MCP错误"),
            tool_name,
        )
        fallback_message = normalize_tool_error_message(
            f"{error_type}: {error_message}. Wrapper failure: {wrap_exc}"
        )
        return build_structured_tool_error(
            tool_name=tool_name,
            error_type="UNKNOWN_TOOL_ERROR",
            error_message=fallback_message,
            tool_error_policy=DEFAULT_MCP_TOOL_ERROR_POLICY,
        )

    logger.warning(
        "%s MCP 工具错误已包装为模型可见结果 tool_name=%s error_type=%s payload=%s",
        log_title("工具", "MCP错误"),
        tool_name,
        error_type,
        wrapped_error,
    )
    return wrapped_error


__all__ = [
    "apply_provider_post_process",
    "build_allowed_tools",
    "list_mcp_tools",
    "parse_tool_id",
    "patch_tool_error_handlers",
    "resolve_tool_error_policy",
    "wrap_tool_exception",
    "wrap_tool_failure",
    "wrap_validation_error",
]
