# -*- coding: utf-8 -*-
"""总管 · 矩阵调度编排器（核心，对应课程多智能体协作 + 规划能力）。

run_task(task_id) 全链路（状态全部落盘，on_event 供 WS 推送）：

  planning      planner.make_plan 排班（LLM 规划，解析失败回退合同审核模板）
  executing     介入专家进线程池**并行**，各跑独立 ReAct（步数按介入
                深度 core8/primary6/support4）；none 记 skipped；
                每位专家的轨迹/分报告实时落 expert_runs
  synthesizing  装配综合报告：程序化质量校验 + 集成意见（SYNTH LLM）
                + 按介入深度排序的分报告附录
  ready         知识候选提炼入库（candidate 待用户确认）、案例记忆回写

驳回重跑：ready 任务带 feedback 重跑，驳回意见注入每位专家的任务书；
异常 → failed（错误写入 plan_json）。会话记忆用于报告追问（followup）。
未接入大模型时 run_task 直接抛 RunError 拒绝运行。
"""
import json
import re
from concurrent.futures import ThreadPoolExecutor

import db
from . import config
from . import experts as experts_mod
from . import llm as llm_mod
from . import memory
from . import planner
from . import prompts
from . import react

_WEIGHT_RANK = {"core": 0, "primary": 1, "support": 2, "none": 3}


class RunError(Exception):
    """编排前置条件失败（任务不存在/正在运行等）。"""


def _emit(on_event, kind: str, payload: dict):
    """事件回调容错（WS 断开不能拖垮编排线程）。"""
    if not on_event:
        return
    try:
        on_event(kind, payload)
    except Exception:
        pass


# ---------------------------------------------------------------- 单专家执行

def _build_user_prompt(task: dict, focus: str) -> str:
    files = db.get_task_files(task["id"])
    if files:
        files_block = "\n".join(
            f"- 材料 {f['id']}：{f['name']}（解析状态 {f['parsed_status']}，"
            f"{f['chars']} 字）" for f in files)
    else:
        files_block = "- （本任务未挂材料，仅依据任务描述分析，" \
                      "信息缺口须标注为假设）"
    fb = (task.get("feedback") or "").strip()
    feedback_block = prompts.FEEDBACK_BLOCK.format(feedback=fb) if fb else ""
    return prompts.TASK_USER.format(
        task_id=task["id"], title=task["title"],
        scenario_label=db.SCENARIOS.get(task["scenario"], task["scenario"]),
        brief=task.get("brief", ""), feedback_block=feedback_block,
        files_block=files_block, focus=focus or "按你的职责范围全面分析")


def _run_one(llm, task: dict, item: dict, on_event) -> dict:
    """执行一位专家的 ReAct 分析（线程池内并发）。"""
    key, weight = item["expert"], item["weight"]
    ex = experts_mod.get(key)
    task_id = task["id"]
    if not ex:
        return {"expert": key, "status": "failed",
                "error": f"未知专家: {key}", "rounds": 0, "used": []}
    db.start_expert_run(task_id, key, weight, item.get("focus", ""))
    _emit(on_event, "expert_status",
          {"task_id": task_id, "expert": key, "status": "running"})
    rounds, used = 0, []
    try:
        prefs = [p["preference"]
                 for p in memory.get_relevant_preferences(
                     task.get("title", "") + task.get("brief", ""))]
        system = (prompts.render(ex["system"], prefs)
                  + "\n\n" + prompts.CHARTER)
        result = react.react_run(
            llm, system, _build_user_prompt(task, item.get("focus", "")),
            tool_names=ex["tools"],
            max_steps=experts_mod.WEIGHT_MAX_STEPS.get(weight, 4),
            on_step=lambda s: _emit(on_event, "react_step",
                                    {"task_id": task_id, "expert": key,
                                     "step": s}))
        rounds = result["rounds"]
        used = sorted({s["action"] for s in result["steps"]})
        db.finish_expert_run(task_id, key, "done",
                             report_md=result["answer"],
                             trace=result["steps"], rounds=rounds)
        status = "done"
    except Exception as e:  # 单专家失败不拖垮整任务
        db.finish_expert_run(task_id, key, "failed", error=str(e)[:500])
        status = "failed"
    _emit(on_event, "expert_status",
          {"task_id": task_id, "expert": key, "status": status,
           "rounds": rounds})
    return {"expert": key, "status": status, "rounds": rounds, "used": used}


# ---------------------------------------------------------------- 程序化质量指标

