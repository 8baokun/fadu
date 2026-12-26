# -*- coding: utf-8 -*-
"""合同审核助手（法度）· 工具层（Function Calling）

智能体「感知」与「行动」的载体。每个工具 = 执行函数 + OpenAI schema，
专家按 experts.py 中的授权子集调用。

感知类：get_task / list_task_files / get_material_text /
        search_regulations / search_knowledge / recall_case_memory /
        task_stats / web_search（Tavily 联网检索，未配 Key 时明确报不可用）
行动类：save_case_memory（审核经验写回记忆）

内置 15 条常用法条演示库（离线可用；正式部署应接权威法规库）。
所有观察文本经 _clip 截断，防止上下文爆炸；异常统一转观察文本回填。
"""
import json
import urllib.request

import db
from inherit.llm.tool_registry import ToolDef, ToolRegistry
from inherit.utils.retry import retry
from . import config
from . import memory

_MAX_OBS = 3000  # 单条工具观察最大字符数


def _clip(obj) -> str:
    """紧凑序列化 + 截断。"""
    s = json.dumps(obj, ensure_ascii=False, separators=(",", ":"))
    if len(s) > _MAX_OBS:
        s = s[:_MAX_OBS] + "…(截断)"
    return s


# ---------------------------------------------------------------- 内置法条库

REGULATIONS = [
    {"法名": "民法典", "条号": "第509条", "关键词": ["履行", "合同", "全面", "诚信"],
     "要点": "当事人应按约定全面履行义务，遵循诚信原则履行通知、协助、保密等义务。"},
    {"法名": "民法典", "条号": "第577条", "关键词": ["违约", "责任", "继续履行", "赔偿"],
     "要点": "不履行或履行不符约定的，承担继续履行、采取补救措施或赔偿损失等违约责任。"},
    {"法名": "民法典", "条号": "第584条", "关键词": ["损失赔偿", "可得利益", "违约", "计算"],
     "要点": "违约赔偿额=因违约造成的损失（含可得利益），不超过订约时可预见的损失。"},
    {"法名": "民法典", "条号": "第585条", "关键词": ["违约金", "调整", "过高", "过低"],
     "要点": "违约金可约定；过分高于实际损失的可请求适当减少（司法实践以30%为参考线）。"},
    {"法名": "民法典", "条号": "第496-498条", "关键词": ["格式条款", "提示", "说明", "无效"],
     "要点": "格式条款提供方须以合理方式提示说明重大利害关系条款，未提示的可主张不成为合同内容。"},
    {"法名": "民法典", "条号": "第188条", "关键词": ["诉讼时效", "三年", "时效"],
     "要点": "向人民法院请求保护民事权利的诉讼时效期间为三年，自知道或应当知道权利受损起算。"},
    {"法名": "民法典", "条号": "第1165条", "关键词": ["侵权", "过错", "损害"],
     "要点": "过错侵害他人民事权益造成损害的，应承担侵权责任。"},
    {"法名": "劳动合同法", "条号": "第39条", "关键词": ["解除", "过失性", "员工", "劳动"],
     "要点": "严重违纪、严重失职营私舞弊致重大损害等情形，用人单位可即时解除劳动合同。"},
    {"法名": "劳动合同法", "条号": "第47条", "关键词": ["经济补偿", "N", "计算", "劳动"],
     "要点": "经济补偿按工作年限每满一年支付一个月工资（N），月工资超3倍社平的按3倍封顶12年。"},
    {"法名": "劳动合同法", "条号": "第87条", "关键词": ["违法解除", "2N", "赔偿", "劳动"],
     "要点": "违法解除或终止劳动合同的，按经济补偿标准的二倍（2N）支付赔偿金。"},
    {"法名": "公司法", "条号": "第20条", "关键词": ["法人人格", "滥用", "连带责任", "股东"],
     "要点": "股东滥用法人独立地位和有限责任逃避债务严重损害债权人利益的，承担连带责任。"},
    {"法名": "民事诉讼法", "条号": "第67条", "关键词": ["举证", "谁主张", "证据"],
     "要点": "当事人对自己提出的主张有责任提供证据（谁主张谁举证）。"},
    {"法名": "仲裁法", "条号": "第5条", "关键词": ["仲裁", "协议", "或裁或审"],
     "要点": "达成仲裁协议的一方向法院起诉的，法院不予受理（仲裁协议无效的除外）。"},
    {"法名": "招标投标法", "条号": "第46条", "关键词": ["招投标", "实质性内容", "另行订立"],
     "要点": "招标人和中标人应按招标文件和中标人的投标文件订立书面合同，不得再行订立背离实质性内容的其他协议。"},
    {"法名": "建筑法", "条号": "第29条", "关键词": ["分包", "转包", "建设工程", "资质"],
     "要点": "禁止转包；主体结构的施工必须由总承包单位自行完成；分包须经建设单位认可。"},
]

