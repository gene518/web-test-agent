# AGENTS.md

> **注意：后续所有交互请使用中文。**

## 1. 文档定位

- 本文档是整个仓库唯一的项目级操作规范，适用于所有代码、配置、测试、文档、部署和 Git 协作操作。
- 所有参与本仓库的开发者和 AI Agent 都必须在开始任务前阅读并遵守本文档；需要新增或调整规范时，只修改本文档。
- 项目规则只维护在本文档，禁止新增重复的项目规则文件，避免规范分叉。
- 当前主要实现目录是后端 `web-agent/` 和桌面客户端 `web-agent-client/`；新增实现应放到对应职责目录。
- 本文档承载开发规则、协作约束和工程实现边界；根目录 README、各子项目 README 和 PRD 负责补充项目介绍、运行命令及产品现状。它们与本文档的规则发生冲突时，以本文档为准。

## 2. 文档同步

- 任何代码改动都必须把文档更新视为同一任务的一部分，不要有意保留“代码已变、文档未变”的状态。
- 影响目录结构、运行方式、核心文档职责、关键实现边界的修改，必须同步更新对应根目录文档，例如 `AGENTS.md`、`PRD-当前实现需求总结.md`，以及仓库中实际存在的 README。
- 新增类、节点、Agent、工具、配置字段时，必须同步更新根目录 README、PRD 或开发规范中受影响的部分；README 只负责目录结构与运行架构这类工程全貌信息，开发约束一律落到本开发规范里。
- 如果项目接入或调整 `LangGraph` 本地开发方式，需同步维护 `web-agent/langgraph.json`、环境变量模板和对应使用说明。

## 2.1 环境变量维护

- `web-agent/.env` 是项目环境变量的唯一配置源；新增或调整配置键时，必须先更新该文件，并按当前分组结构放到正确位置。
- `web-agent/.env.example` 只作为脱敏镜像和分发模板使用；完成本地验证后，必须把同名配置同步到该文件，并移除真实密钥、令牌和私有地址等敏感信息。
- 禁止只改 `web-agent/.env.example` 而不改 `web-agent/.env`；两者的配置键集合、顺序、分组标题和注释说明都必须以 `web-agent/.env` 为准保持一致。
- 涉及环境变量的开发任务，只有在 `web-agent/.env` 与 `web-agent/.env.example` 已同步更新并完成配置加载验证后才算完成；只修改其中任意一个文件不得交付。
- 启动脚本相关配置，例如 `START_FORCE_SETUP`、`START_INSTALL_PLAYWRIGHT_BROWSERS`、`BACKEND_PORT`，也统一维护在 `web-agent/.env`，不要再为 `start/` 目录单独维护配置副本。

## 3. 目录与变更策略

- 优先复用现有目录和模块，不要为了局部需求随意新增文件夹、脚本或文档副本。
- 新增文件前先阅读相关目录、相邻模块和现有文档，确认当前结构无法承载该改动；新增后保持职责单一、命名明确。
- 当前项目仅由用户本人使用。新增或修改功能时，如果方案涉及保留旧配置、旧接口、旧数据格式、旧行为或迁移路径，不得默认增加兼容层，必须先向用户明确询问本次是否需要兼容；只有用户确认需要时，才明确兼容对象、范围和移除条件并实现最小兼容逻辑，否则以当前目标架构为准直接替换，并同步删除已被取代的代码、配置、测试和文档，避免低价值兼容代码持续增加项目复杂度。仅修改内部实现且不改变现有配置、接口、数据或可观察行为时，不触发兼容性询问。
- 功能进入主线前必须端到端闭环：界面、业务逻辑、数据边界、安全控制、失败处理、运维方式和验证缺一不可。禁止用按钮、占位接口、模拟状态或只覆盖成功路径的流程冒充功能完成；无法在当前任务内达到可用标准时，应缩小范围或不实现，并同步删除无消费者的半成品代码。
- 对于目录约定、命名约定、输出格式、阶段收尾顺序这类问题，如果评估可通过提示词或规范文档约束达到约 90% 的效果，默认优先修改提示词或文档，不优先改服务端代码；只有当提示词已证明无法稳定收敛，或问题涉及安全、权限、强校验、数据一致性时，才升级为代码改动，避免引入冗余实现。
- 本地 `.venv`、`uv`、`watchfiles`、`uvicorn` 启动异常，默认先按环境问题处理，不得优先通过修改业务代码、增加启动补丁或兼容异常虚拟环境结构来绕过。

## 4. Agent 与 Prompt 开发约束

