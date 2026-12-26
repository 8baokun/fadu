# -*- coding: utf-8 -*-
"""合同审核助手（法度）— 后端服务（FastAPI，任务中心）

启动：
    cd backend && python main.py
    # 或 uvicorn main:app --host 127.0.0.1 --port 8642

前端由本服务托管： http://127.0.0.1:8642
WebSocket 进度事件： ws://127.0.0.1:8642/ws
  事件：task_update / expert_status / react_step / ask_step / run_done / run_error

端点分组：
  /api/health /api/config /api/stats     平台状态与设置
  /api/experts                           专家团队名册（职责卡）
  /api/tasks*                            任务中心（创建/运行/驳回重跑/报告/追问）
  /api/files*                            材料上传与解析
  /api/knowledge*                        知识库（候选→确认两级）
  /api/memory*                           案例记忆 / 偏好记忆

任务运行在后台线程执行编排器（矩阵并行），状态与事件实时落盘并经
WS 广播；同一任务运行中重复触发返回 409（幂等保护）。
大模型为必需依赖：未配置 API Key 时 health 返回 llm_ready=false，
创建运行/重跑/追问一律返回 409 并提示先到设置页接入大模型。
本期不做账号体系：默认仅允许本机访问；设置 FADU_API_KEY 环境变量后
/api 请求需携带 X-API-Key 头（WebSocket 用 ?api_key= 查询参数）。
"""
import asyncio
import os
import pathlib
import threading
import urllib.parse

from fastapi import FastAPI, File, Request, UploadFile, WebSocket, WebSocketDisconnect
from fastapi.responses import JSONResponse, Response
from fastapi.staticfiles import StaticFiles
from pydantic import BaseModel
from starlette.concurrency import run_in_threadpool
from starlette.middleware.base import BaseHTTPMiddleware

import db
from agent import config as agent_config
from agent import experts as experts_mod
from agent import llm as agent_llm
from agent import memory
from agent import orchestrator

FRONTEND_DIR = pathlib.Path(__file__).resolve().parent.parent / "frontend"
PORT = 8642
VERSION = "3.1.0"
MAX_UPLOAD = 20 * 1024 * 1024  # 单文件 20MB
_API_KEY = os.environ.get("FADU_API_KEY", "")

app = FastAPI(title="合同审核助手", version=VERSION)


# ---------- 访问守卫（本期无账号体系：本机直连 / 可选 API Key） ----------
class GuardMiddleware(BaseHTTPMiddleware):
    """FADU_API_KEY 已设置：/api 与 /ws 需带 Key；未设置：仅放行本机。"""

    async def dispatch(self, request: Request, call_next):
        path = request.url.path
        if not path.startswith("/api") and path != "/ws":
            return await call_next(request)
        if _API_KEY:
            provided = (request.query_params.get("api_key", "")
                        if path == "/ws"
                        else request.headers.get("X-API-Key", ""))
            if provided != _API_KEY:
                return JSONResponse({"ok": False, "error": "未授权：API Key 缺失或不正确"},
                                    status_code=401)
        else:
            host = request.client.host if request.client else ""
            if host not in ("127.0.0.1", "::1", "localhost"):
                return JSONResponse(
                    {"ok": False, "error": "未设置 FADU_API_KEY，仅允许本机访问"},
                    status_code=403)
        return await call_next(request)


app.add_middleware(GuardMiddleware)
db.init_db()


# ---------- 统一响应 ----------
def api_ok(data=None, **extra):
    r = {"ok": True}
    if data is not None:
        r["data"] = data
    r.update(extra)
    return r


def api_err(error: str, status: int = 400, **extra):
    r = {"ok": False, "error": error}
    r.update(extra)
    return JSONResponse(r, status_code=status)


# ---------- WebSocket 广播枢纽（编排线程 → 前端） ----------
class Hub:
    """WS 连接管理；线程安全广播（编排器在工作线程里发事件）。"""

    def __init__(self):
        self.clients: set[WebSocket] = set()
        self.loop: asyncio.AbstractEventLoop | None = None

    def bind_loop(self, loop):
        self.loop = loop

    async def connect(self, ws: WebSocket):
        await ws.accept()
        self.clients.add(ws)

    def disconnect(self, ws: WebSocket):
        self.clients.discard(ws)

    def broadcast_threadsafe(self, event: dict):
        if self.loop and self.clients:
            self.loop.call_soon_threadsafe(
                asyncio.ensure_future, self._broadcast(event))

    async def _broadcast(self, event: dict):
        for ws in list(self.clients):
            try:
                await ws.send_json(event)
            except Exception:
                self.clients.discard(ws)