_DISCLAIMER = "内置演示法条库（离线），正式引用前须经权威数据库核验效力状态。"


# ---------------------------------------------------------------- 感知工具

def get_task(args: dict) -> str:
    task_id = args.get("task_id", "")
    task, err = db.get_task(task_id)
    if err:
        return _clip({"error": err})
    files = db.get_task_files(task_id)
    return _clip({
        "task_id": task["id"], "title": task["title"],
        "scenario": task["scenario"], "status": task["status"],
        "brief": task["brief"][:2000],
        "feedback": task.get("feedback", ""),
        "files": [{"file_id": f["id"], "name": f["name"],
                   "parsed": f["parsed_status"], "chars": f["chars"]}
                  for f in files],
    })


def list_task_files(args: dict) -> str:
    task_id = args.get("task_id", "")
    files = db.get_task_files(task_id)
    if not files:
        return _clip({"files": [], "note": "该任务未挂任何材料，仅可依据任务描述分析"})
    return _clip({"files": [{"file_id": f["id"], "name": f["name"],
                             "parsed_status": f["parsed_status"],
                             "chars": f["chars"],
                             "excerpt": f["excerpt"][:300]} for f in files]})


def get_material_text(args: dict) -> str:
    file_id = args.get("file_id", "")
    query = (args.get("query") or "").strip()
    text, err = db.get_file_full_text(file_id)
    if err:
        return _clip({"error": err})
    if query:
        idx = text.find(query)
        if idx < 0:
            return _clip({"file_id": file_id, "query": query,
                          "matched": False, "note": "材料中未出现该关键词",
                          "head": text[:500]})
        start = max(0, idx - 600)
        return _clip({"file_id": file_id, "query": query, "matched": True,
                      "context": text[start:idx + len(query) + 1200]})
    return _clip({"file_id": file_id, "chars": len(text),
                  "text": text[:2500], "truncated": len(text) > 2500})


def search_regulations(args: dict) -> str:
    query = args.get("query", "")
    kws = [k for k in query.replace("，", " ").replace("、", " ").split() if k]
    scored = []
    for r in REGULATIONS:
        s = sum(3 for k in kws if k in r["要点"] or k in r["法名"])
        s += sum(2 for k in kws if any(k in kw for kw in r["关键词"]))
        if s:
            scored.append((s, r))
    scored.sort(key=lambda x: -x[0])
    hits = [{"法名": r["法名"], "条号": r["条号"], "要点": r["要点"],
             "核验状态": "⚠️内置知识待复核"} for _, r in scored[:6]]
    return _clip({"query": query, "hits": hits,
                  "disclaimer": _DISCLAIMER if hits else "未命中，请换关键词（如：违约金/解除/时效/分包）"})


@retry(max_retries=2, delay_s=1.0, ignore_exceptions=(ValueError,))
def _tavily_post(payload: dict) -> dict:
    """复用课程 inherit.utils.retry 的重试装饰器，处理网络瞬时故障。"""
    req = urllib.request.Request(
        "https://api.tavily.com/search",
        data=json.dumps(payload).encode("utf-8"),
        headers={"Content-Type": "application/json"},
        method="POST")
    with urllib.request.urlopen(req, timeout=30) as resp:  # noqa: S310
        return json.loads(resp.read().decode("utf-8"))


def web_search(args: dict) -> str:
    """Tavily 联网检索：查最新法规/监管政策/行业口径。未配 Key 时明确报不可用。"""
    query = (args.get("query") or "").strip()
    if not query:
        return _clip({"error": "缺少检索词 query"})
    cfg = config.get_config()
    key = cfg.get("tavily_api_key", "")
    if not key:
        return _clip({"available": False,
                      "reason": "未配置 Tavily API Key（config.yaml → tavily.api_key 或环境变量 TAVILY_API_KEY）",
                      "query": query,
                      "hint": "该能力当前关闭；请改用内置 search_regulations，或在设置中填入 Tavily Key 后重试。"})
    max_results = int(cfg.get("tavily_max_results", 5))
    include_answer = bool(cfg.get("tavily_include_answer", False))
    payload = {"api_key": key, "query": query, "search_depth": "basic",
               "max_results": max_results, "include_answer": include_answer}
    try:
        data = _tavily_post(payload)
    except Exception as e:  # noqa: BLE001
        return _clip({"available": False, "query": query,
                      "reason": f"Tavily 请求失败: {e}",
                      "hint": "请检查网络与 Key；改用 search_regulations 兜底。"})
    results = [{"title": r.get("title", ""), "url": r.get("url", ""),
                "content": (r.get("content") or "")[:400],
                "score": r.get("score")}
               for r in (data.get("results") or [])[:max_results]]
    out = {"available": True, "query": query, "count": len(results),
           "results": results,
           "disclaimer": "联网结果非权威法源，须经 search_regulations/人工核验效力后方可作为依据引用。"}
    if include_answer and data.get("answer"):
        out["answer"] = data["answer"]
    return _clip(out)


