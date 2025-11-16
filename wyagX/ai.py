from __future__ import annotations

import typing as t
import tomllib

from openai import OpenAI
try:  # openai>=1.0
    from openai import APIStatusError  # type: ignore
except Exception:  # pragma: no cover
    APIStatusError = Exception

from .config import gitconfig_for_repo, openai_config_get
from .repository import GitRepository


# -------------------------
#   配置解析
# -------------------------
def resolve_openai_config(repo: GitRepository) -> dict[str, str] | None:
    merged = gitconfig_for_repo(repo)
    cfg = openai_config_get(merged)
    if cfg:
        return cfg

    extra = repo.worktree / ".gitconfig"
    if extra.is_file():
        try:
            with open(extra, "rb") as fh:
                data = tomllib.load(fh)
        except Exception:
            pass
        else:
            cfg = openai_config_get(data)
            if cfg:
                return cfg
    return None


def openai_client(config: dict[str, str] | None):
    if config is None:
        raise Exception("OpenAI 配置缺失，请在配置文件中添加 [openai] api_key/model")

    api_key = config.get("api_key")
    model = config.get("model")
    base_url = config.get("base_url")

    if not api_key or not model:
        raise Exception("OpenAI 配置不完整，缺少 api_key 或 model")

    kwargs = {"api_key": api_key}
    if base_url:
        kwargs["base_url"] = base_url

    return OpenAI(**kwargs), model


# -------------------------
#   Responses API 支持检查
# -------------------------
def _supports_responses(client: OpenAI) -> bool:
    return hasattr(client, "responses") and hasattr(client.responses, "create")


def _extract_text_from_response(response) -> str | None:
    text = getattr(response, "output_text", None)
    if isinstance(text, str) and text.strip():
        return text.strip()

    try:
        return response.output[0].content[0].text.strip()
    except Exception:
        return None


# -------------------------
#   主入口：支持 OpenAI + DeepSeek
# -------------------------
def openai_generate(repo: GitRepository, prompt: str, system: str | None = None) -> str:
    config = resolve_openai_config(repo)
    client, model = openai_client(config)

    # 判断是否是“OpenAI 官方接口”
    base_url: str | None = None
    if isinstance(config, dict):
        base_url = config.get("base_url")

    is_openai = (not base_url) or ("api.openai.com" in base_url)

    # -------------------------
    #   优先尝试 Responses API（仅 OpenAI）
    # -------------------------
    if is_openai and _supports_responses(client):
        payload: t.Union[str, list[dict[str, str]]]
        if system is None:
            payload = prompt
        else:
            payload = [
                {"role": "system", "content": system},
                {"role": "user", "content": prompt},
            ]

        try:
            resp = client.responses.create(model=model, input=payload)
            text = _extract_text_from_response(resp)
            if not text:
                raise Exception("AI 未返回有效内容")
            return text

        except APIStatusError as exc:
            status = getattr(exc, "status_code", None)
            err_type = None
            resp_obj = getattr(exc, "response", None)

            if resp_obj is not None:
                try:
                    err = getattr(resp_obj, "error", None) or {}
                    err_type = err.get("type") if isinstance(err, dict) else getattr(err, "type", None)
                except Exception:
                    err_type = None

            # 路由不存在 → 回退到 Chat Completions
            route_missing = (status == 404) and (
                err_type in {None, "route_not_found", "endpoint_not_found"}
            )
            if not route_missing:
                raise

            # fall through to chat completions fallback

    # -------------------------
    #   Chat Completions 兼容路径
    #   适用于：
    #   - DeepSeek
    #   - 任意 OpenAI 兼容端点
    #   - SDK 不支持 Responses
    # -------------------------
    messages: list[dict[str, str]] = []
    if system:
        messages.append({"role": "system", "content": system})
    messages.append({"role": "user", "content": prompt})

    chat = client.chat.completions.create(
        model=model,
        messages=messages,
    )
    content = chat.choices[0].message.content

    if not content:
        raise Exception("AI 未返回有效内容")

    return content.strip()