hub = Hub()


@app.on_event("startup")
async def _startup():
    hub.bind_loop(asyncio.get_running_loop())
    fixed = db.reparse_failed()  # 解析器升级后历史材料自愈
    if fixed:
        print(f"[startup] 材料重解析自愈：{fixed} 个文件恢复可读")


def _on_event(kind: str, payload: dict):
    hub.broadcast_threadsafe({"type": kind, **payload})


# ---------- 任务运行守护（幂等 409） ----------
_running: set[str] = set()
_running_lock = threading.Lock()


def _start_run(task_id: str) -> bool:
    """后台线程启动编排；已在运行返回 False。"""
    with _running_lock:
        if task_id in _running:
            return False
        _running.add(task_id)

    def worker():
        try:
            summary = orchestrator.run_task(task_id, on_event=_on_event)
            hub.broadcast_threadsafe({
                "type": "run_done", "task_id": task_id,
                "knowledge_candidates": summary["knowledge_candidates"]})
        except Exception as e:  # noqa: BLE001 兜底通知前端
            hub.broadcast_threadsafe({"type": "run_error", "task_id": task_id,
                                      "error": str(e)[:300]})
        finally:
            with _running_lock:
                _running.discard(task_id)

    threading.Thread(target=worker, daemon=True, name=f"run-{task_id}").start()
    return True


# ---------- 请求模型 ----------
class TaskCreate(BaseModel):
    title: str
    scenario: str = "contract"
    brief: str = ""
    file_ids: list[str] = []


class RerunIn(BaseModel):
    feedback: str = ""


class AskIn(BaseModel):
    question: str


class KnowledgeIn(BaseModel):
    kind: str = "faq"
    title: str = ""
    content: str


class StatusIn(BaseModel):
    status: str


class PrefIn(BaseModel):
    topic: str
    preference: str


class ConfigIn(BaseModel):
    api_key: str | None = None
    model: str | None = None
    base_url: str | None = None
    tavily_api_key: str | None = None


# ================================================================ 平台
@app.get("/api/health")
def health():
    return api_ok({"name": "合同审核助手", "version": VERSION,
                   "llm_ready": agent_config.get_config()["llm_ready"]})


@app.get("/api/config")
def get_config():
    st = agent_config.status()
    st["scenarios"] = db.SCENARIOS
    st["status_labels"] = db.TASK_STATUS_LABEL
    st["knowledge_kinds"] = db.KNOWLEDGE_KINDS
    return api_ok(st)


@app.post("/api/config")
def update_config(body: ConfigIn):
    """设置页写 config.yaml（llm.api_key 为运行必需项）。"""
    cfg = dict(agent_config.get_config())
    if body.api_key is not None:
        cfg["api_key"] = body.api_key.strip()
    if body.model:
        cfg["model"] = body.model.strip()
    if body.base_url:
        cfg["base_url"] = body.base_url.strip()
    if body.tavily_api_key is not None:
        cfg["tavily_api_key"] = body.tavily_api_key.strip()
    text = (f"# 由设置页写入；llm.api_key 为运行必需项\n"
            f"llm:\n  provider: {cfg['provider']}\n"
            f"  base_url: {cfg['base_url']}\n  model: {cfg['model']}\n"
            f"  api_key: {cfg['api_key']}\n"
            f"generation:\n  temperature: {cfg['temperature']}\n"
            f"  top_p: {cfg['top_p']}\n"
            f"  max_tokens: {cfg['max_tokens']}   # 单次输出上限\n"
            f"  timeout: {cfg['timeout']}         # 单次请求超时（秒），超时/限流自动重试一次\n"
            f"tavily:\n  api_key: {cfg['tavily_api_key']}   # tvly- 开头；留空 = 关闭联网检索\n"
            f"  max_results: {cfg['tavily_max_results']}\n"
            f"  include_answer: {'true' if cfg['tavily_include_answer'] else 'false'}\n")
    agent_config.CONFIG_PATH.write_text(text, encoding="utf-8")
    agent_config.get_config(force_reload=True)
    return api_ok(agent_config.status())


@app.get("/api/stats")
def stats():
    return api_ok(db.task_stats())


# ================================================================ 专家团队
@app.get("/api/experts")
def list_experts():
    return api_ok({"roster": experts_mod.roster(),
                   "weights": experts_mod.WEIGHT_LABEL,
                   "weight_steps": experts_mod.WEIGHT_MAX_STEPS})


