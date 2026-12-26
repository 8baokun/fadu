# -*- coding: utf-8 -*-
"""智能体记忆层：三层记忆，对应课程记忆机制要求。

1. ConversationMemory —— 会话记忆：滑动窗口保最近 N 轮，超过
   轮数/token 阈值时调 LLM 把旧对话压缩成摘要（summary 注入
   system prompt），全程 JSON 落盘、按 session_id 恢复。
2. CaseMemory —— 案例记忆（长期）：审核任务完成后由总管写入
   {key, summary, lessons}，后续同类任务按关键词加权召回。
3. PreferenceMemory —— 偏好记忆：从用户批示/复核意见沉淀审查偏好
   （如"付款条款必须写明逾期利息"），供专家起草报告时贴合领导关注点。

存储位置：data/agent_memory/（sessions/ 会话、cases.jsonl 案例、
preferences.json 偏好）。
"""
import json
import pathlib
import threading

from inherit.memory.preference_memory import PreferenceMemory
from inherit.prompt.prompt_manager import PromptManager

MEM_DIR = pathlib.Path(__file__).resolve().parent.parent.parent \
    / "data" / "agent_memory"
MEM_DIR.mkdir(parents=True, exist_ok=True)
SESSION_DIR = MEM_DIR / "sessions"
SESSION_DIR.mkdir(exist_ok=True)
CASES_FILE = MEM_DIR / "cases.jsonl"
PREF_FILE = MEM_DIR / "preferences.json"

# 复用课程 inherit.prompt.PromptManager 渲染记忆层 Jinja2 模板（个人修改：
# 模板内容改为法律报告追问语境，路径指向 backend/prompts/）
PROMPTS_DIR = pathlib.Path(__file__).resolve().parent.parent / "prompts"
_PM = PromptManager(PROMPTS_DIR)
_PREF_STORE = PreferenceMemory(MEM_DIR, "fadu")

_lock = threading.Lock()


def _estimate_tokens(text: str) -> int:
    """粗略 token 估算：中文按 1 字 ≈ 1 token，英文 4 字符 ≈ 1 token。"""
    cn = sum(1 for ch in text if ord(ch) > 0x2E80)
    return cn + (len(text) - cn) // 4


# ---------- 1. 会话记忆（滑动窗口 + 摘要压缩 + 持久化） ----------

COMPRESS_PROMPT = (
    "请把以下对话记录压缩为要点摘要（供后续对话作为背景，保留：案件编号"
    "与名称、已确认事实、争议焦点、用户明确要求、未决问题）。"
    "直接输出摘要正文，不要客套：\n\n{dialog}"
)


