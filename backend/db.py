# -*- coding: utf-8 -*-
"""合同审核助手（法度）— 数据层（SQLite，任务中心模型）

领域模型：

  tasks        审核任务（用户的一件事）：场景 + 描述 + 材料 → 专家协作 → 报告
  files        上传材料（解析状态与正文摘录）
  task_files   任务-材料关联
  expert_runs  专家执行记录（每任务每专家一行：状态/分报告/ReAct轨迹）
  final_reports 总管综合报告
  knowledge    知识沉淀（案例经验/偏好/条款/清单/FAQ，候选→确认两级）

任务状态机：
  draft → planning → executing → synthesizing → ready → archived
                     （失败可 failed；ready 可驳回重跑回 executing）

场景（scenario）：当前仅开放 contract 合同审核（其余场景列于首页「待开发」）

所有写操作走线程锁；查询/创建函数统一返回 (row_or_None, err_or_None)。
"""
import json
import pathlib
import sqlite3
import threading
import uuid
import datetime

DB_PATH = pathlib.Path(__file__).resolve().parent.parent / "data" / "dalisi.db"
DB_PATH.parent.mkdir(exist_ok=True)
UPLOAD_DIR = DB_PATH.parent / "uploads"
UPLOAD_DIR.mkdir(exist_ok=True)

_lock = threading.Lock()

# ---------------------------------------------------------------- 常量

SCENARIOS = {
    "contract": "合同审核",
}

TASK_STATUSES = ["draft", "planning", "executing", "synthesizing",
                 "ready", "archived", "failed"]
TASK_STATUS_LABEL = {
    "draft": "草稿", "planning": "规划中", "executing": "专家办案中",
    "synthesizing": "综合集成中", "ready": "可交付",
    "archived": "已归档", "failed": "执行失败",
}

RUN_STATUSES = ["pending", "running", "done", "failed", "skipped"]

KNOWLEDGE_KINDS = {
    "case": "案例经验",
    "preference": "审查偏好",
    "clause": "风险条款库",
    "checklist": "审核清单",
    "faq": "常见问题",
}


def _now() -> str:
    return datetime.datetime.now().isoformat(timespec="seconds")


def _conn() -> sqlite3.Connection:
    conn = sqlite3.connect(DB_PATH, timeout=30)
    conn.row_factory = sqlite3.Row
    conn.execute("PRAGMA journal_mode=WAL")
    conn.execute("PRAGMA foreign_keys=ON")
    return conn


def init_db():
    """建表（幂等）。服务启动时调用。"""
    with _lock, _conn() as conn:
        conn.executescript("""
        CREATE TABLE IF NOT EXISTS tasks (
            id          TEXT PRIMARY KEY,
            title       TEXT NOT NULL,
            scenario    TEXT NOT NULL,
            status      TEXT NOT NULL DEFAULT 'draft',
            brief       TEXT NOT NULL DEFAULT '',
            feedback    TEXT NOT NULL DEFAULT '',
            plan_json   TEXT NOT NULL DEFAULT '',
            created_at  TEXT NOT NULL,
            updated_at  TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS files (
            id            TEXT PRIMARY KEY,
            name          TEXT NOT NULL,
            size          INTEGER NOT NULL DEFAULT 0,
            path          TEXT NOT NULL,
            parsed_status TEXT NOT NULL DEFAULT 'pending',  -- pending/parsed/failed
            excerpt       TEXT NOT NULL DEFAULT '',
            chars         INTEGER NOT NULL DEFAULT 0,
            created_at    TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS task_files (
            task_id TEXT NOT NULL,
            file_id TEXT NOT NULL,
            PRIMARY KEY (task_id, file_id)
        );
        CREATE TABLE IF NOT EXISTS expert_runs (
            id          INTEGER PRIMARY KEY AUTOINCREMENT,
            task_id     TEXT NOT NULL,
            expert      TEXT NOT NULL,
            role_weight TEXT NOT NULL DEFAULT 'primary',   -- core/primary/support/none
            focus       TEXT NOT NULL DEFAULT '',
            status      TEXT NOT NULL DEFAULT 'pending',
            report_md   TEXT NOT NULL DEFAULT '',
            trace_json  TEXT NOT NULL DEFAULT '[]',
            rounds      INTEGER NOT NULL DEFAULT 0,
            error       TEXT NOT NULL DEFAULT '',
            started_at  TEXT,
            finished_at TEXT,
            UNIQUE (task_id, expert)
        );
        CREATE TABLE IF NOT EXISTS final_reports (
            task_id     TEXT PRIMARY KEY,
            content_md  TEXT NOT NULL,
            checks_json TEXT NOT NULL DEFAULT '{}',
            created_at  TEXT NOT NULL
        );
        CREATE TABLE IF NOT EXISTS knowledge (
            id          TEXT PRIMARY KEY,
            kind        TEXT NOT NULL,
            title       TEXT NOT NULL DEFAULT '',
            content     TEXT NOT NULL,
            source_task TEXT NOT NULL DEFAULT '',
            status      TEXT NOT NULL DEFAULT 'candidate', -- candidate/confirmed
            created_at  TEXT NOT NULL
        );
        CREATE INDEX IF NOT EXISTS idx_tasks_status ON tasks(status);
        CREATE INDEX IF NOT EXISTS idx_runs_task ON expert_runs(task_id);
        CREATE INDEX IF NOT EXISTS idx_knowledge_kind ON knowledge(kind, status);
        """)


