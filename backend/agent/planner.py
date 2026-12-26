# -*- coding: utf-8 -*-
"""总管排班规划器（任务规划与分解，对应课程 ch03 TaskDecomposer）。

输入任务（标题/场景/描述），输出专家排班方案：
    [{"expert": "legal", "weight": "core", "focus": "……"}, ...]

两级保底（鲁棒性设计）：
  1. 正常：PLANNER_SYSTEM 要求 LLM 只输出 JSON 数组，容错解析；
  2. 解析失败/输出非法（专家 key 越界、全 none 等）→ 回退合同审核模板。

排班只决定"谁介入、介入多深、重点是什么"，不做任何法律判断——
规划与分析分离，是矩阵调度的第一道闸。
"""
import json
import re

from . import prompts

VALID_EXPERTS = {"legal", "regulator", "eco", "reviewer"}
VALID_WEIGHTS = {"core", "primary", "support", "none"}

# 当前只开放合同审核一个场景
DEFAULT_SCENARIO = "contract"


def _parse_plan(text: str) -> list | None:
    """容错解析排班 JSON 数组（剥 ```json 围栏/前后杂文），
    过滤非法专家 key 与权重；同一专家只保留第一次出现。"""
    if not text:
        return None
    m = re.search(r"\[[\s\S]*\]", text)
    if not m:
        return None
    try:
        data = json.loads(m.group(0))
    except json.JSONDecodeError:
        return None
    if not isinstance(data, list) or not data:
        return None
    plan, seen = [], set()
    for item in data:
        if not isinstance(item, dict):
            continue
        expert = str(item.get("expert", "")).strip()
        weight = str(item.get("weight", "")).strip()
        if expert not in VALID_EXPERTS or weight not in VALID_WEIGHTS:
            continue
        if expert in seen:
            continue
        seen.add(expert)
        plan.append({"expert": expert, "weight": weight,
                     "focus": str(item.get("focus", "")).strip()})
    if not plan or not any(p["weight"] != "none" for p in plan):
        return None  # 空排班或全员不介入 → 视为非法，走保底
    # 补齐 LLM 漏掉的专家为 none，保证矩阵四行完整（前端展示用）
    for key in ("legal", "regulator", "eco", "reviewer"):
        if key not in seen:
            plan.append({"expert": key, "weight": "none", "focus": ""})
    return plan


def make_plan(llm, task: dict) -> tuple[list, str]:
    """生成专家排班方案。

    Returns:
        (plan, source)；source ∈ llm|template
    """
    scenario = task.get("scenario", DEFAULT_SCENARIO)
    template = (prompts.DEFAULT_PLAN.get(scenario)
                or prompts.DEFAULT_PLAN[DEFAULT_SCENARIO])
    try:
        raw = llm.chat([
            {"role": "system", "content": prompts.PLANNER_SYSTEM},
            {"role": "user", "content":
                f"任务标题：{task.get('title', '')}\n"
                f"场景：{scenario}\n"
                f"任务描述：\n{(task.get('brief') or '')[:1500]}\n"
                "请输出专家排班方案。"},
        ], max_tokens=600)
        plan = _parse_plan(raw)
        if plan:
            return plan, "llm"
    except Exception:
        pass
    return [dict(p) for p in template], "template"
