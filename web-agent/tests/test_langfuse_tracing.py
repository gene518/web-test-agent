"""验证真实 Langfuse SDK 与 LangGraph 的追踪、隔离和内容裁剪。"""

from __future__ import annotations

import asyncio
import json
import os
from unittest.mock import patch
from uuid import uuid4

import pytest
import httpx
from langchain_core.callbacks import BaseCallbackHandler
from langchain_core.language_models.fake_chat_models import FakeListChatModel
from langchain_core.messages import HumanMessage
from langchain_core.runnables import RunnableConfig
from langchain_core.tools import tool
from langfuse import Langfuse
from langfuse.types import MaskOtelSpansParams
from langgraph.checkpoint.memory import InMemorySaver
from langgraph.graph import END, START, StateGraph
from langgraph.graph.state import CompiledStateGraph
from langgraph.types import Command, interrupt
from langchain_openai import ChatOpenAI
from opentelemetry import trace
from opentelemetry.sdk.trace.export.in_memory_span_exporter import InMemorySpanExporter
from pydantic import ValidationError
from types import SimpleNamespace
from starlette.applications import Starlette
from typing_extensions import TypedDict

from deep_agent.core.config import AppSettings
from deep_agent.core.langfuse_tracing import LangfuseTracing
from deep_agent.core.langfuse_privacy import LangfusePrivacyFilter
from deep_agent.model.factory import adapt_chat_model
from deep_agent.model.profiles import resolve_model_capabilities


class TraceState(TypedDict, total=False):
    """供测试图传递消息与补参结果，验证内容未因追踪而被改写。"""

    text: str
    answer: str


class ExistingCallback(BaseCallbackHandler):
    """模拟已存在的日志或第三方回调，确保新增 Langfuse 后仍能接收事件。"""

    def __init__(self) -> None:
        """初始化观察次数，供测试断言回调没有被替换。"""
        self.calls = 0

    def on_chain_start(self, serialized, inputs, **kwargs) -> None:
        """由图节点触发计数，确认原回调继续运行。"""
        self.calls += 1


@pytest.fixture
def telemetry(monkeypatch):
    """使用内存导出器运行真实 SDK，供测试观察发送副本而不连接外部平台。"""

    for key in list(os.environ):
        if key.startswith(("LANGFUSE_", "LANGSMITH_", "LANGCHAIN_")):
            monkeypatch.delenv(key)
    exporter = InMemorySpanExporter()
    runtimes = []

    def create(*, capture_content=False):
        """构建独立测试项目，避免 SDK 按 Public Key 缓存导致用例共享状态。"""
        settings = AppSettings(
            _env_file=None,
            langfuse_enabled=True,
            langfuse_public_key=f"pk-lf-test-{uuid4()}",
            langfuse_secret_key="test-langfuse-secret",
            langfuse_base_url="https://example.invalid",
            langfuse_capture_content=capture_content,
            langsmith_api_key="test-langsmith-secret",
        )

        def client_factory(**kwargs):
            """用测试导出器替换网络传输，仍执行 SDK 正常批处理和脱敏流程。"""
            return Langfuse(**kwargs, span_exporter=exporter)

        with patch("deep_agent.core.langfuse_tracing.Langfuse", side_effect=client_factory):
            runtime = LangfuseTracing(settings)
        runtimes.append(runtime)
        return runtime

    yield create, exporter
    for runtime in runtimes:
        runtime.shutdown()


def test_disabled_does_not_create_client_or_change_graph(monkeypatch):
    """关闭 Langfuse 时保持原图和 LangSmith 环境，确保未配置用户不受影响。"""
    monkeypatch.setenv("LANGSMITH_TRACING", "true")
    graph = object()
    with patch("deep_agent.core.langfuse_tracing.Langfuse") as client:
        runtime = LangfuseTracing(AppSettings(_env_file=None, langfuse_enabled=False))
        assert runtime.instrument_graph(graph, graph_id="main") is graph
        runtime.shutdown()
        client.assert_not_called()
    assert os.environ["LANGSMITH_TRACING"] == "true"


def test_enabled_settings_require_credentials_and_https():
    """验证配置边界，启用但缺少 Cloud 配置时提供明确错误。"""
    with pytest.raises(ValidationError, match="LANGFUSE_PUBLIC_KEY"):
        AppSettings(_env_file=None, langfuse_enabled=True)
    with pytest.raises(ValidationError, match="HTTPS"):
        AppSettings(
            _env_file=None, langfuse_enabled=True, langfuse_public_key="public",
            langfuse_secret_key="secret", langfuse_base_url="http://example.test",
        )