class ConversationMemory:
    """会话记忆：滑动窗口 + LLM 摘要压缩 + JSON 持久化。"""

    def __init__(self, session_id: str, llm, max_turns: int = 12,
                 max_tokens: int = 2500):
        self.session_id = session_id
        self.llm = llm
        self.max_turns = max_turns
        self.max_tokens = max_tokens
        self.path = SESSION_DIR / f"{session_id}.json"
        self.turns = []       # [{user, assistant}]
        self.summary = ""     # 压缩摘要
        if self.path.exists():
            data = json.loads(self.path.read_text(encoding="utf-8"))
            self.turns = data.get("turns", [])
            self.summary = data.get("summary", "")

    def _save(self):
        self.path.write_text(
            json.dumps({"session_id": self.session_id, "summary": self.summary,
                        "turns": self.turns}, ensure_ascii=False, indent=1),
            encoding="utf-8")

    def record_turn(self, user: str, assistant: str):
        """记录一轮对话，超阈值触发摘要压缩，并落盘。"""
        self.turns.append({"user": user, "assistant": assistant})
        self._maybe_compress()
        self._save()

    def _window_tokens(self) -> int:
        return sum(_estimate_tokens(t["user"] + t["assistant"])
                   for t in self.turns)

    def _maybe_compress(self):
        """轮数或 token 超阈值 → 把最旧一半对话压缩进摘要。"""
        if len(self.turns) <= self.max_turns \
                and self._window_tokens() <= self.max_tokens:
            return
        cut = max(1, len(self.turns) // 2)
        old, self.turns = self.turns[:cut], self.turns[cut:]
        old_turns, dialog = [], []
        for t in old:
            old_turns.append({"role": "user", "content": t["user"][:300]})
            old_turns.append({"role": "assistant", "content": t["assistant"][:400]})
            dialog.append(f"用户：{t['user']}\n总管：{t['assistant']}")
        compress_prompt = _PM.render("memory/conversation/compression.j2",
                                     summary=self.summary, old_turns=old_turns)
        try:
            new_sum = self.llm.chat(
                [{"role": "user", "content": compress_prompt}],
                max_tokens=500)
        except Exception:  # 压缩失败不阻塞主流程，退化为截断拼接
            new_sum = "\n".join(dialog)[:600]
        self.summary = (self.summary + "\n" + new_sum).strip()[-1200:]

    def get_messages(self) -> list:
        """返回记忆层消息列表（摘要 system + 窗口内完整轮次）。

        摘要段由课程 PromptManager 渲染 memory/conversation/summary.j2。
        """
        msgs = []
        if self.summary:
            msgs.append({"role": "system",
                         "content": _PM.render("memory/conversation/summary.j2",
                                               summary=self.summary)})
        for t in self.turns[-self.max_turns:]:
            msgs.append({"role": "user", "content": t["user"]})
            msgs.append({"role": "assistant", "content": t["assistant"]})
        return msgs

    def visualize(self) -> dict:
        """记忆状态面板（前端展示：窗口轮次/摘要长度/是否压缩过）。"""
        return {
            "session_id": self.session_id,
            "window_turns": len(self.turns),
            "window_tokens": self._window_tokens(),
            "has_summary": bool(self.summary),
            "summary_preview": self.summary[:120],
        }


# ---------- 2. 案例记忆（长期记忆，结案归档） ----------

def save_case_memory(case_id: str, summary: str, lessons: str = "") -> dict:
    """写入/覆盖某任务的结案记忆（供后续同类任务 recall_case_memory 召回）。"""
    rec = {"key": case_id, "title": case_id, "summary": summary,
           "lessons": lessons}
    with _lock:
        recs = _load_case_recs()
        recs[case_id] = rec
        with CASES_FILE.open("w", encoding="utf-8") as f:
            for r in recs.values():
                f.write(json.dumps(r, ensure_ascii=False) + "\n")
    return rec


def _load_case_recs() -> dict:
    recs = {}
    if CASES_FILE.exists():
        for line in CASES_FILE.read_text(encoding="utf-8").splitlines():
            if line.strip():
                r = json.loads(line)
                recs[r["key"]] = r
    return recs


def recall_case_memory(keyword: str, limit: int = 5) -> list:
    """关键词加权召回案例记忆：命中案由/标题 3 分、类型 2 分、
    要点与教训 1 分，按得分取 topN。"""
    words = [w for w in keyword.replace(",", " ").split() if w] or [keyword]
    scored = []
    for rec in _load_case_recs().values():
        s = 0
        for w in words:
            if w in rec.get("cause", "") or w in rec.get("title", ""):
                s += 3
            if w in rec.get("case_type", ""):
                s += 2
            if w in rec.get("summary", "") or w in rec.get("lessons", ""):
                s += 1
        if s > 0:
            scored.append((s, rec))
    scored.sort(key=lambda x: -x[0])
    return [r for _, r in scored[:limit]]


def list_case_memories(limit: int = 50) -> list:
    """列出全部案例记忆（前端记忆面板用）。"""
    return list(_load_case_recs().values())[:limit]


# ---------- 3. 偏好记忆（复用课程 inherit.memory.PreferenceMemory） ----------

def _load_pref_meta() -> dict:
    """来源与命中次数等附加元数据（课程 PreferenceMemory 只管 tag/value）。"""
    if PREF_FILE.exists():
        return json.loads(PREF_FILE.read_text(encoding="utf-8"))
    return {}


def record_preference(topic: str, preference: str, source: str = ""):
    """记录一条审查偏好；持久化由课程 PreferenceMemory 负责，元数据本地补充。"""
    with _lock:
        _PREF_STORE.record_preference(topic, preference)
        meta = _load_pref_meta()
        item = meta.get(topic, {})
        meta[topic] = {"source": source or item.get("source", ""),
                       "count": item.get("count", 0) + 1}
        PREF_FILE.write_text(
            json.dumps(meta, ensure_ascii=False, indent=1), encoding="utf-8")


def get_relevant_preferences(text: str, limit: int = 3) -> list:
    """按主题词与文本的匹配度返回相关偏好（注入专家 system prompt）。"""
    meta = _load_pref_meta()
    out = []
    for entry in _PREF_STORE.get_preferences():
        topic = entry.tag
        if topic and (topic in text or any(
                w in text for w in topic if len(w) > 1)):
            out.append({"topic": topic, "preference": entry.value,
                        "count": meta.get(topic, {}).get("count", 1)})
    out.sort(key=lambda x: -x["count"])
    return out[:limit]


def list_preferences() -> dict:
    """全部偏好（前端展示，兼容既有数据结构）。"""
    meta = _load_pref_meta()
    return {e.tag: {"preference": e.value,
                    "source": meta.get(e.tag, {}).get("source", ""),
                    "count": meta.get(e.tag, {}).get("count", 1)}
            for e in _PREF_STORE.get_preferences()}
