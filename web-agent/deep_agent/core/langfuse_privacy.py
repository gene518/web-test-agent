"""Langfuse 导出副本的数据裁剪，保持模型历史与 LangSmith 采集行为独立。"""

from __future__ import annotations

import json
import re
from collections.abc import Mapping, Sequence
from typing import Any

from langfuse.types import MaskOtelSpansParams, MaskOtelSpansResult, OtelSpanPatch
from pydantic import BaseModel


_REDACTED = "[REDACTED]"
_SENSITIVE_KEY = re.compile(
    r"api[_-]?key|secret|password|passwd|authorization|cookie|access[_-]?token|refresh[_-]?token|encrypted_content",
    re.IGNORECASE,
)
_CREDENTIAL_TEXT = re.compile(
    r"(?i)(bearer\s+)[^\s\"',;]+|\b(?:sk|pk)-[A-Za-z0-9_-]{8,}"
)
_SAFE_METADATA = frozenset({
    "thread_id", "run_id", "langgraph_run_id", "graph_id", "langgraph_node",
    "langgraph_step", "ls_model_name", "ls_provider", "ls_model_type",
    "langfuse_session_id", "langfuse_tags", "scheduled_run_key", "task_id",
})
_SAFE_ATTRIBUTES = frozenset({
    "session.id", "langfuse.trace.name", "langfuse.trace.tags",
    "langfuse.observation.type", "langfuse.observation.level",
    "langfuse.observation.completion_start_time", "langfuse.observation.model.name",
    "langfuse.observation.usage_details", "langfuse.observation.cost_details",
    "langfuse.environment", "langfuse.release", "langfuse.version",
    "langfuse.internal.as_root", "langfuse.internal.is_app_root",
})


class LangfusePrivacyFilter:
    """由追踪初始化器创建，在 SDK 导出前过滤数据，防止默认上传业务正文。"""

    def __init__(self, *, capture_content: bool, secrets: Sequence[str]) -> None:
        """保存内容开关和本进程凭据，供导出回调只处理发送副本。"""

        self.capture_content = capture_content
        self._secrets = tuple(sorted({value for value in secrets if value}, key=len, reverse=True))

    def redact(self, value: Any) -> Any:
        """递归遮盖凭据字段与已知密钥，供 SDK 处理内容和元数据副本。"""

        if isinstance(value, BaseModel):
            value = value.model_dump()
        if isinstance(value, bytes):
            return "[二进制内容未采集]"
        if isinstance(value, Mapping):
            return {
                str(key): _REDACTED if _SENSITIVE_KEY.search(str(key)) else self.redact(item)
                for key, item in value.items()
            }
        if isinstance(value, (tuple, list)):
            return [self.redact(item) for item in value]
        if isinstance(value, str):
            for secret in self._secrets:
                value = value.replace(secret, _REDACTED)
            value = _CREDENTIAL_TEXT.sub(_REDACTED, value)
            return value[:8000] + ("...[截断]" if len(value) > 8000 else "")
        return value

    def mask_data(self, *, data: Any) -> Any:
        """由 SDK 内容序列化调用，先裁剪正文，导出阶段再过滤其他属性。"""

        if not self.capture_content:
            data = {
                key: value for key, value in data.items() if key in _SAFE_METADATA
            } if isinstance(data, Mapping) else "[内容未采集]"
        return self.redact(data)

    def mask_export(self, *, params: MaskOtelSpansParams) -> MaskOtelSpansResult:
        """由 Langfuse 导出器调用；默认删除正文及错误详情，只留下可关联的运行指标。"""

        patches = {}
        for identifier, span in params.spans.items():
            replacements = {}
            deleted = []
            for key, value in span.attributes.items():
                is_metadata = key in {"langfuse.trace.metadata", "langfuse.observation.metadata"}
                metadata_key = next((
                    key[len(prefix):] for prefix in (
                        "langfuse.trace.metadata.", "langfuse.observation.metadata.",
                    ) if key.startswith(prefix)
                ), None)
                is_metric = key.startswith((
                    "langfuse.observation.usage_details.", "langfuse.observation.cost_details.",
                )) and isinstance(value, (int, float))
                if _SENSITIVE_KEY.search(key):
                    replacements[key] = _REDACTED
                    continue
                if (
                    not self.capture_content and key not in _SAFE_ATTRIBUTES
                    and not is_metadata and metadata_key not in _SAFE_METADATA and not is_metric
                ):
                    deleted.append(key)
                    continue
                if isinstance(value, str):
                    try:
                        structured = json.loads(value)
                    except (ValueError, TypeError):
                        structured = None
                    if is_metadata and not self.capture_content:
                        structured = {
                            item_key: item_value for item_key, item_value in (structured or {}).items()
                            if item_key in _SAFE_METADATA
                        } if isinstance(structured, dict) else {}
                    if isinstance(structured, (dict, list)):
                        replacements[key] = json.dumps(self.redact(structured), ensure_ascii=False)
                    else:
                        replacements[key] = self.redact(value)
                elif isinstance(value, (list, tuple)):
                    replacements[key] = self.redact(value)
            patches[identifier] = OtelSpanPatch(
                set_attributes=replacements, delete_attributes=deleted,
            )
        return MaskOtelSpansResult(span_patches=patches)