def test_export_filter_blocks_unknown_attributes_and_secret_metadata():
    """验证第三方 span 的任意正文默认被删除，敏感元数据在允许正文时也被遮盖。"""
    attributes = {
        "session.id": "thread-1",
        "gen_ai.prompt.0.content": "private-page-text",
        "langfuse.trace.metadata.authorization": "Bearer private-token",
        "langfuse.observation.usage_details.input": 12,
    }
    params = MaskOtelSpansParams(spans={"span": SimpleNamespace(attributes=attributes)})
    default_patch = LangfusePrivacyFilter(
        capture_content=False, secrets=[],
    ).mask_export(params=params).span_patches["span"]
    assert "gen_ai.prompt.0.content" in default_patch.delete_attributes
    assert default_patch.set_attributes["langfuse.trace.metadata.authorization"] == "[REDACTED]"
    assert default_patch.set_attributes["session.id"] == "thread-1"
    assert "langfuse.observation.usage_details.input" not in default_patch.delete_attributes

    content_patch = LangfusePrivacyFilter(
        capture_content=True, secrets=["private-page-text"],
    ).mask_export(params=params).span_patches["span"]
    assert content_patch.set_attributes["gen_ai.prompt.0.content"] == "[REDACTED]"
    assert content_patch.set_attributes["langfuse.trace.metadata.authorization"] == "[REDACTED]"


def test_concurrent_graphs_keep_sessions_callbacks_and_privacy(telemetry):
    """验证并发运行分别成链，嵌套模型与工具可见，默认不会发送正文。"""
    create, exporter = telemetry
    global_provider = trace.get_tracer_provider()
    runtime = create()
    assert trace.get_tracer_provider() is global_provider
    existing_callback = ExistingCallback()
    chat_model = FakeListChatModel(responses=["模型回复"])

    @tool
    async def echo_tool(text: str) -> str:
        """供测试图调用的回显工具，用于核对工具内容没有被追踪裁剪污染。"""
        return text

    async def execute(state: TraceState, config: RunnableConfig):
        """模拟节点中模型与工具调用，让真实回调验证父子链路。"""
        await chat_model.ainvoke([HumanMessage(content=state["text"])], config)
        answer = await echo_tool.ainvoke({"text": state["text"]}, config)
        return {"answer": answer}

    builder = StateGraph(TraceState)
    builder.add_node("specialist", execute)
    builder.add_edge(START, "specialist")
    builder.add_edge("specialist", END)
    graph = runtime.instrument_graph(
        builder.compile().with_config({"callbacks": [existing_callback]}), graph_id="main",
    )
    assert isinstance(graph, CompiledStateGraph)

    async def run():
        """同时启动两条线程，核对同一 handler 不会串线。"""
        return await asyncio.gather(*[
            graph.ainvoke(
                {"text": f"private-{index}"},
                {"configurable": {"thread_id": f"thread-{index}"}, "metadata": {"run_id": f"run-{index}"}},
            ) for index in range(2)
        ])

    results = asyncio.run(run())
    runtime._client.flush()
    spans = exporter.get_finished_spans()
    assert [item["answer"] for item in results] == ["private-0", "private-1"]
    assert existing_callback.calls >= 4
    traces = {span.context.trace_id for span in spans}
    assert len(traces) == 2
    for trace_id in traces:
        group = [span for span in spans if span.context.trace_id == trace_id]
        assert len({span.attributes.get("session.id") for span in group}) == 1
        assert {span.attributes.get("session.id") for span in group} <= {"thread-0", "thread-1"}
        assert any(span.attributes.get("langfuse.observation.type") == "generation" for span in group)
        assert any(span.attributes.get("langfuse.observation.type") == "tool" for span in group)
    exported = str([dict(span.attributes) for span in spans])
    assert "private-" not in exported
    assert "模型回复" not in exported
    assert "run-0" in exported and "run-1" in exported
    assert "thread-0" in exported and "thread-1" in exported


