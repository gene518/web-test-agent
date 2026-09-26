"""OpenAI Responses 的原生指令与输入消息转换。"""

from __future__ import annotations

from typing import Any

from langchain_core.language_models import LanguageModelInput
from langchain_openai import ChatOpenAI


class OpenAIResponsesChatModel(ChatOpenAI):
    """供模型工厂创建，将开头的系统指令放入 Responses 原生 instructions。

    直接把系统消息留在 input 中时，部分 Codex 中转会另外注入默认指令。
    使用原生字段可以准确传递 Agent 已有指令，同时保留后续消息和工具项。
    """

    def _get_request_payload(
        self,
        input_: LanguageModelInput,
        *,
        stop: list[str] | None = None,
        **kwargs: Any,
    ) -> dict:
        """在 SDK 发送前整理初始指令，供普通、流式和工具绑定调用共用。"""

        payload = super()._get_request_payload(input_, stop=stop, **kwargs)
        if payload.get("instructions") is not None:
            return payload
        items = payload.get("input")
        if not isinstance(items, list):
            return payload

        instruction_parts: list[str] = []
        for item in items:
            if item.get("role") not in {"system", "developer"}:
                break
            text = _instruction_text(item.get("content"))
            if text is None:
                break
            instruction_parts.append(text)

        if instruction_parts and any(part.strip() for part in instruction_parts):
            payload["instructions"] = "\n\n".join(instruction_parts)
            payload["input"] = items[len(instruction_parts):]
        return payload


def _instruction_text(content: Any) -> str | None:
    """只转换可无损表达的文本指令，供请求构造器保留其他类型的输入块。"""

    if isinstance(content, str):
        return content
    if not isinstance(content, list):
        return None
    parts: list[str] = []
    for block in content:
        if not isinstance(block, dict) or block.get("type") != "input_text":
            return None
        if set(block) - {"type", "text"} or not isinstance(block.get("text"), str):
            return None
        parts.append(block["text"])
    return "\n\n".join(parts)