def search_knowledge(args: dict) -> str:
    items = db.list_knowledge(keyword=args.get("keyword", ""),
                              status="confirmed", limit=args.get("limit", 5))
    return _clip({"knowledge": [{"kind": i["kind"], "title": i["title"],
                                 "content": i["content"][:300]} for i in items]
                  or "暂无已确认的同类知识"})


def recall_case_memory(args: dict) -> str:
    hits = memory.recall_case_memory(args.get("keyword", ""),
                                     limit=args.get("limit", 3))
    return _clip({"cases": [{"key": h.get("key"), "title": h.get("title"),
                             "summary": h.get("summary", "")[:300],
                             "lessons": h.get("lessons", "")[:300]} for h in hits]
                  or "暂无同类案例记忆"})


def task_stats(_args: dict) -> str:
    return _clip(db.task_stats())


# ---------------------------------------------------------------- 行动工具

def save_case_memory(args: dict) -> str:
    r = memory.save_case_memory(args.get("case_key", ""),
                                args.get("summary", ""),
                                args.get("lessons", ""))
    return _clip(r)


# ---------------------------------------------------------------- 注册表
# 复用课程 inherit.llm.tool_registry.ToolDef / ToolRegistry 管理工具生命周期；
# 法度适配：工具函数统一接收 args dict，故以 lambda 适配 **kwargs 调用，
# 保留 schemas()/execute()/ALL_TOOL_NAMES 对外接口不变。

_TOOL_DEFS = [
    ("get_task", "读取任务详情（标题/场景/描述/驳回意见/材料清单）",
     {"task_id": {"type": "string", "description": "任务号，如 T20261217-001"}},
     ["task_id"], get_task),
    ("list_task_files", "列出任务挂接的材料及解析状态与摘录",
     {"task_id": {"type": "string"}}, ["task_id"], list_task_files),
    ("get_material_text", "读取材料正文；给 query 时返回该关键词附近的上下文段落",
     {"file_id": {"type": "string"},
      "query": {"type": "string", "description": "可选：定位关键词"}},
     ["file_id"], get_material_text),
    ("search_regulations", "检索内置法条库（关键词空格分隔，如：违约金 调整）",
     {"query": {"type": "string"}}, ["query"], search_regulations),
    ("web_search", "联网检索（Tavily）：查最新法规动态、监管政策、司法裁判趋势与行业口径；"
                   "结果非权威法源，引用前仍须 search_regulations 或人工核验",
     {"query": {"type": "string",
                "description": "检索词，宜含主题与年份，如：民法典合同编司法解释 违约金调整 2025"}},
     ["query"], web_search),
    ("search_knowledge", "检索已确认入库的可复用知识",
     {"keyword": {"type": "string"}, "limit": {"type": "integer"}}, [], search_knowledge),
    ("recall_case_memory", "按关键词召回同类案例既往经验",
     {"keyword": {"type": "string"}, "limit": {"type": "integer"}}, [], recall_case_memory),
    ("task_stats", "查询平台任务/材料/知识统计", {}, [], task_stats),
    ("save_case_memory", "把本任务的可复用经验写入案例记忆（结案反思）",
     {"case_key": {"type": "string"}, "summary": {"type": "string"},
      "lessons": {"type": "string"}}, ["case_key", "summary"], save_case_memory),
]

_REGISTRY = ToolRegistry()
for _name, _desc, _props, _req, _fn in _TOOL_DEFS:
    _REGISTRY.register(ToolDef(
        name=_name, description=_desc, parameters=_props,
        required=_req, func=lambda args=None, fn=_fn: fn(args or {})))

ALL_TOOL_NAMES = [t.name for t in _REGISTRY.list()]


def schemas(names=None):
    return [t.to_openai_tool() for t in _REGISTRY.list()
            if t.name in (names or ALL_TOOL_NAMES)]


def execute(name: str, args: dict) -> str:
    """通过课程 ToolRegistry 执行工具；异常转为观察文本回填给模型。"""
    try:
        return _REGISTRY.execute(name, args=args or {})
    except Exception as e:  # noqa: BLE001 工具异常必须转观察而非抛出
        return _clip({"error": f"工具 {name} 执行失败: {e}"})