def test_opt_in_content_redacts_secrets_without_mutating_state(telemetry):
    """核对开启内容后已知密钥与凭据字段仍被遮盖，业务值原样返回。"""
    create, exporter = telemetry
    runtime = create(capture_content=True)
    builder = StateGraph(TraceState)
    builder.add_node("content", lambda state: {"answer": state["text"]})
    builder.add_edge(START, "content")
    builder.add_edge("content", END)
    graph = runtime.instrument_graph(builder.compile(), graph_id="content")
    content = "hello test-langfuse-secret test-langsmith-secret"
    result = graph.invoke({"text": content}, {"metadata": {"password": "hidden-password"}})
    runtime._client.flush()
    exported = str([dict(span.attributes) for span in exporter.get_finished_spans()])
    assert result["answer"] == content
    assert "hello" in exported and "[REDACTED]" in exported
    assert "test-langfuse-secret" not in exported
    assert "test-langsmith-secret" not in exported
    assert "hidden-password" not in exported


def test_interrupt_resume_and_errors_still_complete(telemetry):
    """验证回调不改变补参恢复语义，并且失败记录可以正常结束。"""
    create, exporter = telemetry
    runtime = create()

    def ask(state: TraceState):
        """模拟 Master 的补参中断，供测试验证持久化恢复。"""
        return {"answer": interrupt("请输入补充参数")}

    builder = StateGraph(TraceState)
    builder.add_node("ask", ask)
    builder.add_edge(START, "ask")
    builder.add_edge("ask", END)
    graph = runtime.instrument_graph(builder.compile(checkpointer=InMemorySaver()), graph_id="resume")
    config = {"configurable": {"thread_id": "resume-thread"}}
    assert "__interrupt__" in graph.invoke({"text": "secret-input"}, config)
    assert graph.invoke(Command(resume="complete"), config)["answer"] == "complete"

    def fail(state):
        """模拟模型错误，验证错误状态可观察且错误详情默认不发送。"""
        raise RuntimeError("private-error")

    failure = StateGraph(TraceState)
    failure.add_node("failure", fail)
    failure.add_edge(START, "failure")
    failure.add_edge("failure", END)
    failed_graph = runtime.instrument_graph(failure.compile(), graph_id="failure")
    with pytest.raises(RuntimeError, match="private-error"):
        failed_graph.invoke({"text": "x"})
    runtime._client.flush()
    spans = exporter.get_finished_spans()
    assert any(span.attributes.get("langfuse.observation.level") == "ERROR" for span in spans)
    assert "private-error" not in str([dict(span.attributes) for span in spans])


def test_lifespan_flushes_and_preserves_application_state(telemetry):
    """验证 Server 正常退出会排空上报队列，并保留原有 HTTP 生命周期。"""
    create, _ = telemetry
    runtime = create()
    app = Starlette()
    runtime.install_lifespan(app)

    async def run():
        """模拟 ASGI 服务的生命周期进入和退出。"""
        async with app.router.lifespan_context(app):
            assert runtime._client is not None
    asyncio.run(run())
    assert runtime._client is None


def test_export_failure_does_not_fail_business_run(telemetry):
    """导出器故障发生在 SDK 后台，已完成的业务返回值仍应可用。"""
    create, exporter = telemetry
    runtime = create()
    builder = StateGraph(TraceState)
    builder.add_node("node", lambda state: {"answer": "ok"})
    builder.add_edge(START, "node")
    builder.add_edge("node", END)
    graph = runtime.instrument_graph(builder.compile(), graph_id="unavailable")
    with patch.object(exporter, "export", side_effect=RuntimeError("offline")):
        assert graph.invoke({"text": "x"})["answer"] == "ok"
        runtime._client.flush()


