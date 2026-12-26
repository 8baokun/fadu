# -*- coding: utf-8 -*-
"""智能体配置加载：config.yaml（backend/ 目录）+ 环境变量覆盖。

优先级：环境变量 > config.yaml > 内置默认值。
环境变量：
  AGENT_LLM_BASE_URL / AGENT_LLM_MODEL / AGENT_LLM_API_KEY
  TAVILY_API_KEY  联网检索 Key（覆盖 config.yaml 的 tavily.api_key）

本平台**必须接入大模型**才能运行：未配置有效 API Key 时服务可启动、
可浏览，但创建运行任务会被拒绝并提示先到「设置」填写 Key。
占位符（sk-xxxx / sk-... / 空）一律视为未配置。
"""
import os
import pathlib

DEFAULTS = {
    "provider": "deepseek",
    "base_url": "https://api.deepseek.com",
    "model": "deepseek-chat",
    "api_key": "",
    "temperature": 0.3,
    "top_p": 0.9,
    "max_tokens": 32000,  # 单次输出上限（DeepSeek 输出最大 64K，法律报告篇幅大留足余量）
    "timeout": 120,
    "max_react_steps": 8,
    # Tavily 联网检索（web_search 工具）；未配置 Key 时工具返回"不可用"观察
    "tavily_api_key": "",
    "tavily_max_results": 5,
    "tavily_include_answer": False,
}

CONFIG_PATH = pathlib.Path(__file__).resolve().parent.parent / "config.yaml"

_cache = None

# 示例/占位符写法：出现这些前缀即视为"未填写真实 Key"
_PLACEHOLDERS = ("sk-...", "sk-xxxx", "your-", "填写", "replace")


def _looks_like_placeholder(key: str) -> bool:
    low = (key or "").strip().lower()
    return (not low) or any(low.startswith(p) for p in _PLACEHOLDERS)


def _parse_simple_yaml(text: str) -> dict:
    """极简 YAML 子集解析（两层 key: value），无 pyyaml 时的降级路径。"""
    root, cur = {}, None
    for raw in text.splitlines():
        line = raw.split(" #")[0].rstrip()
        if not line.strip():
            continue
        indent = len(line) - len(line.lstrip())
        key, _, val = line.strip().partition(":")
        val = val.strip().strip("'\"")
        if indent == 0:
            if val:
                root[key] = val
            else:
                root[key] = {}
                cur = root[key]
        elif cur is not None:
            if val:
                try:
                    cur[key] = float(val) if "." in val else int(val)
                except ValueError:
                    cur[key] = val
    return root


def _load_yaml() -> dict:
    if not CONFIG_PATH.exists():
        return {}
    text = CONFIG_PATH.read_text(encoding="utf-8")
    try:
        import yaml  # 可选依赖
        return yaml.safe_load(text) or {}
    except ImportError:
        return _parse_simple_yaml(text)


def get_config(force_reload: bool = False) -> dict:
    """返回智能体 LLM 配置 dict（含 llm_ready 标志）。"""
    global _cache
    if _cache is not None and not force_reload:
        return _cache
    cfg = dict(DEFAULTS)
    data = _load_yaml()
    llm = data.get("llm") or {}
    gen = data.get("generation") or {}
    for k in ("provider", "base_url", "model", "api_key"):
        if llm.get(k):
            cfg[k] = str(llm[k])
    for k in ("temperature", "top_p", "max_tokens", "timeout"):
        if gen.get(k) is not None:
            cfg[k] = gen[k]
    # Tavily 联网检索段（tvly-... 占位符视为未配置，与 sk-... 同理）
    tav = data.get("tavily") or {}
    if tav.get("api_key"):
        cfg["tavily_api_key"] = str(tav["api_key"])
    if tav.get("max_results") is not None:
        try:
            cfg["tavily_max_results"] = max(1, min(20, int(tav["max_results"])))
        except (TypeError, ValueError):
            pass
    if tav.get("include_answer") is not None:
        v = tav["include_answer"]
        cfg["tavily_include_answer"] = (
            v.strip().lower() in ("1", "true", "yes", "on")
            if isinstance(v, str) else bool(v))
    # 环境变量覆盖
    env_map = {
        "AGENT_LLM_BASE_URL": "base_url",
        "AGENT_LLM_MODEL": "model",
        "AGENT_LLM_API_KEY": "api_key",
        "TAVILY_API_KEY": "tavily_api_key",
    }
    for env, key in env_map.items():
        if os.environ.get(env):
            cfg[key] = os.environ[env]
    cfg["llm_ready"] = not _looks_like_placeholder(cfg["api_key"])
    if (cfg["tavily_api_key"] or "").startswith("tvly-..."):
        cfg["tavily_api_key"] = ""
    _cache = cfg
    return cfg


def llm_ready() -> bool:
    """大模型是否已接入（未接入则不允许运行任务）。"""
    return bool(get_config()["llm_ready"])


def status() -> dict:
    """对外可见的配置状态（隐藏 key）。"""
    cfg = get_config()
    return {
        "provider": cfg["provider"],
        "model": cfg["model"],
        "base_url": cfg["base_url"],
        "llm_ready": cfg["llm_ready"],
        "api_key_set": cfg["llm_ready"],
        "tavily_enabled": bool(cfg["tavily_api_key"]),
        "tavily_max_results": cfg["tavily_max_results"],
    }
