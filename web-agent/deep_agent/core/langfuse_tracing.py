"""在 LangGraph Server 导出图上挂载 Langfuse，并保留其他回调和 LangSmith。"""

from __future__ import annotations

import asyncio
import os
from contextlib import asynccontextmanager
from typing import Any
from uuid import UUID

from langfuse import Langfuse
from langfuse.langchain import CallbackHandler
from opentelemetry.sdk.trace import TracerProvider

from deep_agent.core.config import AppSettings
from deep_agent.core.langfuse_privacy import LangfusePrivacyFilter
from deep_agent.core.runtime_logging import get_logger, log_title


logger = get_logger(__name__)


class ProjectLangfuseCallback(CallbackHandler):
    """由图级追踪器挂载，把后端线程标识映射为 Langfuse 会话。"""

    # 上下文传播必须与异步图任务在同一上下文内执行，不能落到回调线程池中。
    run_inline = True

    def on_chain_start(
        self, serialized: dict[str, Any] | None, inputs: Any, *, run_id: UUID,
        metadata: dict[str, Any] | None = None, **kwargs: Any,
    ) -> Any:
        """供 LangChain 的节点开始事件调用，复制元数据并关联线程而不改写原配置。"""

        trace_metadata = dict(metadata or {})
        thread_id = trace_metadata.get("thread_id")
        if thread_id:
            trace_metadata["langfuse_session_id"] = str(thread_id)
        return super().on_chain_start(
            serialized, inputs, run_id=run_id, metadata=trace_metadata, **kwargs,
        )


class LangfuseTracing:
    """由 app.py 持有 SDK 生命周期，并为三个公开图添加统一观测能力。"""

    def __init__(self, settings: AppSettings) -> None:
        """消费已验证配置初始化独立 SDK；关闭时不创建客户端或发送网络请求。"""

        self._client: Langfuse | None = None
        self._public_key = settings.langfuse_public_key.strip()
        if not settings.langfuse_enabled:
            logger.info("%s Langfuse 未启用。", log_title("初始化", "Langfuse"))
            return
        privacy = LangfusePrivacyFilter(
            capture_content=settings.langfuse_capture_content,
            secrets=[
                settings.langfuse_secret_key.get_secret_value(),
                settings.langsmith_api_key or "",
                settings.master_llm.api_key or "",
                settings.specialist_llm.api_key or "",
                settings.scheduler_langgraph_api_key or "",
            ],
        )
        # 独立 provider 避免接管 LangSmith 或 LangGraph Server 的全局 OTel 导出器。
        # SDK 会先处理媒体再执行 mask；固定禁用自动上传，避免截图绕过正文过滤。
        os.environ["LANGFUSE_MEDIA_UPLOAD_ENABLED"] = "false"
        self._client = Langfuse(
            public_key=self._public_key,
            secret_key=settings.langfuse_secret_key.get_secret_value(),
            base_url=settings.langfuse_base_url.rstrip("/"),
            timeout=5,
            tracing_enabled=True,
            tracer_provider=TracerProvider(),
            mask=privacy.mask_data,
            mask_otel_spans=privacy.mask_export,
        )
        logger.info(
            "%s Langfuse 已初始化 capture_content=%s；后台批量上报，不改变 LangSmith 配置。",
            log_title("初始化", "Langfuse"), settings.langfuse_capture_content,
        )

    def instrument_graph(self, graph: Any, *, graph_id: str) -> Any:
        """供 app.py 为已编译图增加可继承回调，保持 Server 所需的图类型与持久化能力。"""

        if self._client is None:
            return graph
        return graph.with_config({
            "callbacks": [ProjectLangfuseCallback(public_key=self._public_key)],
            "metadata": {"graph_id": graph_id},
        })

    def shutdown(self) -> None:
        """供应用关闭阶段排空 SDK 队列；导出失败只记录异常类型，避免泄露凭据。"""

        if self._client is None:
            return
        try:
            self._client.shutdown()
        except Exception as exc:  # noqa: BLE001
            logger.warning(
                "%s Langfuse 关闭失败 error_type=%s。",
                log_title("结束", "Langfuse"), type(exc).__name__,
            )
        finally:
            self._client = None

    def install_lifespan(self, app: Any) -> None:
        """由 app.py 扩展既有 HTTP lifespan，让 Server 正常退出时完成上报。"""

        if self._client is None:
            return
        original_lifespan = app.router.lifespan_context

        @asynccontextmanager
        async def tracing_lifespan(application: Any):
            """保留原应用生命周期，由 Server 退出流程触发后台导出收尾。"""

            try:
                async with original_lifespan(application) as state:
                    yield state
            finally:
                await asyncio.to_thread(self.shutdown)

        app.router.lifespan_context = tracing_lifespan