def test_streaming_model_wrapper_exports_name_and_usage(telemetry):
    """用真实模型适配器和模拟 HTTP 响应验证流式 token 用量，避免只验证假模型。"""
    create, exporter = telemetry
    runtime = create()
    settings = AppSettings(
        _env_file=None, master_llm={
            "family": "generic", "channel": "generic_openai", "model": "test-model",
            "api_key": "test-provider-key", "base_url": "https://model.invalid/v1",
        },
    )
    connection = settings.resolve_model_connection("master")

    async def handler(request: httpx.Request) -> httpx.Response:
        """返回包含流式尾块 usage 的供应商响应，供模型层解析。"""
        assert json.loads(request.content)["stream"] is True
        chunks = [
            {"id": "chat-test", "object": "chat.completion.chunk", "created": 1,
             "model": "test-model", "choices": [{"index": 0, "delta": {"role": "assistant", "content": "hello"}, "finish_reason": None}]},
            {"id": "chat-test", "object": "chat.completion.chunk", "created": 1,
             "model": "test-model", "choices": [{"index": 0, "delta": {}, "finish_reason": "stop"}]},
            {"id": "chat-test", "object": "chat.completion.chunk", "created": 1,
             "model": "test-model", "choices": [], "usage": {
                 "prompt_tokens": 12, "completion_tokens": 3, "total_tokens": 15,
                 "prompt_tokens_details": {"cached_tokens": 4},
             }},
        ]
        content = "".join(f"data: {json.dumps(chunk)}\n\n" for chunk in chunks) + "data: [DONE]\n\n"
        return httpx.Response(200, content=content, headers={"content-type": "text/event-stream"})

    async def run():
        """通过图的事件流运行适配模型，覆盖 Specialist 使用的调用方式。"""
        async with httpx.AsyncClient(transport=httpx.MockTransport(handler)) as http_client:
            chat_model = adapt_chat_model(
                ChatOpenAI(model="test-model", api_key="test-provider-key", streaming=True,
                           stream_usage=True, http_async_client=http_client),
                connection=connection, capabilities=resolve_model_capabilities(connection),
            )

            async def invoke(state: TraceState, config: RunnableConfig):
                """在节点内调用模型，让 callback 接收模型流式结束事件。"""
                events = [event async for event in chat_model.astream_events(
                    [HumanMessage(content=state["text"])], config=config, version="v2",
                )]
                assert any(event["event"] == "on_chat_model_stream" for event in events)
                return {"answer": "hello"}

            builder = StateGraph(TraceState)
            builder.add_node("model", invoke)
            builder.add_edge(START, "model")
            builder.add_edge("model", END)
            graph = runtime.instrument_graph(builder.compile(), graph_id="model")
            updates = [update async for update in graph.astream({"text": "secret-text"})]
            assert updates[-1]["model"]["answer"] == "hello"

    asyncio.run(run())
    runtime._client.flush()
    generations = [span for span in exporter.get_finished_spans()
                   if span.attributes.get("langfuse.observation.type") == "generation"]
    assert len(generations) == 1, [dict(span.attributes) for span in exporter.get_finished_spans()]
    attributes = dict(generations[0].attributes)
    assert attributes["langfuse.observation.model.name"] == "test-model"
    usage = json.loads(attributes["langfuse.observation.usage_details"])
    assert usage["input"] == 8 and usage["input_cache_read"] == 4
    assert usage["output"] == 3 and usage["total"] == 15
    assert "secret-text" not in str(attributes)


def test_cancelled_graph_does_not_leave_open_observations(telemetry):
    """验证运行取消会结束 span，不会把活跃回调状态带入下一次会话。"""
    create, exporter = telemetry
    runtime = create()

    async def run():
        """在节点已经开始后取消任务，确保走真实异步取消路径。"""
        started = asyncio.Event()

        async def wait_for_cancel(state: TraceState):
            """等待外部取消，供测试覆盖图运行中断的收尾。"""
            started.set()
            await asyncio.Event().wait()

        builder = StateGraph(TraceState)
        builder.add_node("wait", wait_for_cancel)
        builder.add_edge(START, "wait")
        builder.add_edge("wait", END)
        graph = runtime.instrument_graph(builder.compile(), graph_id="cancel")
        task = asyncio.create_task(graph.ainvoke({"text": "x"}))
        await started.wait()
        task.cancel()
        with pytest.raises(asyncio.CancelledError):
            await task

    asyncio.run(run())
    runtime._client.flush()
    spans = exporter.get_finished_spans()
    assert len(spans) == 2
    assert all(span.end_time is not None for span in spans)


def test_env_file_loads_langfuse_without_changing_langsmith(tmp_path, monkeypatch):
    """验证两个平台可由同一配置源独立启用，密钥不会出现在模型 repr 中。"""
    for key in list(os.environ):
        if key.startswith(("LANGFUSE_", "LANGSMITH_")):
            monkeypatch.delenv(key)
    env_file = tmp_path / ".env"
    env_file.write_text(
        "LANGFUSE_ENABLED=true\nLANGFUSE_PUBLIC_KEY=public\n"
        "LANGFUSE_SECRET_KEY=private-secret\nLANGFUSE_BASE_URL=https://cloud.langfuse.com\n"
        "LANGFUSE_CAPTURE_CONTENT=false\nLANGSMITH_TRACING=true\n",
        encoding="utf-8",
    )
    settings = AppSettings(_env_file=env_file)
    assert settings.langfuse_enabled and settings.langsmith_tracing
    assert not settings.langfuse_capture_content
    assert settings.langfuse_secret_key.get_secret_value() == "private-secret"
    assert "private-secret" not in repr(settings)
