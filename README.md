# 合同审核助手（法度）v3.1

![Python](https://img.shields.io/badge/Python-3.13+-blue?logo=python&logoColor=white)
![FastAPI](https://img.shields.io/badge/FastAPI-0.115+-009688?logo=fastapi&logoColor=white)
![SQLite](https://img.shields.io/badge/SQLite-WAL-003B57?logo=sqlite&logoColor=white)
![JavaScript](https://img.shields.io/badge/JavaScript-ES2020+-F7DF1E?logo=javascript&logoColor=black)
![WebSocket](https://img.shields.io/badge/WebSocket-实时事件-010101?logo=websocket)
![License](https://img.shields.io/badge/License-MIT-green)
![Version](https://img.shields.io/badge/version-3.1-orange)

**合同审核助手**是一个面向商事合同的审核智能体。提交一份合同（或合同节选）并说明我方立场后，总管智能体先做排班，四位法律专家智能体按「专家 × 介入度」矩阵**并行**用 ReAct 方式审查（思考—调工具—看观察），最后由总管综合集成，出具带程序化质量校验的《综合审核意见》，支持下载、驳回重跑与基于报告的多轮追问。

> **当前版本范围**：仅开放「合同审核」一个场景（`SCENARIOS = {"contract": "合同审核"}`）。上会议题审核、制度审核、诉讼应对在首页「功能进度」表与场景选择页中列出，但标注「待开发 · 敬请期待」且不可选，后端也会拒绝未知场景的任务。
> **必须接入大模型**：未配置有效 API Key 时服务可以启动、可以浏览历史任务，但运行、重跑、追问都会被拒绝（HTTP 409）。本版本没有离线 Mock 演示，报告也不含置信度评分。

## 快速开始

**环境要求**：Windows / macOS / Linux，Python 3.13（在 Python 3.13.14 上实测），无需 Node.js、无需构建。

```bash
# 1. 安装依赖（仅首次）
pip install -r backend/requirements.txt

# 2. 启动 Web 服务
cd backend 
python main.py
```

浏览器打开 <http://127.0.0.1:8642>。

**接入大模型（必填，三选一）**：

1. 网页右上角「⚙ 设置」→ 填入 API Key（默认端点为 DeepSeek `https://api.deepseek.com`，模型 `deepseek-chat`，也可改为其他 OpenAI 兼容端点）→ 保存即写入 `backend/config.yaml` 并热重载；
2. 复制 `backend/config.yaml.example` 为 `backend/config.yaml`，填写 `llm.api_key`；
3. 设置环境变量 `AGENT_LLM_API_KEY`（优先级高于配置文件）。

未接入时：顶栏状态徽章显示「未接入大模型」，页面加载时给出提示；向导最后一步才会拦截并打开设置窗口；`/api/health` 返回 `llm_ready: false`。

## 使用流程

1. **工作台**：顶部是功能进度表（合同审核已上线，其余三项待开发）；「发起一项合同审核任务」进入三步向导 —— 选场景（仅合同审核可选）→ 填标题与任务说明（**均为必填**，前端拦截空值）、上传或选择合同材料（**选填**，未上传时报告中相关结论会标注为假设并提示人工核实）→ 确认创建。注：必填校验仅在前端实现，直接调用 `POST /api/tasks` 时后端只强制标题非空。
2. **任务详情**：左侧办案进程时间线（排班 → 专家审查 → 综合集成 → 完成）与实时事件；中间是综合审核意见与专家分报告（可展开查看每步 ReAct 轨迹：Thought / Action / Observation）；右侧为任务信息、材料清单、报告追问、质量反馈。
3. **驳回重跑**：填写驳回意见后重跑，意见会注入专家提示词重新排班审查；**追问**：基于已生成的报告继续提问，可继续调用感知工具，对话记入该任务的会话记忆。
4. **专家团队**：查看四位专家的职责卡、方法论、交付物与工具授权。
5. **知识库**：审核完成后系统自动提炼知识候选（candidate），人工确认后才正式入库（confirmed）并被后续任务检索；手动入库直接为 confirmed，也可驳回。

## 专家团队与矩阵调度

| 角色 | 定位 | 职责要点 | 工具授权（数量） |
|------|------|---------|-----------------|
| **总管**（编排器） | 排班 · 集成 · 校验 | 专家排班、分报告综合集成、四类质量校验、报告追问、知识候选提炼 | 不直接办案 |
| **法律分析师** `legal` | 法律内核 | 法律关系定性与争点排序、合同条款五阶段审查、效力与责任分析、风险分级 | 8 个：`get_task` `list_task_files` `get_material_text` `search_regulations` `web_search` `search_knowledge` `recall_case_memory` `save_case_memory` |
| **法规校验师** `regulator` | 规范依据 | 法条检索与原文核验、效力层级判断、时效性与新旧法替代核验 | 7 个：感知 + 检索类 + `web_search` + `recall_case_memory`（无 `save_case_memory`） |
| **生态分析师** `eco` | 交易环境 | 政治/经济/科技/环境/社会五系统扫描，识别商业可行性与监管风险 | 7 个：感知 + 检索类 + `web_search` + `task_stats`（无案例记忆工具） |
| **制度审核师** `reviewer` | 合规程序 | 签约程序合规、企业合同管理制度衔接、审批链与台账要求 | 7 个：同法规校验师 |

**介入度（weight）→ ReAct 步数上限**：`core` 8 步 / `primary` 6 步 / `support` 4 步；`none` 不启动，直接记为 `skipped`。

**合同审核默认排班模板**（`prompts.DEFAULT_PLAN["contract"]`）：法律分析师 `core`、法规校验师 `primary`、生态分析师 `primary`、制度审核师 `support`。

**排班流程**（`agent/planner.py`）：把任务标题、场景、描述交给 LLM，要求只输出 JSON 数组；解析时剥离代码围栏、过滤越界的专家 key 与权重、同一专家只留首次出现，并补齐漏掉的专家为 `none`。若输出非法、全为 `none` 或解析失败，回退到合同审核模板。排班结果带 `source`（`llm` 或 `template`）写入任务并展示在报告头部。排班只决定「谁介入、多深、重点是什么」，不做法律判断。

## 任务模型

**状态机**：

```
draft → planning → executing → synthesizing → ready → archived
                                      │
                        驳回重跑：ready → planning（带 feedback）
任一情况：全部介入专家失败 → failed
```

- `planning`：总管排班；`executing`：介入专家线程池并行执行（`max_workers = min(4, 介入人数)`）；`synthesizing`：质量校验 + 集成意见 + 报告装配 + 知识候选提炼；`ready`：报告可读可下载。
- 单专家失败不拖垮整任务，失败原因写入该专家运行记录；仅当所有介入专家都失败时任务置 `failed`。
- 运行中或已归档的任务不能再次触发（409）；归档后需新建任务重办。

**质量校验（程序化，写入报告头部）**：

| 校验项 | 判定依据 |
|--------|---------|
| 事实校验 | 已解析入感知链的材料数量；无材料时提示全部结论须人工核实事实 |
| 法律校验 | 本任务是否实际调用过 `search_regulations`（未调用则标记「法律依据未过核验闸」） |
| 风险校验 | 哪些专家分报告中出现了风险分级标记（🔴/🟡/🟢） |
| 格式校验 | 介入专家是否全部产出了分报告 |

**报告结构**：`质量校验（程序化）` → `综合集成意见` → `专家分报告附录（按介入深度 core→primary→support 排序）` → 免责尾注。报告不设置信度字段。

**知识两级回写**：任务完成后 LLM 从综合报告中提炼候选（最多 4 条，字段为 `kind / title / content`），写入 `knowledge` 表并置为 `candidate`；用户在知识库页确认后变 `confirmed`，驳回可打回 `candidate`。知识类型 5 类：案例经验 / 审查偏好 / 风险条款库 / 审核清单 / 常见问题。

**三类记忆**：

- **会话记忆**（`ConversationMemory`，键为 `task-{id}`）：供报告追问使用，最多保留 12 轮、约 2500 token 的滑动窗口，超出时用课程 `PromptManager` 渲染 Jinja2 模板对较早对话做 LLM 摘要压缩，摘要最多保留后 1200 字符；
- **案例记忆**（`CaseMemory`）：通过 `save_case_memory` 工具写入 `data/agent_memory/cases.jsonl`，`recall_case_memory` 按关键词加权召回（仅法律分析师与法规校验师/制度审核师授权）；
- **偏好记忆**（`PreferenceMemory`，复用课程模块）：经 `/api/memory/preferences` 维护「主题 + 偏好」，运行时按任务标题与描述的相关性取最多 3 条，注入专家 system prompt。

## 核心实现

- **ReAct 循环**（`agent/react.py`）：由 OpenAI Function Calling 驱动。模型返回 `tool_calls` 即执行工具，观察结果以 `role=tool` 回填并按顺序上限继续；模型不再调用工具即输出正文。步数耗尽后去掉工具，追加提示强制收口成文（`truncated=true`）。每步记录轨迹 `{step, thought, action, args, observation, ts}`（观察摘要截断 800 字符）落库到 `expert_runs.trace_json`，前端可逐步回放。工具参数做容错修复（尾逗号、截断补花括号）。
- **工具调用**（`agent/tools.py`）：9 个工具通过课程 `ToolRegistry` 注册并生成 Function Calling schema：`get_task`、`list_task_files`、`get_material_text`、`search_regulations`、`web_search`、`search_knowledge`、`recall_case_memory`、`task_stats`、`save_case_memory`。工具异常转为观察文本回填，不中断循环。`web_search` 调用 Tavily Search API（未配置 Key 时返回「不可用」观察，提示词禁止假装检索过），请求用课程 `@retry` 包裹。
- **内置法条库**（`tools.REGULATIONS`）：离线 15 条（民法典 7 条、劳动合同法 3 条、公司法 1 条、民事诉讼法 1 条、仲裁法 1 条、招标投标法 1 条、建筑法 1 条），检索返回时附免责说明：正式引用前须经权威数据库核验效力状态。
- **提示词工程**（`agent/prompts.py`）：集中管理共同守则 `CHARTER`（7 条：感知先行、法条来源与核验标注、不越权、统一风险分级、Markdown 分节、AI 免责、联网检索纪律）、四位专家系统提示词、排班/集成/追问/知识提炼提示词、任务用户模板与驳回意见块；`render()` 负责把偏好记忆注入专家提示词。防幻觉措施落在可执行约束上：未核实信息只能作为假设并标注、法条必须写条号与核验状态、免责尾注随报告固定输出。
- **并行编排**（`agent/orchestrator.py`）：线程池并行执行各专家的 ReAct，事件经 WebSocket 实时广播；随后做程序化质量校验、截取各分报告前 3000 字交总管集成（输出六节：核心结论 / 决策建议 / 风险矩阵 / 分歧取舍 / 质量校验 / 知识候选）、装配报告并提炼知识候选。
- **模型客户端**（`agent/llm.py`）：仅用 Python 标准库 `urllib` 直连 OpenAI 兼容接口，零新增三方依赖；对 429/500/502/503 重试一次；未接入大模型时 `get_llm()` 直接抛出 `LLMError`。
- **上传解析**（`db._try_parse_text`）：支持 `.txt/.md/.csv/.log/.json/.py`（UTF-8/GBK 尝试解码）与 `.docx`（解压读取 `word/document.xml` 提取段落文本）；单文件上限 20MB；解析状态 `pending/parsed/failed`，服务启动时自动重试历史失败材料。
- **访问控制**（`main.GuardMiddleware`）：本期无账号体系。未设置 `FADU_API_KEY` 时仅放行本机（127.0.0.1 / ::1 / localhost）；设置后 `/api` 需请求头 `X-API-Key`，`/ws` 需查询参数 `?api_key=`。

## 数据模型（SQLite，6 张表）

| 表 | 内容 |
|----|------|
| `tasks` | 任务主表：标题、场景、状态、任务描述、驳回意见、排班 JSON |
| `files` | 上传文件：文件名、大小、解析状态、摘录、字数 |
| `task_files` | 任务与材料的挂接关系 |
| `expert_runs` | 每位专家的运行记录：介入度、分工重点、状态、分报告、ReAct 轨迹、轮数、使用过的工具 |
| `final_reports` | 综合审核意见正文与程序化校验 JSON |
| `knowledge` | 知识库条目：类型、标题、内容、来源任务、状态（candidate/confirmed/rejected） |

数据库文件 `data/dalisi.db`（WAL 模式），运行时自动创建；不入库。

## 接口一览（25 个 REST + 1 个 WebSocket）

| 方法 | 路径 | 说明 |
|------|------|------|
| GET | `/api/health` | 健康检查：名称 / 版本 / `llm_ready` |
| GET | `/api/config` | 读取运行状态、场景字典、状态标签、知识类型 |
| POST | `/api/config` | 写入配置并热重载 |
| GET | `/api/stats` | 任务 / 材料 / 知识聚合统计 |
| GET | `/api/experts` | 专家编制：职责卡、工具授权、介入度步数 |
| GET | `/api/tasks` | 任务列表（可按状态过滤） |
| POST | `/api/tasks` | 创建任务（场景必须为 `contract`） |
| GET | `/api/tasks/{id}` | 任务详情 + 专家运行（含轨迹）+ 材料 + 报告元信息 |
| POST | `/api/tasks/{id}/run` | 启动运行（未接入大模型 409；运行中/已归档 409） |
| POST | `/api/tasks/{id}/rerun` | 带驳回意见重跑（未接入大模型 409） |
| POST | `/api/tasks/{id}/archive` | 归档（运行中 409） |
| GET | `/api/tasks/{id}/report` | 综合审核意见正文 |
| GET | `/api/tasks/{id}/report/download` | 下载 Markdown 报告 |
| POST | `/api/tasks/{id}/ask` | 基于报告追问（未接入大模型 409） |
| GET | `/api/tasks/{id}/memory` | 会话记忆可视化（窗口 / 摘要） |
| POST | `/api/files` | 上传文件并尝试解析 |
| GET | `/api/files` | 文件库列表 |
| POST | `/api/tasks/{id}/files` | 上传并直接挂接到任务 |
| POST | `/api/tasks/{id}/files/attach` | 将已有文件挂接到任务 |
| GET | `/api/knowledge` | 知识列表（可按状态过滤） |
| POST | `/api/knowledge` | 手动入库（直接 confirmed） |
| POST | `/api/knowledge/{kid}/status` | 确认入库 / 驳回 |
| GET | `/api/memory/cases` | 案例记忆列表 |
| GET | `/api/memory/preferences` | 偏好记忆读取 |
| POST | `/api/memory/preferences` | 偏好记忆写入 |
| WS | `/ws` | 实时事件：`hello`（版本、`llm_ready`）、`task_update`、`expert_status`、`react_step`、`ask_step`、`run_done`、`run_error` |

前端 WebSocket 断线自动重连；事件以非阻塞方式在线程与事件循环之间广播。

## 环境变量

| 变量 | 默认值 | 说明 |
|------|--------|------|
| `AGENT_LLM_API_KEY` | （空） | 大模型 Key，覆盖 `config.yaml` 的 `llm.api_key`；为空则不允许运行任务 |
| `AGENT_LLM_BASE_URL` | `https://api.deepseek.com` | OpenAI 兼容端点 |
| `AGENT_LLM_MODEL` | `deepseek-chat` | 模型名 |
| `TAVILY_API_KEY` | （空） | Tavily 联网检索 Key（选填），开启 `web_search` 工具 |
| `FADU_API_KEY` | （空） | 设置后 `/api` 与 `/ws` 需要鉴权；未设置仅允许本机访问 |

优先级：环境变量 > `backend/config.yaml` > 内置默认值。Key 为空或仍是占位符（`sk-...`、`sk-xxxx`、`your-`、`填写`、`replace` 开头）一律视为未配置。

## 目录结构

```
代码/
├── backend/
│   ├── main.py                 # FastAPI 入口：25 REST + 1 WS、访问守卫、事件广播、静态托管
│   ├── db.py                   # SQLite 数据层（6 表）、文件解析、CRUD
│   ├── config.yaml.example     # 配置样例（config.yaml 需自行复制填写，不入库）
│   ├── requirements.txt        # fastapi>=0.115.0, uvicorn[standard]>=0.32.0, pydantic>=2.10.0, jinja2>=3.1.0, python-multipart>=0.0.9（文件上传表单必需）
│   ├── agent/
│   │   ├── config.py           # 配置加载（env > yaml > 默认）与 llm_ready 判定
│   │   ├── llm.py              # OpenAI 兼容客户端（urllib），未接入时拒绝调用
│   │   ├── prompts.py          # 共同守则、四专家、排班/集成/追问/知识提炼提示词
│   │   ├── tools.py            # 9 个工具（课程 ToolRegistry 注册）+ 15 条内置法条
│   │   ├── react.py            # ReAct 循环与轨迹记录
│   │   ├── memory.py           # 会话 / 案例 / 偏好三类记忆
│   │   ├── experts.py          # 专家编制：职责卡、工具授权、介入度步数
│   │   ├── planner.py          # 排班：LLM JSON 容错解析 → 模板回退
│   │   └── orchestrator.py     # 编排：并行专家 → 集成 → 质量校验 → 知识候选 → 追问
│   ├── inherit/                # 复用课程实验 16 的 4 个基础模块（见 inherit/README.md）
│   │   ├── llm/tool_registry.py         # ToolDef / ToolRegistry
│   │   ├── utils/retry.py               # @retry 固定延迟退避
│   │   ├── prompt/prompt_manager.py     # Jinja2 模板加载与渲染
│   │   └── memory/preference_memory.py  # 偏好记忆持久化
│   └── prompts/memory/conversation/     # 会话摘要/压缩 Jinja2 模板
├── frontend/                   # 原生 JS 单页应用（零构建）
│   ├── index.html              # 工作台 / 任务详情 / 专家团队 / 知识库 / 设置弹窗
│   ├── app.js                  # hash 路由、WS 消费、三步向导、拖拽上传、Markdown 渲染
│   └── style.css               # 玄青底 · 朱砂 · 鎏金配色
├── data/                       # 运行时生成：dalisi.db、uploads/、agent_memory/（不入库）
├── .gitignore
└── README.md
```

## 课程代码复用

`backend/inherit/` 保留课程实验 16 `ch06-review-agent/src/inherit/` 的 4 个模块：

| 模块 | 用法 | 修改 |
|------|------|------|
| `ToolRegistry / ToolDef` | 注册 9 个工具、生成 Function Calling schema、统一执行 | 去掉对 `openai` SDK 的类型注解依赖 |
| `@retry` | 包裹 `web_search` 的 Tavily HTTP 请求 | 原样沿用 |
| `PromptManager` | 渲染会话摘要/压缩模板 | 原样沿用；模板目录指向 `backend/prompts/` |
| `PreferenceMemory` | 持久化审查偏好 | 原样沿用；由 `agent/memory.py` 包装适配 |

两个 Jinja2 模板（`summary.j2`、`compression.j2`）由课程模板改写为合同审核语境。ReAct 循环、排班、并行编排、质量校验、法律工具与业务提示词、SQLite 数据层、WebSocket 与前端为自主实现。详见 `backend/inherit/README.md`。

## 实测记录

在 Windows 11 / i5-1135G7 / 16 GB / Python 3.13.14 环境下，以一份 5980 字的「旧电脑回收」合同（任务 T20261226-001）实测：

- 排班来源为 LLM 规划；四位专家均介入，ReAct 轮数分别为法律分析师 8 轮、法规校验师 6 轮、生态分析师 4 轮、制度审核师 4 轮；
- 法律分析识别为买卖 + 服务混合合同，引用《民法典》第 595 条并标注「内置待复核」；
- 审核完成后生成 4 条知识候选：风险条款库 2 条（数据销毁专项条款必备要素、所有权与风险转移节点条款）、审核清单 2 条（处置方资质与固废处置程序核查清单、付款开票顺序与多方主体拆分核查）。

## 已知边界

- 内置法条库为离线演示数据（15 条），仅覆盖常见合同/劳动/公司/程序问题，不能替代权威法源；`web_search` 需配置 Tavily Key，未配置时联网类结论会标注未经核验。
- 材料解析只支持纯文本类与 `.docx`，不解析 PDF、图片与扫描件；无 OCR。
- 单一场景（合同审核）；无账号体系与多用户隔离；任务存储在本地 SQLite。
- AI 产出为辅助参考，不构成正式法律意见，报告结论须人工复核。

## 版本历史

| 版本 | 变更 |
|------|------|
| **v3.1** | 收敛为「合同审核助手」：仅保留合同审核场景，其余场景列为待开发不可选；强制接入大模型（移除 Mock 与演示脚本）；移除置信度评分；场景页保留四个业务场景但仅合同审核可选 |
| v3.0 | 重构为「法度 · 法律决策支持平台」：总管 + 四专家矩阵并行、任务状态机与驳回重跑、知识两级确认、三类记忆、WS 实时事件 |
| v2.x | 智能体层（四角色链条协作、三类记忆、材料解析与文档提取） |
| v1.0 | 基础审批链与 CRUD |

## License

MIT
