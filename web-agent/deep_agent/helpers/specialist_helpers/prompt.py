"""Specialist 系统提示词拼装辅助。

本模块从 `BaseSpecialistAgent` 中拆出“单次运行的 system prompt 如何拼装”这一块：
静态提示词片段、项目规范文件、查询范围约束和本次运行上下文按固定顺序拼成一段完整提示词。
调用方是 `BaseSpecialistAgent._prepare_execution`（在线程池中调用 `_compose_system_prompt`），
Plan / Generator / Healer / 定时执行 Agent 可以覆写 `_build_runtime_context_prompt`
补充各自的运行上下文。本模块只负责拼装，不修改任何 Agent 的提示词文件内容。
"""

from __future__ import annotations

from pathlib import Path
from typing import TYPE_CHECKING, Any

from deep_agent.helpers.specialist_helpers.types import SpecialistRuntimeConfig

if TYPE_CHECKING:
    from deep_agent.agent.state import WorkflowState


class SpecialistPromptMixin:
    """为 Specialist 提供 system prompt 分段拼装能力。

    由 `BaseSpecialistAgent` 通过 mixin 继承使用；依赖 `SpecialistWorkspaceMixin`
    提供的 `_build_query_guard_prompt` 和 `SpecialistDisplayMixin` 提供的
    `_format_prompt_value`。最终目的，是让“角色提示词、项目规范、运行时参数”三类来源分层清晰。
    """

    _build_query_guard_prompt: Any
    _format_prompt_value: Any

    def _compose_system_prompt(
        self,
        *,
        state: WorkflowState,
        workspace_dir: Path | None,
        runtime_config: SpecialistRuntimeConfig,
    ) -> str:
        """拼装单次运行使用的完整 system prompt。

        这里采用分段拼装，而不是在子类里手写长字符串，目的是让“静态 system prompt 片段、
        项目规范、运行时上下文”三类信息来源清晰分层，后续新增一段上下文时也更容易定位。
        """

        prompt_sections = [
            section.strip()
            for section in runtime_config.system_prompt_parts
            if section.strip()
        ]

        # 项目规范是可选层：只有当前 Specialist 明确声明要加载，并且 workspace 下真的存在规范文件时才追加。
        project_standard_prompt = self._load_project_standard_prompt(
            workspace_dir, runtime_config
        )
        if project_standard_prompt:
            prompt_sections.append(project_standard_prompt)

        query_guard_prompt = self._build_query_guard_prompt(runtime_config)
        if query_guard_prompt:
            prompt_sections.append(query_guard_prompt)

        # 运行时上下文放在最后追加，是为了保证前面的角色与规范先稳定，再补充本次调用的动态参数。
        runtime_context_prompt = self._build_runtime_context_prompt(
            state=state, workspace_dir=workspace_dir
        )
        if runtime_context_prompt:
            prompt_sections.append(runtime_context_prompt)

        return "\n\n".join(section for section in prompt_sections if section.strip())

    def _load_project_standard_prompt(
        self,
        workspace_dir: Path | None,
        runtime_config: SpecialistRuntimeConfig,
    ) -> str:
        """按配置读取项目规范文件。

        这一步的目的，是让模型在通用规范之外还能感知项目自己的落地约束，例如目录结构、
        文件命名或测试资产保存规则。
        """

        if not runtime_config.load_project_standard or workspace_dir is None:
            return ""

        # 规范文件名交给运行时配置控制，而不是写死在子类里，目的是让不同 Specialist 或项目约定可平滑调整。
        standard_file = workspace_dir / runtime_config.project_standard_file_name
        if not standard_file.is_file():
            return ""

        return standard_file.read_text(encoding="utf-8").strip()

    def _build_runtime_context_prompt(
        self, *, state: WorkflowState, workspace_dir: Path | None
    ) -> str:
        """构建与单次运行相关的额外上下文。

        这部分上下文承载的是“本次调用才知道的动态信息”，目的是让同一份基础 prompt
        可以复用于不同请求，而不把瞬时参数硬编码进静态 prompt 模板。
        """

        prompt_lines: list[str] = []
        extracted_params = state.get("extracted_params", {})

        # workspace 信息优先放进去，是为了让模型在生成相对路径、保存产物时先建立目录感知。
        if workspace_dir is not None:
            prompt_lines.append(f"- workspace_dir: `{workspace_dir}`")

        # extracted_params 统一展开成 key-value 文本，目的是保持 prompt 可读，同时避免为每个字段单独维护模板。
        for key, value in extracted_params.items():
            prompt_lines.append(f"- {key}: {self._format_prompt_value(value)}")

        if not prompt_lines:
            return ""

        return "## 本次运行上下文\n" + "\n".join(prompt_lines)