def _row_to_dict(row, json_fields=()):
    """sqlite3.Row → dict，并按需解析 JSON 字段。"""
    d = dict(row)
    for f in json_fields:
        if f in d and isinstance(d[f], str) and d[f]:
            try:
                d[f] = json.loads(d[f])
            except (ValueError, TypeError):
                pass
    return d


# ---------------------------------------------------------------- 任务

def _gen_task_id(conn) -> str:
    day = datetime.date.today().strftime("%Y%m%d")
    n = conn.execute(
        "SELECT COUNT(*) c FROM tasks WHERE id LIKE ?", (f"T{day}-%",)
    ).fetchone()["c"]
    return f"T{day}-{n + 1:03d}"


def create_task(title, scenario, brief, file_ids=None):
    """创建任务并关联材料。返回 (task_dict, None) 或 (None, err)。"""
    if scenario not in SCENARIOS:
        return None, f"未知场景: {scenario}（可选: {', '.join(SCENARIOS)}）"
    if not title.strip():
        return None, "任务标题不能为空"
    file_ids = file_ids or []
    now = _now()
    with _lock, _conn() as conn:
        tid = _gen_task_id(conn)
        conn.execute(
            "INSERT INTO tasks(id,title,scenario,status,brief,created_at,updated_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (tid, title.strip(), scenario, "draft", brief.strip(), now, now))
        for fid in file_ids:
            if conn.execute("SELECT 1 FROM files WHERE id=?", (fid,)).fetchone():
                conn.execute(
                    "INSERT OR IGNORE INTO task_files(task_id,file_id) VALUES(?,?)",
                    (tid, fid))
    return get_task(tid)


def get_task(task_id):
    with _conn() as conn:
        row = conn.execute("SELECT * FROM tasks WHERE id=?", (task_id,)).fetchone()
    if not row:
        return None, f"任务不存在: {task_id}"
    return _row_to_dict(row, json_fields=("plan_json",)), None


def list_tasks(status=None, limit=50):
    q, args = "SELECT * FROM tasks", []
    if status:
        q += " WHERE status=?"
        args.append(status)
    q += " ORDER BY created_at DESC LIMIT ?"
    args.append(limit)
    with _conn() as conn:
        rows = conn.execute(q, args).fetchall()
    return [_row_to_dict(r, json_fields=("plan_json",)) for r in rows]


def update_task(task_id, **fields):
    """更新任务字段（status/brief/feedback/plan_json/title）。"""
    allowed = {"status", "brief", "feedback", "plan_json", "title"}
    sets, args = [], []
    for k, v in fields.items():
        if k not in allowed:
            return None, f"不允许更新的字段: {k}"
        if k == "status" and v not in TASK_STATUSES:
            return None, f"非法状态: {v}"
        if k == "plan_json" and not isinstance(v, str):
            v = json.dumps(v, ensure_ascii=False)
        sets.append(f"{k}=?")
        args.append(v)
    if not sets:
        return None, "无可更新字段"
    sets.append("updated_at=?")
    args.append(_now())
    args.append(task_id)
    with _lock, _conn() as conn:
        cur = conn.execute(
            f"UPDATE tasks SET {','.join(sets)} WHERE id=?", args)
        if cur.rowcount == 0:
            return None, f"任务不存在: {task_id}"
    return get_task(task_id)


# ---------------------------------------------------------------- 材料

def save_file(name, data: bytes):
    """落盘上传文件并登记；尝试解析文本存摘录。返回 (file_dict, None)。"""
    fid = "F" + uuid.uuid4().hex[:10]
    safe = "".join(c for c in name if c not in '\\/:*?"<>|').strip() or f"{fid}.dat"
    path = UPLOAD_DIR / f"{fid}_{safe}"
    path.write_bytes(data)
    parsed_status, excerpt, chars = "failed", "", 0
    text = _try_parse_text(data, safe)
    if text is not None:
        parsed_status, chars = "parsed", len(text)
        excerpt = text[:2000]
    now = _now()
    with _lock, _conn() as conn:
        conn.execute(
            "INSERT INTO files(id,name,size,path,parsed_status,excerpt,chars,created_at)"
            " VALUES(?,?,?,?,?,?,?,?)",
            (fid, safe, len(data), str(path), parsed_status, excerpt, chars, now))
    return get_file(fid)


def _try_parse_text(data: bytes, name: str):
    """尽力解析为纯文本：文本类直接解码；docx 提取段落；失败返回 None。"""
    low = name.lower()
    if low.endswith((".txt", ".md", ".csv", ".log", ".json", ".py")):
        for enc in ("utf-8", "gbk"):
            try:
                return data.decode(enc)
            except UnicodeDecodeError:
                continue
        return None
    if low.endswith(".docx"):
        try:
            import zipfile
            import re as _re
            import io
            with zipfile.ZipFile(io.BytesIO(data)) as z:
                xml = z.read("word/document.xml").decode("utf-8", "ignore")
            paras = _re.findall(r"<w:p[ >].*?</w:p>", xml, _re.S)
            out = []
            for p in paras:
                # 仅匹配文本 run：<w:t> 或 <w:t 属性>，
                # 防止 <w:tab/>、<w:tc>、<w:tbl> 等标签被误当作文本边界
                runs = _re.findall(r"<w:t(?:\s[^>]*)?>(.*?)</w:t>", p, _re.S)
                line = "".join(runs)
                line = (line.replace("&amp;", "&").replace("&lt;", "<")
                            .replace("&gt;", ">").replace("&quot;", '"'))
                if line.strip():
                    out.append(line)
            return "\n".join(out) or ""
        except Exception:
            return None
    return None


def reparse_failed():
    """启动自愈：对历史解析失败的文件从磁盘重试解析（解析器修复后免重传）。

    Returns: 恢复为 parsed 的文件数。
    """
    recovered = 0
    with _lock, _conn() as conn:
        rows = conn.execute(
            "SELECT id,name,path FROM files WHERE parsed_status!='parsed'"
        ).fetchall()
        for row in rows:
            p = pathlib.Path(row["path"])
            if not p.exists():
                continue
            try:
                text = _try_parse_text(p.read_bytes(), row["name"])
            except Exception:
                continue
            if text:
                conn.execute(
                    "UPDATE files SET parsed_status='parsed',excerpt=?,chars=?"
                    " WHERE id=?", (text[:2000], len(text), row["id"]))
                recovered += 1
    return recovered


def get_file(file_id):
    with _conn() as conn:
        row = conn.execute("SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
    if not row:
        return None, f"文件不存在: {file_id}"
    d = dict(row)
    d.pop("path", None)  # 不外泄磁盘路径
    return d, None


def list_files(file_ids=None):
    with _conn() as conn:
        if file_ids:
            marks = ",".join("?" * len(file_ids))
            rows = conn.execute(
                f"SELECT * FROM files WHERE id IN ({marks})", file_ids).fetchall()
        else:
            rows = conn.execute(
                "SELECT * FROM files ORDER BY created_at DESC LIMIT 100").fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d.pop("path", None)
        out.append(d)
    return out


def get_task_files(task_id):
    with _conn() as conn:
        rows = conn.execute(
            "SELECT f.* FROM files f JOIN task_files tf ON f.id=tf.file_id"
            " WHERE tf.task_id=? ORDER BY f.created_at", (task_id,)).fetchall()
    out = []
    for r in rows:
        d = dict(r)
        d.pop("path", None)
        out.append(d)
    return out


def attach_files(task_id, file_ids):
    with _lock, _conn() as conn:
        if not conn.execute("SELECT 1 FROM tasks WHERE id=?", (task_id,)).fetchone():
            return None, f"任务不存在: {task_id}"
        n = 0
        for fid in file_ids:
            if conn.execute("SELECT 1 FROM files WHERE id=?", (fid,)).fetchone():
                conn.execute(
                    "INSERT OR IGNORE INTO task_files(task_id,file_id) VALUES(?,?)",
                    (task_id, fid))
                n += 1
    return {"attached": n}, None


def get_file_full_text(file_id):
    """读取材料全文（工具层用）。返回 (text, err)。"""
    with _conn() as conn:
        row = conn.execute(
            "SELECT * FROM files WHERE id=?", (file_id,)).fetchone()
    if not row:
        return None, f"文件不存在: {file_id}"
    row = dict(row)
    if row["parsed_status"] != "parsed":
        return None, f"材料未能解析为文本（{row['name']}），请改传 docx/txt/md/csv/json/log"
    p = pathlib.Path(row["path"])
    if not p.exists():
        return None, f"材料文件已丢失: {row['name']}"
    text = _try_parse_text(p.read_bytes(), row["name"])
    if text is None:
        return None, f"材料读取失败: {row['name']}"
    return text, None


# ---------------------------------------------------------------- 专家执行

def start_expert_run(task_id, expert, role_weight, focus=""):
    """登记/重置一位专家的运行（幂等 upsert → running）。"""
    with _lock, _conn() as conn:
        conn.execute(
            """INSERT INTO expert_runs(task_id,expert,role_weight,focus,status,started_at)
               VALUES(?,?,?,?,?,?)
               ON CONFLICT(task_id,expert) DO UPDATE SET
                 role_weight=excluded.role_weight, focus=excluded.focus,
                 status='running', started_at=excluded.started_at,
                 finished_at=NULL, error=''""",
            (task_id, expert, role_weight, focus, "running", _now()))
    return {"ok": True}, None


def finish_expert_run(task_id, expert, status, report_md="", trace=None,
                      rounds=0, error=""):
    """终结专家运行并落盘分报告与轨迹。"""
    if status not in RUN_STATUSES:
        return None, f"非法运行状态: {status}"
    with _lock, _conn() as conn:
        cur = conn.execute(
            """UPDATE expert_runs SET status=?, report_md=?, trace_json=?,
               rounds=?, error=?, finished_at=? WHERE task_id=? AND expert=?""",
            (status, report_md, json.dumps(trace or [], ensure_ascii=False),
             rounds, error, _now(), task_id, expert))
        if cur.rowcount == 0:
            return None, f"运行记录不存在: {task_id}/{expert}"
    return {"ok": True}, None


def skip_expert_runs(task_id, skipped):
    """矩阵中未介入的专家记为 skipped，前端显示"未介入"。"""
    with _lock, _conn() as conn:
        for expert, reason in skipped.items():
            conn.execute(
                """INSERT INTO expert_runs(task_id,expert,role_weight,status,error,finished_at)
                   VALUES(?,?,?,'skipped',?,?)
                   ON CONFLICT(task_id,expert) DO UPDATE SET
                     status='skipped', error=excluded.error""",
                (task_id, expert, "none", reason, _now()))
    return {"ok": True}, None


def get_expert_runs(task_id):
    with _conn() as conn:
        rows = conn.execute(
            "SELECT * FROM expert_runs WHERE task_id=? ORDER BY id",
            (task_id,)).fetchall()
    return [_row_to_dict(r, json_fields=("trace_json",)) for r in rows]


def get_expert_run(task_id, expert):
    with _conn() as conn:
        row = conn.execute(
            "SELECT * FROM expert_runs WHERE task_id=? AND expert=?",
            (task_id, expert)).fetchone()
    if not row:
        return None, f"无该专家运行记录: {task_id}/{expert}"
    return _row_to_dict(row, json_fields=("trace_json",)), None


# ---------------------------------------------------------------- 综合报告

def save_final_report(task_id, content_md, checks=None):
    with _lock, _conn() as conn:
        conn.execute(
            """INSERT INTO final_reports(task_id,content_md,checks_json,created_at)
               VALUES(?,?,?,?)
               ON CONFLICT(task_id) DO UPDATE SET
                 content_md=excluded.content_md, checks_json=excluded.checks_json,
                 created_at=excluded.created_at""",
            (task_id, content_md,
             json.dumps(checks or {}, ensure_ascii=False), _now()))
    return {"ok": True}, None


def get_final_report(task_id):
    with _conn() as conn:
        row = conn.execute(
            "SELECT * FROM final_reports WHERE task_id=?", (task_id,)).fetchone()
    if not row:
        return None, f"该任务尚无综合报告: {task_id}"
    return _row_to_dict(row, json_fields=("checks_json",)), None


# ---------------------------------------------------------------- 知识库

def add_knowledge(kind, content, title="", source_task="", status="candidate"):
    if kind not in KNOWLEDGE_KINDS:
        return None, f"未知知识类型: {kind}"
    if status not in ("candidate", "confirmed"):
        return None, f"非法状态: {status}"
    kid = "K" + uuid.uuid4().hex[:10]
    with _lock, _conn() as conn:
        conn.execute(
            "INSERT INTO knowledge(id,kind,title,content,source_task,status,created_at)"
            " VALUES(?,?,?,?,?,?,?)",
            (kid, kind, title, content, source_task, status, _now()))
    with _conn() as conn:
        row = conn.execute("SELECT * FROM knowledge WHERE id=?", (kid,)).fetchone()
    return dict(row), None


def list_knowledge(kind=None, status=None, keyword=None, limit=100):
    q, args = "SELECT * FROM knowledge WHERE 1=1", []
    if kind:
        q += " AND kind=?"
        args.append(kind)
    if status:
        q += " AND status=?"
        args.append(status)
    if keyword:
        q += " AND (title LIKE ? OR content LIKE ?)"
        args += [f"%{keyword}%", f"%{keyword}%"]
    q += " ORDER BY created_at DESC LIMIT ?"
    args.append(limit)
    with _conn() as conn:
        rows = conn.execute(q, args).fetchall()
    return [dict(r) for r in rows]


def set_knowledge_status(kid, status):
    if status not in ("candidate", "confirmed", "rejected"):
        return None, f"非法状态: {status}"
    with _lock, _conn() as conn:
        eff = "candidate" if status == "rejected" else status
        cur = conn.execute("UPDATE knowledge SET status=? WHERE id=?", (eff, kid))
        if cur.rowcount == 0:
            return None, f"知识条目不存在: {kid}"
    with _conn() as conn:
        row = conn.execute("SELECT * FROM knowledge WHERE id=?", (kid,)).fetchone()
    return dict(row), None


# ---------------------------------------------------------------- 统计

def task_stats():
    with _conn() as conn:
        by_status = {r["status"]: r["c"] for r in conn.execute(
            "SELECT status, COUNT(*) c FROM tasks GROUP BY status")}
        by_scenario = {r["scenario"]: r["c"] for r in conn.execute(
            "SELECT scenario, COUNT(*) c FROM tasks GROUP BY scenario")}
        experts = {r["expert"]: r["c"] for r in conn.execute(
            "SELECT expert, COUNT(*) c FROM expert_runs WHERE status='done' GROUP BY expert")}
        total_files = conn.execute("SELECT COUNT(*) c FROM files").fetchone()["c"]
        total_knowledge = conn.execute(
            "SELECT COUNT(*) c FROM knowledge WHERE status='confirmed'").fetchone()["c"]
    return {"by_status": by_status, "by_scenario": by_scenario,
            "expert_done": experts, "files": total_files,
            "knowledge": total_knowledge}
