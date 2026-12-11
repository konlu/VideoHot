#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""
llm.py — 多渠道大模型调用 + 视频文案分析
=========================================
支持渠道（下拉选择，全部走这里统一封装）：
  DeepSeek / 通义千问Qwen / Kimi(Moonshot) / 智谱GLM / OpenAI(GPT)
  / Anthropic(Claude) / 自定义(OpenAI 兼容)

对外主要函数：
  PROVIDERS                      渠道预设（供前端下拉）
  chat(cfg, messages, ...)       统一对话调用，返回文本
  test_connection(cfg)           连通性测试
  analyze_video(cfg, transcript, meta)  返回结构化分析 dict
"""
import json
import re
import requests

# ---------------- 渠道预设 ----------------
# kind: openai = OpenAI 兼容 /chat/completions ; anthropic = Claude /v1/messages
PROVIDERS = {
    "deepseek": {
        "label": "DeepSeek（推荐·便宜·中文强·国内直连）",
        "base": "https://api.deepseek.com",
        "models": ["deepseek-v4-flash", "deepseek-v4-pro", "deepseek-chat", "deepseek-reasoner"],
        "kind": "openai",
        "key_url": "https://platform.deepseek.com/api_keys",
    },
    "qwen": {
        "label": "通义千问 Qwen（阿里 DashScope）",
        "base": "https://dashscope.aliyuncs.com/compatible-mode/v1",
        "models": ["qwen-plus", "qwen-max", "qwen-turbo", "qwen-long"],
        "kind": "openai",
        "key_url": "https://bailian.console.aliyun.com/?apiKey=1",
    },
    "kimi": {
        "label": "Kimi / Moonshot",
        "base": "https://api.moonshot.cn/v1",
        "models": ["moonshot-v1-32k", "moonshot-v1-128k", "moonshot-v1-8k"],
        "kind": "openai",
        "key_url": "https://platform.moonshot.cn/console/api-keys",
    },
    "zhipu": {
        "label": "智谱 GLM",
        "base": "https://open.bigmodel.cn/api/paas/v4",
        "models": ["glm-4-plus", "glm-4-air", "glm-4-flash"],
        "kind": "openai",
        "key_url": "https://bigmodel.cn/usercenter/apikeys",
    },
    "openai": {
        "label": "OpenAI（GPT，国内可能需代理）",
        "base": "https://api.openai.com/v1",
        "models": ["gpt-4o", "gpt-4o-mini", "gpt-4.1", "gpt-4.1-mini"],
        "kind": "openai",
        "key_url": "https://platform.openai.com/api-keys",
    },
    "anthropic": {
        "label": "Anthropic（Claude，国内可能需代理）",
        "base": "https://api.anthropic.com",
        "models": ["claude-3-5-sonnet-latest", "claude-3-5-haiku-latest", "claude-3-7-sonnet-latest"],
        "kind": "anthropic",
        "key_url": "https://console.anthropic.com/settings/keys",
    },
    "custom": {
        "label": "自定义（OpenAI 兼容接口）",
        "base": "",
        "models": [],
        "kind": "openai",
        "key_url": "",
    },
}


def provider_kind(provider: str, cfg_kind: str = "") -> str:
    if cfg_kind:
        return cfg_kind
    return PROVIDERS.get(provider, {}).get("kind", "openai")


def _supports_thinking_toggle(model: str) -> bool:
    return "deepseek-v4" in (model or "").lower()


def _assistant_text(message) -> str:
    """Extract the user-visible answer. Never treat reasoning_content as the result."""
    if isinstance(message, str):
        return message.strip()
    if not isinstance(message, dict):
        return ""
    content = message.get("content")
    if isinstance(content, list):
        parts = []
        for part in content:
            if isinstance(part, str):
                parts.append(part)
            elif isinstance(part, dict):
                parts.append(part.get("text") or "")
        content = "".join(parts)
    elif content is None:
        content = ""
    return str(content).strip()


def _parse_choice(data: dict):
    choices = data.get("choices") if isinstance(data, dict) else None
    if not choices or not isinstance(choices[0], dict):
        raise RuntimeError("模型接口返回格式无效")
    choice = choices[0]
    message = choice.get("message") if isinstance(choice.get("message"), dict) else {}
    text = _assistant_text(message)
    finish = str(choice.get("finish_reason") or "")
    reasoning = str(message.get("reasoning_content") or "").strip()
    return text, finish, bool(reasoning)


def _empty_reply_error(finish: str, had_reasoning: bool) -> str:
    if finish == "length" and had_reasoning:
        return "模型思考占用了全部输出额度，最终回复为空。请重试或更换模型"
    if finish == "length":
        return "模型输出被截断且正文为空，请重试"
    return "模型返回空内容，未写入笔记，请重试"


# ---------------- 统一对话调用 ----------------
def chat(cfg: dict, messages: list, temperature: float = 0.4,
         max_tokens: int = 4096, timeout: int = 180) -> str:
    """
    cfg = {provider, model, base_url, api_key, kind?, thinking?}
    messages = [{"role":"system"/"user"/"assistant", "content": "..."}]
    返回模型回复纯文本。失败抛异常。
    DeepSeek V4 默认关闭思考：思考会占用 max_tokens，容易 HTTP 200 但 content 为空。
    """
    provider = cfg.get("provider", "deepseek")
    model = cfg.get("model") or PROVIDERS.get(provider, {}).get("models", ["?"])[0]
    base = (cfg.get("base_url") or PROVIDERS.get(provider, {}).get("base", "")).rstrip("/")
    key = cfg.get("api_key", "")
    kind = provider_kind(provider, cfg.get("kind", ""))
    if not key:
        raise RuntimeError("未配置 API key")
    if not base:
        raise RuntimeError("未配置接口地址(base_url)")

    if kind == "anthropic":
        # 拆出 system，其余作为 messages
        system = "\n".join(m["content"] for m in messages if m["role"] == "system")
        msgs = [{"role": m["role"], "content": m["content"]}
                for m in messages if m["role"] != "system"]
        url = f"{base}/v1/messages"
        headers = {
            "x-api-key": key,
            "anthropic-version": "2023-06-01",
            "content-type": "application/json",
        }
        payload = {"model": model, "max_tokens": max_tokens,
                   "temperature": temperature, "messages": msgs}
        if system:
            payload["system"] = system
        r = requests.post(url, headers=headers, json=payload, timeout=timeout)
        if r.status_code >= 400:
            raise RuntimeError(f"HTTP {r.status_code}: {r.text[:300]}")
        data = r.json()
        parts = data.get("content", [])
        text = "".join(p.get("text", "") for p in parts if isinstance(p, dict) and p.get("type") == "text").strip()
        if not text:
            raise RuntimeError(_empty_reply_error(str(data.get("stop_reason") or ""), False))
        return text

    # OpenAI 兼容。V4 默认思考会把额度用在 reasoning_content 上，分析任务需要最终正文。
    url = f"{base}/chat/completions"
    headers = {"Authorization": f"Bearer {key}", "Content-Type": "application/json"}
    thinking = bool(cfg["thinking"]) if "thinking" in cfg else False
    tokens = max_tokens
    omit_thinking = False
    last_finish, last_reasoning = "", False
    for _ in range(2):
        payload = {"model": model, "messages": messages,
                   "temperature": temperature, "max_tokens": tokens, "stream": False}
        if _supports_thinking_toggle(model) and not omit_thinking:
            payload["thinking"] = {"type": "enabled" if thinking else "disabled"}
        r = requests.post(url, headers=headers, json=payload, timeout=timeout)
        if r.status_code >= 400:
            err = f"HTTP {r.status_code}: {r.text[:300]}"
            if (not omit_thinking and _supports_thinking_toggle(model)
                    and "thinking" in (r.text or "").lower()):
                omit_thinking = True
                continue
            raise RuntimeError(err)
        text, last_finish, last_reasoning = _parse_choice(r.json())
        if text:
            return text
        thinking = False
        if last_finish == "length":
            tokens = min(max(tokens * 2, 8192), 32000)
    raise RuntimeError(_empty_reply_error(last_finish, last_reasoning))


def test_connection(cfg: dict) -> dict:
    """连通性测试。返回 {ok, msg}。"""
    try:
        out = chat(cfg, [{"role": "user", "content": "回复两个字：可用"}],
                   temperature=0, max_tokens=64, timeout=40)
        return {"ok": True, "msg": f"连接成功，模型回复：{out[:30]}"}
    except Exception as e:
        return {"ok": False, "msg": str(e)[:300]}


# ---------------- JSON 健壮解析 ----------------
def _extract_json(text: str) -> dict:
    t = text.strip()
    # 去掉 ```json ... ``` 围栏
    m = re.search(r"```(?:json)?\s*(.+?)```", t, re.S)
    if m:
        t = m.group(1).strip()
    # 截取第一个平衡的大括号块
    start = t.find("{")
    if start == -1:
        raise ValueError("模型未返回 JSON")
    depth = 0
    in_str = False
    esc = False
    for i in range(start, len(t)):
        c = t[i]
        if in_str:
            if esc:
                esc = False
            elif c == "\\":
                esc = True
            elif c == '"':
                in_str = False
        else:
            if c == '"':
                in_str = True
            elif c == "{":
                depth += 1
            elif c == "}":
                depth -= 1
                if depth == 0:
                    return json.loads(t[start:i + 1])
    return json.loads(t[start:])


# ---------------- 视频分析 ----------------
CATEGORIES = ["认知成长", "学习方法", "情绪心理", "商业财经",
              "职场效率", "健康生活", "内容创作", "其他"]

_SYSTEM = "你是资深短视频/自媒体内容拆解专家，擅长把口播视频的逐字稿做成结构化的爆款拆解笔记。你的输出必须是严格的 JSON。"

_PROMPT_TMPL = """下面是一条 {platform} 视频（时长约 {duration} 秒）的语音识别逐字稿（可能有同音错别字、缺标点）。
请你完成「校正 + 三维度拆解 + 结构化」，并**只输出一个 JSON 对象**（不要任何解释、不要 markdown 围栏）。