# ================================================================ 任务中心
def _llm_gate():
    """未接入大模型时的统一拒绝响应（返回 None 表示已接入）。"""
    if agent_config.llm_ready():
        return None
    return api_err("尚未接入大模型：请先在右上角「设置」中填写 API Key 并保存；"
                   "未接入大模型不允许运行", 409)


def _task_card(t: dict) -> dict:
    """列表卡片：任务摘要 + 专家进度摘要。"""
    runs = db.get_expert_runs(t["id"])
    active = [r for r in runs if r["status"] != "skipped"]
    return {"id": t["id"], "title": t["title"], "scenario": t["scenario"],
            "scenario_label": db.SCENARIOS.get(t["scenario"], t["scenario"]),
            "status": t["status"],
            "status_label": db.TASK_STATUS_LABEL.get(t["status"], t["status"]),
            "created_at": t["created_at"], "updated_at": t["updated_at"],
            "brief_head": (t.get("brief") or "")[:80],
            "runs": [{"expert": r["expert"], "status": r["status"],
                      "weight": r["role_weight"], "rounds": r["rounds"]}
                     for r in active],
            "running": t["id"] in _running}


@app.get("/api/tasks")
def list_tasks(status: str = None, limit: int = 50):
    return api_ok([_task_card(t) for t in db.list_tasks(status=status, limit=limit)])


@app.post("/api/tasks")
def create_task(body: TaskCreate):
    task, err = db.create_task(body.title, body.scenario,
                               body.brief, body.file_ids)
    return api_ok(_task_card(task)) if not err else api_err(err)


@app.get("/api/tasks/{task_id}")
def get_task(task_id: str):
    task, err = db.get_task(task_id)
    if err:
        return api_err(err, 404)
    runs = db.get_expert_runs(task_id)
    for r in runs:
        r.pop("id", None)
        r["name"] = (experts_mod.get(r["expert"]) or {}).get("name", r["expert"])
        r["trace_steps"] = len(r.get("trace_json") or [])
        r["trace_json"] = r.get("trace_json") or []
    report, _ = db.get_final_report(task_id)
    return api_ok({"task": task, "runs": runs,
                   "files": db.get_task_files(task_id),
                   "report_meta": {"created_at": report["created_at"],
                                   "checks": report["checks_json"]}
                   if report else None,
                   "running": task_id in _running})


@app.post("/api/tasks/{task_id}/run")
def run_task(task_id: str):
    task, err = db.get_task(task_id)
    if err:
        return api_err(err, 404)
    gate = _llm_gate()
    if gate is not None:
        return gate
    if task["status"] in ("planning", "executing", "synthesizing"):
        return api_err("任务正在运行中", 409)
    if task["status"] == "archived":
        return api_err("任务已归档，不能再次运行；如需重办请新建任务", 409)
    if not _start_run(task_id):
        return api_err("任务正在运行中（本进程）", 409)
    return api_ok({"started": True, "task_id": task_id})


@app.post("/api/tasks/{task_id}/rerun")
def rerun_task(task_id: str, body: RerunIn):
    """驳回重跑：ready 任务带驳回意见重新走矩阵。"""
    task, err = db.get_task(task_id)
    if err:
        return api_err(err, 404)
    gate = _llm_gate()
    if gate is not None:
        return gate
    if task["status"] in ("planning", "executing", "synthesizing"):
        return api_err("任务正在运行中", 409)
    if task["status"] == "archived":
        return api_err("任务已归档，不能驳回重跑；如需重办请新建任务", 409)
    if body.feedback.strip():
        db.update_task(task_id, feedback=body.feedback.strip()[:2000])
    if not _start_run(task_id):
        return api_err("任务正在运行中（本进程）", 409)
    return api_ok({"started": True, "with_feedback": bool(body.feedback.strip())})


@app.post("/api/tasks/{task_id}/archive")
def archive_task(task_id: str):
    task, err = db.get_task(task_id)
    if err:
        return api_err(err, 404)
    if task_id in _running:
        return api_err("任务运行中，不能归档", 409)
    row, err = db.update_task(task_id, status="archived")
    return api_ok(row) if not err else api_err(err)


@app.get("/api/tasks/{task_id}/report")
def task_report(task_id: str):
    report, err = db.get_final_report(task_id)
    return api_ok(report) if not err else api_err(err, 404)


@app.get("/api/tasks/{task_id}/report/download")
def download_report(task_id: str):
    report, err = db.get_final_report(task_id)
    if err:
        return api_err(err, 404)
    fname = urllib.parse.quote(f"{task_id}-综合决策意见.md")
    return Response(
        content=report["content_md"],
        media_type="text/markdown; charset=utf-8",
        headers={"Content-Disposition":
                 f"attachment; filename*=UTF-8''{fname}"})