def _quality_checks(reports: dict, law_verified: bool,
                    parsed: int) -> dict:
    """四类质量校验（程序化，报告可追溯）。"""
    fact = (f"{parsed} 份材料已解析入感知链" if parsed
            else "无上传材料，全部结论基于任务描述，须人工核实事实")
    law = ("已执行法条检索，全部引用带核验状态标记"
           if law_verified else "未执行法条检索：法律依据部分未过核验闸")
    risk = ("风险分级(🔴🟡🟢)覆盖 "
            + "/".join(k for k, v in reports.items()
                       if any(m in (v or "") for m in ("🔴", "🟡", "🟢")))
            + " 的分报告")
    fmt = f"{len(reports)} 份介入专家分报告全部产出" \
        if all(reports.values()) else "存在缺失分报告，见专家状态"
    return {"事实校验": fact, "法律校验": law,
            "风险校验": risk, "格式校验": fmt}


# ---------------------------------------------------------------- 报告装配

def _assemble_report(task: dict, plan_source: str, runs: list,
                     checks: dict, synth_text: str) -> str:
    # runs 已由调用方按介入深度（core→primary→support）排序
    lines = [f"# {task['id']} · {task['title']} 综合审核意见", ""]
    lines += [f"> 场景：{db.SCENARIOS.get(task['scenario'], task['scenario'])}"
              f" ｜ 排班来源：{plan_source}"
              f" ｜ 生成时间：{db._now()}", ""]
    lines += ["## 质量校验（程序化）", ""]
    lines += [f"- **{k}**：{v}" for k, v in checks.items()]
    lines += ["", "## 综合集成意见", "", synth_text, ""]
    lines += ["## 专家分报告附录（按介入深度排序）", ""]
    for r in runs:
        ex = experts_mod.get(r["expert"]) or {"name": r["expert"]}
        wlabel = experts_mod.WEIGHT_LABEL.get(r.get("role_weight", ""), "")
        head = f"### {ex['name']}（{wlabel}｜ReAct {r.get('rounds', 0)} 轮" \
               f"｜状态 {r['status']}）"
        lines += [head, ""]
        if r.get("focus"):
            lines += [f"分工重点：{r['focus']}", ""]
        lines += [r.get("report_md") or f"（无报告：{r.get('error', '')}）", ""]
    lines += ["---", "*本报告由合同审核助手生成，"
              "AI 内容不构成正式法律意见；质量校验为程序化输出，结论仍须人工复核。*"]
    return "\n".join(lines)


# ---------------------------------------------------------------- 知识候选

def _lift_knowledge(llm, task: dict, report_md: str) -> int:
    """知识两级回写第一级：LLM 提炼候选，
    入 knowledge 表 status=candidate，由用户在知识库页确认。"""
    try:
        raw = llm.chat([
            {"role": "system", "content": prompts.KNOLIFT_SYSTEM},
            {"role": "user", "content":
                f"任务：{task['title']}\n描述：{(task.get('brief') or '')[:800]}\n"
                f"综合报告节选：\n{report_md[:2500]}"},
        ], max_tokens=600)
        m = re.search(r"\[[\s\S]*\]", raw or "")
        items = json.loads(m.group(0)) if m else []
        n = 0
        for it in items[:4]:
            if not isinstance(it, dict) or not it.get("content"):
                continue
            row, err = db.add_knowledge(
                kind=str(it.get("kind", "case")).strip() or "case",
                title=str(it.get("title", ""))[:100],
                content=str(it["content"])[:1000],
                source_task=task["id"])
            if not err:
                n += 1
        return n
    except Exception:
        return 0


# ---------------------------------------------------------------- 主流程

