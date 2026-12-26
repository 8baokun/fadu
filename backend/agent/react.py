# -*- coding: utf-8 -*-
"""ReAct 循环引擎：Thought → Action(工具) → Observation → 循环。

由 OpenAI Function Calling 驱动：模型返回 tool_calls 即"行动"，
工具输出作为 Observation 回填消息历史，直至模型给出最终正文
或步数耗尽（耗尽后强制去工具做一次收口调用）。

每步记录结构化轨迹 trace，供前端"agent 公堂"展示与审计回溯：
  {"step", "thought", "action", "args", "observation", "ts"}
"""
import json
import time

from . import config, tools

_OBS_SHOW = 800  # 轨迹里保存的观察摘要长度（完整观察仍回填模型）


def _parse_args(raw: str) -> tuple[dict, str | None]:
    """解析工具参数 JSON，容错修复（模型偶尔输出尾逗号/截断）。"""
    if not raw:
        return {}, None
    try:
        return json.loads(raw), None
    except json.JSONDecodeError:
        cleaned = raw.strip().rstrip(",")
        if cleaned and not cleaned.endswith("}"):
            cleaned += "}"
        try:
            return json.loads(cleaned), "参数经容错修复后解析"
        except json.JSONDecodeError as e:
            return {}, f"参数解析失败: {e}"


def react_run(llm, system_prompt: str, user_task: str,
              tool_names: list | None = None,
              max_steps: int | None = None,
              history: list | None = None,
              on_step=None) -> dict:
    """执行一次 ReAct 任务。

    history: 可选的历史消息列表（会话记忆注入位，来自
    ConversationMemory.get_messages()），插在 system 与本次任务之间。
    on_step: 可选回调 fn(step_dict)，每完成一步即调用（WS 直播用），
    回调异常不影响循环。

    Returns:
        {"answer": 最终回答, "steps": 轨迹, "rounds": 循环轮数,
         "truncated": 是否步数耗尽强制收口}
    """
    cfg = config.get_config()
    max_steps = max_steps or int(cfg["max_react_steps"])
    schemas = tools.schemas(tool_names)
    messages = [{"role": "system", "content": system_prompt}]
    messages += history or []
    messages.append({"role": "user", "content": user_task})
    trace = []
    for step in range(1, max_steps + 1):
        content, tool_calls = llm.chat_with_tools(messages, schemas)
        if not tool_calls:
            return {"answer": content or "（模型未产出内容）",
                    "steps": trace, "rounds": step, "truncated": False}
        # Action：逐个执行工具调用，Observation 回填
        messages.append({"role": "assistant",
                         "content": content or "",
                         "tool_calls": tool_calls})
        for tc in tool_calls:
            fn = tc["function"]
            args, fix_note = _parse_args(fn.get("arguments", ""))
            obs = ({"error": fix_note} if fix_note
                   else tools.execute(fn["name"], args))
            if not isinstance(obs, str):
                obs = json.dumps(obs, ensure_ascii=False)
            trace.append({
                "step": len(trace) + 1,
                "thought": (content or "（模型直接选择行动）").strip()[:500],
                "action": fn["name"],
                "args": args,
                "observation": obs[:_OBS_SHOW],
                "ts": time.strftime("%H:%M:%S"),
            })
            if on_step:
                try:
                    on_step(trace[-1])
                except Exception:
                    pass  # 直播回调失败不影响办案
            messages.append({"role": "tool", "tool_call_id": tc["id"],
                             "content": obs})
    # 步数耗尽：去掉工具，强制收口成文
    answer = llm.chat(messages + [{
        "role": "user",
        "content": "步数已用尽。请基于以上全部观察立即给出最终结论，不得再要求查工具。"}])
    return {"answer": answer, "steps": trace, "rounds": max_steps,
            "truncated": True}