@app.post("/api/tasks/{task_id}/ask")
async def ask_task(task_id: str, body: AskIn):
    if not body.question.strip():
        return api_err("问题不能为空")
    gate = _llm_gate()
    if gate is not None:
        return gate
    answer, err = await run_in_threadpool(
        orchestrator.followup, task_id, body.question.strip()[:1000], _on_event)
    return api_ok({"answer": answer}) if not err else api_err(err)


@app.get("/api/tasks/{task_id}/memory")
def task_memory(task_id: str):
    """任务追问的会话记忆状态（透明性：让用户看到机器记住了什么）。"""
    try:
        llm = agent_llm.get_llm()
    except agent_llm.LLMError:
        llm = None  # 未接入大模型时仅查看记忆，不触发压缩
    mem = memory.ConversationMemory(f"task-{task_id}", llm)
    return api_ok(mem.visualize())


# ================================================================ 材料
@app.post("/api/files")
async def upload_file(file: UploadFile = File(...)):
    data = await file.read()
    if len(data) > MAX_UPLOAD:
        return api_err(f"文件超过 {MAX_UPLOAD // 1024 // 1024}MB 限制", 413)
    row, err = db.save_file(file.filename or "unnamed", data)
    return api_ok(row) if not err else api_err(err)


@app.get("/api/files")
def list_files():
    return api_ok(db.list_files())


@app.post("/api/tasks/{task_id}/files")
async def attach_upload(task_id: str, file: UploadFile = File(...)):
    data = await file.read()
    if len(data) > MAX_UPLOAD:
        return api_err(f"文件超过 {MAX_UPLOAD // 1024 // 1024}MB 限制", 413)
    row, err = db.save_file(file.filename or "unnamed", data)
    if err:
        return api_err(err)
    _, err = db.attach_files(task_id, [row["id"]])
    if err:
        return api_err(err)
    return api_ok(row)


@app.post("/api/tasks/{task_id}/files/attach")
def attach_existing(task_id: str, file_ids: list[str]):
    row, err = db.attach_files(task_id, file_ids)
    return api_ok(row) if not err else api_err(err)


# ================================================================ 知识库
@app.get("/api/knowledge")
def list_knowledge(kind: str = None, status: str = None,
                   keyword: str = None, limit: int = 100):
    return api_ok(db.list_knowledge(kind=kind, status=status,
                                    keyword=keyword, limit=limit))


@app.post("/api/knowledge")
def add_knowledge(body: KnowledgeIn):
    """用户手动入库 = 直接 confirmed（机器提炼才走 candidate 两级）。"""
    row, err = db.add_knowledge(body.kind, body.content,
                                title=body.title, status="confirmed")
    return api_ok(row) if not err else api_err(err)


@app.post("/api/knowledge/{kid}/status")
def set_knowledge_status(kid: str, body: StatusIn):
    row, err = db.set_knowledge_status(kid, body.status)
    return api_ok(row) if not err else api_err(err)


# ================================================================ 记忆
@app.get("/api/memory/cases")
def case_memories():
    return api_ok(memory.list_case_memories())


@app.get("/api/memory/preferences")
def preferences():
    return api_ok(memory.list_preferences())


@app.post("/api/memory/preferences")
def add_preference(body: PrefIn):
    memory.record_preference(body.topic, body.preference, source="user")
    return api_ok(memory.list_preferences())


# ================================================================ WS
@app.websocket("/ws")
async def ws_endpoint(ws: WebSocket):
    if _API_KEY and ws.query_params.get("api_key", "") != _API_KEY:
        await ws.close(code=4401)
        return
    await hub.connect(ws)
    try:
        await ws.send_json({"type": "hello", "version": VERSION,
                            "llm_ready": agent_config.get_config()["llm_ready"]})
        while True:
            await ws.receive_text()  # 心跳/保活，内容忽略
    except WebSocketDisconnect:
        hub.disconnect(ws)
    except Exception:  # noqa: BLE001 连接层异常直接清理
        hub.disconnect(ws)


# ---------- 前端托管（最后挂载，兜底静态资源） ----------
app.mount("/", StaticFiles(directory=str(FRONTEND_DIR), html=True),
          name="frontend")


if __name__ == "__main__":
    import uvicorn
    uvicorn.run(app, host="127.0.0.1", port=PORT, log_level="info")