def run_task(task_id: str, on_event=None) -> dict:
    """任务全链路编排。返回执行摘要；前置失败抛 RunError。"""
    task, err = db.get_task(task_id)
    if err:
        raise RunError(err)
    if task["status"] in ("planning", "executing", "synthesizing"):
        raise RunError(f"任务正在运行中（{task['status']}），请勿重复触发")
    if task["status"] == "archived":
        raise RunError("任务已归档，不能再次运行；如需重办请新建任务")
    if not config.llm_ready():
        raise RunError("尚未接入大模型：请在「设置」中填写 API Key 并保存后再运行")
    llm = llm_mod.get_llm()

    # ---- planning：总管排班
    db.update_task(task_id, status="planning")
    _emit(on_event, "task_update", {"task_id": task_id, "status": "planning"})
    plan, plan_source = planner.make_plan(llm, task)
    skipped = {p["expert"]: "场景矩阵判定未介入"
               for p in plan if p["weight"] == "none"}
    if skipped:
        db.skip_expert_runs(task_id, skipped)
        for key in skipped:
            _emit(on_event, "expert_status",
                  {"task_id": task_id, "expert": key, "status": "skipped"})
    db.update_task(task_id, status="executing",
                   plan_json={"source": plan_source, "items": plan})
    _emit(on_event, "task_update", {"task_id": task_id, "status": "executing"})

    # ---- executing：介入专家线程池并行
    active = [p for p in plan if p["weight"] != "none"]
    results = []
    if active:
        with ThreadPoolExecutor(max_workers=min(4, len(active))) as pool:
            futures = [pool.submit(_run_one, llm, task, item, on_event)
                       for item in active]
            results = [f.result() for f in futures]
    done = [r for r in results if r["status"] == "done"]
    if active and not done:
        db.update_task(task_id, status="failed",
                       plan_json={"source": plan_source, "items": plan,
                                  "error": "全部介入专家执行失败",
                                  "details": results})
        _emit(on_event, "task_update", {"task_id": task_id, "status": "failed"})
        raise RunError("全部介入专家执行失败，任务置 failed")

    # ---- synthesizing：程序化指标 + 集成意见 + 装配
    db.update_task(task_id, status="synthesizing")
    _emit(on_event, "task_update",
          {"task_id": task_id, "status": "synthesizing"})
    runs = [r for r in db.get_expert_runs(task_id)
            if r["status"] in ("done", "failed")]
    runs.sort(key=lambda r: _WEIGHT_RANK.get(r.get("role_weight", ""), 9))
    reports = {r["expert"]: r.get("report_md", "") for r in runs
               if r["status"] == "done"}
    files = db.get_task_files(task_id)
    parsed = sum(1 for f in files if f["parsed_status"] == "parsed")
    law_verified = any("search_regulations" in r["used"] for r in results
                       if r["status"] == "done")
    checks = _quality_checks(reports, law_verified, parsed)

    synth_input = "\n\n".join(
        f"【{experts_mod.get(k) and experts_mod.get(k)['name'] or k}分报告】\n"
        f"{v[:3000]}" for k, v in reports.items())
    try:
        synth_text = llm.chat([
            {"role": "system", "content": prompts.SYNTH_SYSTEM},
            {"role": "user", "content":
                f"任务：{task['title']}（{task['id']}）\n"
                f"任务描述：{(task.get('brief') or '')[:800]}\n\n"
                + synth_input},
        ], max_tokens=1500)
    except Exception as e:
        synth_text = f"（集成意见生成失败：{e}。以下分报告与程序化校验仍可用。）"
    report_md = _assemble_report(task, plan_source, runs, checks, synth_text)
    db.save_final_report(task_id, report_md, checks=checks)

    # ---- ready：知识候选入库 + 案例记忆回写 + 清驳回意见
    lifted = _lift_knowledge(llm, task, report_md)
    try:
        memory.save_case_memory(
            task_id,
            summary=f"[{db.SCENARIOS.get(task['scenario'], '')}]"
                    f"{task['title']}：介入专家 {len(done)}/{len(active)}",
            lessons=synth_text[:400])
    except Exception:
        pass
    db.update_task(task_id, status="ready", feedback="")
    _emit(on_event, "task_update", {"task_id": task_id, "status": "ready"})
    return {"task_id": task_id, "status": "ready",
            "plan_source": plan_source,
            "experts": [{"expert": r["expert"], "status": r["status"],
                         "rounds": r.get("rounds", 0)} for r in runs],
            "knowledge_candidates": lifted}


# ---------------------------------------------------------------- 报告追问

def followup(task_id: str, question: str,
             on_event=None) -> tuple[str | None, str | None]:
    """基于综合报告的多轮追问（会话记忆 × ReAct 感知工具）。

    on_event: 可选回调 fn(kind, payload)，每步 ReAct 行动即广播
    ask_step 事件，供前端"追问直播"展示过程进度。
    """
    task, err = db.get_task(task_id)
    if err:
        return None, err
    report, err = db.get_final_report(task_id)
    if err:
        return None, "该任务尚无综合报告，无法追问"
    llm = llm_mod.get_llm()
    mem = memory.ConversationMemory(f"task-{task_id}", llm)
    system = prompts.FOLLOWUP_SYSTEM + "\n\n" + prompts.CHARTER
    user = (f"任务 {task_id}：{task['title']}\n"
            f"综合报告要点：\n{report['content_md'][:2500]}\n\n"
            f"用户追问：{question}")
    try:
        result = react.react_run(
            llm, system, user,
            tool_names=["get_task", "list_task_files", "get_material_text",
                        "search_regulations", "web_search", "search_knowledge"],
            max_steps=5, history=mem.get_messages(),
            on_step=lambda s: _emit(on_event, "ask_step",
                                    {"task_id": task_id, "step": s}))
    except Exception as e:
        return None, f"追问失败: {e}"
    mem.record_turn(question, result["answer"])
    return result["answer"], None