- 用户已经维护好的 Agent 提示词文件默认视为只读资产；未经用户明确允许，不得修改这些提示词内容。
- 所有新增提示词必须放在对应 Agent 的 `prompts/` 目录中维护，不允许把完整提示词直接写进 Python 代码。
- 每个 Agent 的主提示词文件名应尽量直接使用节点名，例如 `plan.py`、`generator.py`、`healer.py`，避免继续扩散含义过泛的 `system.py`。
- `Master` 的业务参数抽取必须以模型结构化输出为准；禁止使用正则、关键词扫描或手工拼接去补齐 `project_name`、`url` 等业务参数来掩盖模型抽取问题。抽取不稳定时，应优先优化提示词、补参上下文和模型输入。
- `ask_params` 之后的补参续聊，必须把上一轮 state 至少包含 `agent_type`、`extracted_params`、`missing_params`、`routing_reason` 传回 `Master` 作为上下文；禁止在代码里手工 merge 上一轮参数，再把结果冒充为本轮模型抽取结果。
- Specialist（Plan / Generator / Healer）保持「Agent 只做静态配置 + 入口」的分层：`*_agent.py` 只承担参数校验、workspace 解析、运行时上下文 prompt、写权限等静态职责；事件流监听、工具状态机、产物抽取等运行期逻辑统一放到同目录下的 `runtime.py` 里（例如 `PlanRuntimeHelper`、`GeneratorRuntimeHelper`、`HealerRuntimeHelper`）。新增 Specialist 时按这个约定命名，避免 Agent 类继续同时承担"配置 + 运行时循环"两件事。
- Specialist 的运行期输入规范化、workspace 边界校验、浏览器关闭异常识别等共用能力统一放在 `helpers/specialist_helpers/`：使用 `normalize_runtime_text`、`normalize_string_list`、`resolve_workspace_scoped_files`、`bundled_demo_template_dir` 与 `is_expected_browser_close_error`，不要在各 Specialist 中重复实现。
- OpenAI 通道统一使用 Responses API，即使配置中转站 `BASE_URL` 也不自动降级为 Chat Completions。推理强度由对应角色的 `REASONING_EFFORT` 明确配置，`THINKING` 保持 `auto`；不支持的模型或参数必须通过配置校验或上游错误暴露。
- Responses 模型历史必须保留推理项、函数调用及工具结果供后续回放；用户展示内容从原始消息生成副本，仅提取可见文本和工具结果。禁止把展示裁剪、脱敏后的副本写回模型历史，或依赖上游响应 ID 替代 LangGraph 的本地上下文。
- 各 Agent 的模型创建统一经过 `model/factory.py`；OpenAI 初始系统指令在请求副本中转成原生 `instructions`，不要在各 Agent 单独拼接或重复发送这些指令。
- MCP 工具的业务规则（例如 Playwright 的 `planner_save_plan` 路径校验和缺父目录重试）统一通过 provider 的 `post_process_tool` 钩子实现，不要写到 `MCPToolsManager` 及 `tools/mcp_tool_adapter.py` 这一通用编排层里（前者管会话生命周期，后者管工具转换和错误包装）。新增类似需求时，在对应 provider 目录下新建业务包装模块（例如 `tools/playwright/planner_save_plan_wrapper.py`）。

## 5. 代码可维护性与日志

- 所有新增或修改的类、方法、关键参数和重要逻辑块都应补充清晰注释或 docstring，默认按 Python 与 Agent 初学者也能读懂的标准编写。
- 项目内新增或修改的说明性备注、代码注释和 docstring 必须使用中文表达；技术专有名词、类名、方法名、配置键、文件路径可以保留原文，但解释文字不得写成英文句子。
- 类与方法的备注必须说明三个重点：当前类或方法的作用是什么、主要由谁调用或消费、最终要达成什么目的；不要只重复名称本身。
- 所有使用 Pydantic `Field(...)` 定义的字段都必须提供清晰的 `description`，解释字段含义、用途和使用场景。
- 类似 `get_settings()`、`MasterAgent(settings)`、`build_web_autotest_agent_workflow()` 这类对初学者不直观的内部调用，应在附近补充简短注释，说明作用和后续消费方。
- 变量命名必须带清晰语义后缀：Agent 实例统一使用 `*_agent`，模型或结构化输出 Runnable 统一使用 `*_model`，避免 `agent`、`classifier` 这类过短名字。
- 文件命名不能只描述“它是什么”，还必须说明“它是谁的什么”；例如不要使用缺少归属的 `graph.py`、`workflow.py`，应使用 `master_graph.py`、`web_autotest_agent_workflow.py` 这类有业务归属和职责边界的命名。
- 单个类实现不得超过 500 行；逻辑变重时优先拆成辅助函数、模块或子组件，而不是继续堆积在同一个类里。
- 项目关键路径必须打印日志，至少覆盖配置加载、模型初始化、图构建、节点入参、节点出参、条件边路由、MCP 连接、工具事件、阶段完成状态与缓存命中。日志标题统一使用 `【阶段@@环节】` 格式，例如 `【初始化@@配置加载】`、`【执行@@节点入参】`。

## 6. Git 与协作规范

- `main` 是仓库唯一的长期分支和可发布分支。
- 未经用户针对当前任务明确授权，不创建或推送其他分支。
- Codex 管理的 worktree 必须保持 detached HEAD；完成工作后使用 Handoff 将结果移回本地 `main`，不要使用 “Create branch here”。
- 重要里程碑在 `main` 上使用 annotated tag 记录，不通过保留分支替代。
- 删除已有分支前，必须先比较该分支与 `main` 的提交和文件树；只带回未重复且仍然相关的变更。发生架构冲突时，保留当前 `main` 的设计和用户工作区改动。
- GitHub 仓库必须保持 Dependabot 自动安全更新关闭。`.github/dependabot.yml` 只负责关闭版本更新 Pull Request，仓库设置也必须同步关闭自动安全更新，两者缺一不可。
- 禁止强制推送 `main`，禁止改写已经发布的 tag。

## 7. 验证规范

- 将集成变更提交到 `main` 前，必须执行根目录 README、`web-agent/README.md` 和 `web-agent-client/README.md` 中记录的检查；按变更范围执行其中适用的全部后端、客户端、Rust、端到端测试、构建和安全检查。
- 验证命令、环境前提或构建流程发生变化时，必须同步更新对应 README，并同时更新本文档中受影响的规范。
