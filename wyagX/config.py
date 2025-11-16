from __future__ import annotations

from pathlib import Path
import os
import typing as t

if t.TYPE_CHECKING:  # pragma: no cover
    from .repository import GitRepository

import tomllib


def gitconfig_read() -> dict[str, t.Any]:
    xdg_config_home = Path(
        os.environ.get("XDG_CONFIG_HOME", "~/.config")
    ).expanduser()
    # 参考 Git 的查找顺序，先从 XDG，其次是传统 ~/.gitconfig
    configfiles = [
        xdg_config_home / "git" / "config",
        Path("~/.gitconfig").expanduser(),
    ]

    config: dict[str, t.Any] = {}
    for cf_path in configfiles:
        if cf_path.is_file():
            with open(cf_path, "rb") as fh:
                try:
                    data = tomllib.load(fh)
                except tomllib.TOMLDecodeError:
                    # 忽略非 TOML 格式的传统 Git 配置文件。
                    continue
                config = _deep_merge(config, data)
    return config


def gitconfig_user_get(config: dict[str, t.Any]) -> tuple[str, str] | None:
    user = config.get("user")
    if not isinstance(user, dict):
        return None
    name = user.get("name")
    email = user.get("email")
    if isinstance(name, str) and isinstance(email, str):
        return (name, email)
    return None


def _deep_merge(base: dict[str, t.Any], new: dict[str, t.Any]) -> dict[str, t.Any]:
    result = dict(base)
    for key, value in new.items():
        if (
            key in result
            and isinstance(result[key], dict)
            and isinstance(value, dict)
        ):
            # 遇到嵌套 dict 时递归合并，实现“后覆盖前”的逻辑
            result[key] = _deep_merge(result[key], value)
        else:
            result[key] = value
    return result


def gitconfig_for_repo(repo: "GitRepository | None" = None) -> dict[str, t.Any]:
    """返回合并后的配置：先加载全局配置，再叠加仓库配置。"""
    config = gitconfig_read()
    if repo is None:
        return config

    repo_conf = getattr(repo, "conf", None)
    if isinstance(repo_conf, dict):
        config = _deep_merge(config, repo_conf)
    return config


def openai_config_get(config: dict[str, t.Any]) -> dict[str, str] | None:
    section = config.get("openai")
    if not isinstance(section, dict):
        return None
    api_key = section.get("api_key")
    model = section.get("model")
    base_url = section.get("base_url")
    if isinstance(api_key, str) and isinstance(model, str):
        result = {"api_key": api_key, "model": model}
        if isinstance(base_url, str) and base_url.strip():
            result["base_url"] = base_url.strip()
        return result
    return None


__all__ = [
    "gitconfig_read",
    "gitconfig_user_get",
    "gitconfig_for_repo",
    "openai_config_get",
]
