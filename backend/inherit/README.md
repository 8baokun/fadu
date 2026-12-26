# 课程代码复用说明（inherit）

本目录的 4 个模块来自《智能体基础》实验 16 课程项目 `ch06-review-agent/src/inherit/`，
按「课程代码复用与自主开发」要求保留来源与个人修改记录。

| 文件 | 来源 | 保留内容 | 个人修改 |
|---|---|---|---|
| `utils/retry.py` | 实验 16 `inherit/utils/retry.py` | `@retry` 装饰器、固定延迟退避、异常忽略列表 | 无，原样沿用；用于 `web_search` 的 Tavily 网络请求 |
| `prompt/prompt_manager.py` | 实验 16 `inherit/prompt/prompt_manager.py` | Jinja2 模板加载、缓存、`render()` 接口 | 无，原样沿用；模板目录指向 `backend/prompts/` |
| `memory/preference_memory.py` | 实验 16 `inherit/memory/preference_memory.py` | `PreferenceEntry` / `PreferenceStore` / `PreferenceMemory` 与 JSON 持久化 | 无，原样沿用；由 `agent/memory.py` 包装兼容法度旧 API |
| `llm/tool_registry.py` | 实验 16 `inherit/llm/tool_registry.py` | `ToolDef` / `ToolRegistry`、注册→Schema→执行全流程 | 去除 `openai` SDK 的类型注解硬依赖，以 `dict[str, Any]` 替代 `ChatCompletionToolParam`，保持零 SDK 依赖 |

配套的 Jinja2 模板位于 `backend/prompts/memory/conversation/`：
- `summary.j2`：由课程「数字分身」模板改写为法律报告追问语境（个人修改）；
- `compression.j2`：由课程模板改写，保留任务编号、法条序号与风险条款（个人修改）。

**调用位置**：
- `agent/tools.py`：`ToolRegistry` 注册 9 个法律工具、`ToolDef.to_openai_tool()` 生成 Function Calling schema、`@retry` 包裹 `_tavily_post()`；
- `agent/memory.py`：`PromptManager.render()` 渲染会话摘要与压缩提示词、`PreferenceMemory` 持久化用户审查偏好。

**自主实现部分**（不在本目录）：`agent/react.py`（ReAct 循环与直播回调）、
`agent/planner.py`（场景×介入度矩阵排班）、`agent/orchestrator.py`（四专家并行、质量校验与知识候选）、
`agent/experts.py` / `prompts.py` / `tools.py`（法律业务规则与 9 个法律工具）、
`db.py`、`main.py`、`frontend/`。
