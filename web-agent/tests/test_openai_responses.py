"""在 HTTP 边界验证 Responses 消息回放、工具调用和流式用量。"""

from __future__ import annotations

import json
import unittest

import httpx
from langchain_core.messages import AIMessage, HumanMessage, SystemMessage, ToolMessage

from deep_agent.core.config import AppSettings
from deep_agent.model import adapt_chat_model, resolve_model_capabilities
from deep_agent.model.factory import init_chat_model
from deep_agent.model.messages import visible_message_text


class OpenAIResponsesTestCase(unittest.IsolatedAsyncioTestCase):
    """通过模拟上游协议检查真实 LangChain 转换，避免依赖外部账号。"""

    def _response(self, output: list[dict]) -> dict:
        """生成供 HTTP 替身返回的 Responses 结果，使用真实协议字段。"""

        return {
            "id": "resp-test", "object": "response", "created_at": 1,
            "model": "gpt-5.6-terra", "status": "completed", "output": output,
            "usage": {
                "input_tokens": 2048, "output_tokens": 14, "total_tokens": 2062,
                "input_tokens_details": {"cached_tokens": 1024},
                "output_tokens_details": {"reasoning_tokens": 10},
            },
        }

    def _text_item(self) -> dict:
        """提供一条最终回答，供调用和流式响应测试复用。"""

        return {
            "id": "msg-test", "type": "message", "role": "assistant", "status": "completed",
            "content": [{"type": "output_text", "text": "旧会话继续", "annotations": []}],
        }

    def _model(self, client: httpx.AsyncClient):
        """按生产配置创建模型包装，供测试覆盖实际适配与回调路径。"""

        settings = AppSettings(_env_file=None, master_llm={
            "family": "openai", "channel": "openai", "model": "gpt-5.6-terra",
            "api_key": "test-key", "base_url": "https://gateway.example.test/v1",
            "reasoning_effort": "medium",
        })
        kwargs = settings.build_model_kwargs("master")
        connection = settings.resolve_model_connection("master")
        return adapt_chat_model(
            init_chat_model(**kwargs, http_async_client=client), connection=connection,
            capabilities=resolve_model_capabilities(connection),
        )

    async def test_existing_chat_history_and_reasoning_tool_items_round_trip(self) -> None:
        """检查旧会话输入、推理密文和调用 ID 经两次请求仍保持完整。"""

        requests: list[dict] = []
        reasoning_item = {
            "id": "rs-test", "type": "reasoning", "summary": [],
            "encrypted_content": "opaque-test-reasoning",
        }
        function_item = {
            "id": "fc-test", "type": "function_call", "call_id": "call-new",
            "name": "read_file", "arguments": '{"path":"plan.md"}', "status": "completed",
        }

        async def handler(request: httpx.Request) -> httpx.Response:
            self.assertEqual(request.url.path, "/v1/responses")
            requests.append(json.loads(request.content))
            output = [reasoning_item, function_item] if len(requests) == 1 else [self._text_item()]
            return httpx.Response(200, json=self._response(output))

        old_messages = [
            SystemMessage(content="继续处理测试任务。"), HumanMessage(content="读取计划"),
            AIMessage(content="", tool_calls=[{"id": "call-old", "name": "read_file", "args": {"path": "old.md"}}]),
            ToolMessage(content="旧计划", tool_call_id="call-old"), HumanMessage(content="继续"),
        ]
        tool = {"type": "function", "function": {
            "name": "read_file", "description": "读取计划", "parameters": {
                "type": "object", "properties": {"path": {"type": "string"}}, "required": ["path"],
            },
        }}
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            model = self._model(client).bind_tools([tool])
            with self.assertLogs("deep_agent.core.runtime_logging", level="INFO") as captured:
                first = await model.ainvoke(old_messages)
                answer = await model.ainvoke([
                    *old_messages, first, ToolMessage(content="新计划", tool_call_id="call-new"),
                ])

        self.assertEqual(visible_message_text(answer), "旧会话继续")
        self.assertEqual(len(captured.output), 2)
        self.assertNotIn("opaque-test-reasoning", "\n".join(captured.output))
        for request in requests:
            self.assertFalse(request["store"])
            self.assertEqual(request["instructions"], "继续处理测试任务。")
            self.assertFalse(any(item.get("role") == "system" for item in request["input"]))
            self.assertNotIn("previous_response_id", request)
            self.assertEqual(request["reasoning"], {"effort": "medium"})
        first_input = requests[0]["input"]
        self.assertTrue(any(item.get("call_id") == "call-old" for item in first_input))
        second_input = requests[1]["input"]
        self.assertIn(reasoning_item, second_input)
        self.assertTrue(any(item.get("type") == "function_call_output" and item.get("call_id") == "call-new" for item in second_input))

    async def test_stream_reports_usage_once_after_text(self) -> None:
        """验证 Responses 完成事件中的用量经过包装仍可读且只记录一次。"""

        async def handler(request: httpx.Request) -> httpx.Response:
            payload = json.loads(request.content)
            self.assertTrue(payload["stream"])
            self.assertNotIn("stream_options", payload)
            events = [
                {"type": "response.created", "response": {**self._response([]), "status": "in_progress", "usage": None}},
                {"type": "response.output_item.added", "output_index": 0, "item": {**self._text_item(), "content": []}},
                {"type": "response.content_part.added", "item_id": "msg-test", "output_index": 0, "content_index": 0,
                 "part": {"type": "output_text", "text": "", "annotations": []}},
                {"type": "response.output_text.delta", "item_id": "msg-test", "output_index": 0, "content_index": 0, "delta": "旧会话继续"},
                {"type": "response.completed", "response": self._response([self._text_item()])},
            ]
            body = "".join(f"data: {json.dumps(event)}\n\n" for event in events)
            return httpx.Response(200, text=body, headers={"content-type": "text/event-stream"})

        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as client:
            with self.assertLogs("deep_agent.core.runtime_logging", level="INFO") as captured:
                chunks = [chunk async for chunk in self._model(client).astream([HumanMessage(content="继续")])]
        self.assertEqual("".join(visible_message_text(chunk) for chunk in chunks), "旧会话继续")
        self.assertEqual(len(captured.output), 1)
        self.assertIn("cache_read_tokens=1024", captured.output[0])
        self.assertIn("reasoning_tokens=10", captured.output[0])

    async def test_only_initial_instructions_move_out_of_history(self) -> None:
        """确保转移初始系统指令不会搬动历史中的后续指令或覆盖显式参数。"""

        async with httpx.AsyncClient(transport=httpx.MockTransport(lambda request: httpx.Response(500))) as client:
            raw_model = self._model(client).delegate
            messages = [
                SystemMessage(content="首段指令"), SystemMessage(content="第二段指令"),
                HumanMessage(content="原问题"), SystemMessage(content="本轮补充上下文"),
            ]
            payload = raw_model._get_request_payload(messages)
            self.assertEqual(payload["instructions"], "首段指令\n\n第二段指令")
            self.assertEqual(payload["input"][-1]["role"], "system")
            self.assertIn("本轮补充上下文", json.dumps(payload["input"], ensure_ascii=False))
            explicit = raw_model._get_request_payload(messages, instructions="显式指令")
            self.assertEqual(explicit["instructions"], "显式指令")
            self.assertEqual(len(explicit["input"]), len(messages))