【分类必须从下面里选一个最贴切的】：
{cats}

【JSON 结构（严格按字段输出）】：
{{
  "title": "≤20字的中文标题（提炼视频主旨，不要书名号）",
  "category": "上面分类之一",
  "tags": ["3-6个中文标签，不带#"],
  "summary": "一句话总结，可用 **加粗** 突出关键词",
  "track": "赛道定位，如 知识口播·个人成长",
  "hashtags": ["#话题1", "#话题2", "..."],
  "viral_score": "x/25（5个维度合计，每项满分5）",
  "analysis": {{
    "text_content": {{
      "structure": "叙事结构（用 → 串起各段）",
      "voice": "叙事声音/语气/节奏",
      "rhetoric": "修辞手法",
      "keywords": ["6-8个关键词"]
    }},
    "viral_5d": [
      {{"dim": "Hook 钩子", "stars": 5, "note": "分析"}},
      {{"dim": "Emotion 情绪", "stars": 4, "note": "分析"}},
      {{"dim": "Peaks 爆点", "stars": 4, "note": "分析"}},
      {{"dim": "CTA 行动号召", "stars": 4, "note": "分析"}},
      {{"dim": "社交货币", "stars": 4, "note": "分析"}}
    ],
    "style": "风格定位一句话",
    "brainstorm": ["3条可衍生的创意/选题"],
    "tips": ["3条可执行的优化建议（抄作业）"]
  }},
  "structured": [
    {{"h": "一、开场钩子：xxx", "body": "该段落要点，可用 **加粗** 标关键句"}}
  ],
  "corrected_transcript": "校正后的完整文字稿：修正同音错别字、补标点、合理分段（段落之间用两个换行）。不要改变原意、不要增删观点。"
}}

要求：
- structured 按视频实际逻辑分 5-8 段，每段一个小标题(h)和要点(body)。
- viral_5d 必须是上面 5 个维度，stars 为 1-5 的整数。
- corrected_transcript 要完整覆盖全部内容，是可全文检索的正文。
- 严格输出 JSON，键名完全一致。

【逐字稿】：
{transcript}
"""


def analyze_video(cfg: dict, transcript: str, meta: dict) -> dict:
    prompt = _PROMPT_TMPL.format(
        platform=meta.get("source_platform", ""),
        duration=meta.get("duration_sec", 0),
        cats="、".join(CATEGORIES),
        transcript=transcript[:12000],
    )
    out = chat(cfg, [
        {"role": "system", "content": _SYSTEM},
        {"role": "user", "content": prompt},
    ], temperature=0.4, max_tokens=4096)
    data = _extract_json(out)

    # 兜底校正分类
    if data.get("category") not in CATEGORIES:
        data["category"] = "其他"
    if not isinstance(data.get("tags"), list):
        data["tags"] = []
    return data
