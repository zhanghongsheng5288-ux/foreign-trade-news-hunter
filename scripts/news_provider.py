"""Optional DeepSeek access. Disabled unless this run explicitly opts in."""
from __future__ import annotations

import json
from http.client import HTTPException
from news_http import read_bounded
import os
from urllib.error import HTTPError, URLError
from urllib.request import HTTPRedirectHandler, Request, build_opener

_DEEPSEEK_BASE = "https://api.deepseek.com"


class NoRedirect(HTTPRedirectHandler):
    def redirect_request(self, req, fp, code, msg, headers, newurl):
        return None


def _key(provider: str) -> str | None:
    if provider != "deepseek" or os.environ.get("TRADE_NEWS_USE_DEEPSEEK") != "1":
        return None
    return os.environ.get("DEEPSEEK_API_KEY", "").strip() or None


def _request_json(url: str, payload: dict, key: str, label: str, timeout: int) -> dict:
    if url not in {_DEEPSEEK_BASE + suffix for suffix in ("/v1/tools/search", "/v1/tools/fetch", "/chat/completions")}:
        raise ValueError("接口地址不匹配")
    request = Request(
        url,
        data=json.dumps(payload, ensure_ascii=False).encode("utf-8"),
        headers={"Authorization": f"Bearer {key}", "Content-Type": "application/json"},
        method="POST",
    )
    try:
        with build_opener(NoRedirect()).open(request, timeout=timeout) as response:
            result = json.loads(read_bounded(response, 3_000_000))
    except HTTPError as error:
        details = {
            401: "密钥无效，请检查自己的本地配置",
            402: "账户余额不足",
            403: "当前账户无调用权限",
            429: "触发调用频率限制，请稍后重试",
        }
        detail = details.get(error.code, f"接口返回 HTTP {error.code}，请稍后重试")
        raise RuntimeError(f"{label}：{detail}") from error
    except (URLError, TimeoutError, OSError, HTTPException) as error:
        raise RuntimeError(f"{label}连接失败，请稍后重试") from error
    except (ValueError, UnicodeError) as error:
        raise RuntimeError(f"{label}返回内容无法识别，请稍后重试") from error
    if not isinstance(result, dict):
        raise RuntimeError(f"{label}返回内容格式不正确")
    return result


def _model_json(
    provider: str, key: str, instructions: str, user_input: dict,
    schema: dict, schema_name: str, example: dict, max_tokens: int,
) -> dict:
    label = "DeepSeek"
    user_text = json.dumps(user_input, ensure_ascii=False)
    if provider == "deepseek":
        payload = {
            "model": os.environ.get("DEEPSEEK_MODEL") or "deepseek-flash",
            "messages": [
                {"role": "system", "content": instructions + "\nJSON 格式示例：" + json.dumps(example, ensure_ascii=False)},
                {"role": "user", "content": user_text},
            ],
            "thinking": {"type": "disabled"},
            "response_format": {"type": "json_object"},
            "max_tokens": max_tokens,
        }
        result = _request_json(f"{_DEEPSEEK_BASE}/chat/completions", payload, key, label, 25)
        choices = result.get("choices")
        choice = choices[0] if isinstance(choices, list) and choices else None
        if not isinstance(choice, dict) or choice.get("finish_reason") != "stop":
            raise RuntimeError(f"{label}未完成回答，请重试")
        message = choice.get("message")
        content = message.get("content") if isinstance(message, dict) else None
    else:
        raise ValueError("仅支持显式启用的 DeepSeek")
    if not isinstance(content, str) or not content.strip():
        raise RuntimeError(f"{label}未返回可用文字，请重试")
    try:
        data = json.loads(content)
    except ValueError as error:
        raise RuntimeError(f"{label}返回内容无法识别，请重试") from error
    if not isinstance(data, dict):
        raise RuntimeError(f"{label}返回内容格式不正确")
    return data
