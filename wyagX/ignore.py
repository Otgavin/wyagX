from __future__ import annotations

"""忽略规则模块：负责解析 `.gitignore` 并判断路径是否应被忽略。"""

from dataclasses import dataclass
from fnmatch import fnmatch
from pathlib import Path
import os
import typing as t

from .index import GitIndex
from .objects import GitObject
from .repository import GitRepository


PatternRule = tuple[str, bool]


@dataclass
class GitIgnore:
    """记录仓库全局忽略规则与各目录的 `.gitignore` 配置。"""

    absolute: list[PatternRule]
    scoped: dict[Path, list[PatternRule]]


def _parse_line(raw: str) -> PatternRule | None:
    raw = raw.strip()
    if not raw or raw.startswith("#"):
        return None
    if raw.startswith("!"):
        # 感叹号表示取消忽略
        return (raw[1:], False)
    if raw.startswith("\\"):
        # 反斜线转义首字符
        return (raw[1:], True)
    return (raw, True)


def gitignore_parse(lines: list[str]) -> list[PatternRule]:
    """批量解析配置文件中的规则行。"""
    rules: list[PatternRule] = []
    for line in lines:
        parsed = _parse_line(line)
        if parsed:
            rules.append(parsed)
    return rules


def gitignore_read(repo: GitRepository) -> GitIgnore:
    """读取仓库层、用户层及工作区中的 ignore 文件，合并成统一结构。"""
    ignore = GitIgnore(absolute=[], scoped={})

    repo_file = repo.gitdir / "info" / "exclude"
    if repo_file.is_file():
        lines = repo_file.read_text(encoding="utf-8").splitlines()
        ignore.absolute.extend(gitignore_parse(lines))

    config_home = Path(os.environ.get("XDG_CONFIG_HOME", "~/.config")).expanduser()
    global_file = config_home / "wyagX" / "ignore"
    if global_file.is_file():
        lines = global_file.read_text(encoding="utf-8").splitlines()
        ignore.absolute.extend(gitignore_parse(lines))

    # 先读取工作区中实际存在的 .gitignore
    worktree = repo.worktree
    scoped_paths: dict[Path, list[PatternRule]] = {}
    for file in worktree.rglob(".gitignore"):
        try:
            if file.is_relative_to(repo.gitdir):
                continue
        except AttributeError:
            # Python < 3.9 fallback（保持兼容）
            if repo.gitdir in file.parents:
                continue
        try:
            rel_parent = file.parent.relative_to(worktree)
        except ValueError:
            continue
        parent_key = rel_parent if rel_parent != Path("") else Path(".")
        lines = file.read_text(encoding="utf-8").splitlines()
        scoped_paths[parent_key] = gitignore_parse(lines)

    # 对于仅存在于索引中的 .gitignore（工作区缺失），继续从 blob 读取
    index = GitIndex.read(repo)
    for entry in index.entries:
        if entry.name == ".gitignore" or entry.name.endswith("/.gitignore"):
            parent = Path(entry.name).parent if "/" in entry.name else Path(".")
            if parent in scoped_paths:
                continue
            blob = GitObject.object_read(repo, entry.sha)
            if blob is None:
                continue
            lines = blob.blobdata.decode("utf-8").splitlines()
            scoped_paths[parent] = gitignore_parse(lines)

    ignore.scoped = scoped_paths
    return ignore


def _apply_rules(rules: list[PatternRule], relative_path: Path) -> bool | None:
    """根据规则匹配给定相对路径，返回三态布尔结果。"""
    result: bool | None = None
    text = relative_path.as_posix()
    for pattern, is_ignore in rules:
        if fnmatch(text, pattern):
            result = is_ignore
    return result


def check_ignore(ignore: GitIgnore, path: Path) -> bool:
    """判断相对路径是否被忽略；若是绝对路径则抛出异常。"""
    if path.is_absolute():
        raise Exception("Path must be relative to the repository root")

    relative = path
    parents = [relative.parent]
    while parents[-1] != Path("."):
        parents.append(parents[-1].parent)

    for parent in parents:
        scoped_rules = ignore.scoped.get(parent)
        if scoped_rules:
            match = _apply_rules(scoped_rules, relative.relative_to(parent) if parent != Path(".") else relative)
            if match is not None:
                return match

    match = _apply_rules(ignore.absolute, relative)
    return bool(match)


__all__ = ["GitIgnore", "check_ignore", "gitignore_read"]
