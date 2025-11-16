from __future__ import annotations

"""提交相关工具：从索引构建树对象并生成 commit。"""

from collections import defaultdict
from datetime import datetime, timedelta, timezone
from pathlib import Path
import typing as t

from .index import GitIndex, GitIndexEntry
from .objects import GitCommit, GitObject, GitTree, GitTreeLeaf
from .repository import GitRepository


def tree_from_index(repo: GitRepository, index: GitIndex) -> str:
    """将 index 条目分层聚合，依次写出 tree 对象并返回根 tree 的 SHA。"""
    contents: dict[Path, list[t.Union[GitIndexEntry, tuple[str, str]]]] = defaultdict(list)
    contents[Path(".")]  # ensure root exists

    for entry in index.entries:
        entry_path = Path(entry.name)
        parent = entry_path.parent if entry_path.parent != Path("") else Path(".")
        # 每个条目放入所属父目录的列表，后续按目录自底向上生成 tree
        contents[parent].append(entry)

        for ancestor in entry_path.parents:
            if ancestor == Path("."):
                break
            contents.setdefault(ancestor, [])

    ordered_dirs = sorted(contents.keys(), key=lambda p: len(p.parts), reverse=True)
    last_sha: str | None = None

    for directory in ordered_dirs:
        tree = GitTree()
        items = contents[directory]
        for item in items:
            if isinstance(item, GitIndexEntry):
                leaf_mode = f"{item.mode_type:02o}{item.mode_perms:04o}".encode("ascii")
                leaf_path = Path(item.name).name
                tree.items.append(
                    GitTreeLeaf(mode=leaf_mode, path=leaf_path, sha=item.sha)
                )
            else:
                name, sha = item
                tree.items.append(
                    GitTreeLeaf(mode=b"040000", path=name, sha=sha)
                )
        # 写出当前目录对应的 tree，对应 SHA 会塞回父目录，像链表一样向上汇聚
        last_sha = GitObject.object_write(tree, repo)

        parent = directory.parent if directory != Path(".") else None
        if parent is not None:
            contents[parent].append((directory.name, last_sha))

    if last_sha is None:
        empty_tree = GitTree()
        last_sha = GitObject.object_write(empty_tree, repo)

    return last_sha


def commit_create(
    repo: GitRepository,
    tree_sha: str,
    parent_sha: str | None,
    author: tuple[str, str] | None,
    timestamp: datetime,
    message: str,
) -> str:
    """根据 tree、父提交及作者信息创建新的 commit 对象。"""
    commit = GitCommit()
    commit.kvlm[b"tree"] = tree_sha.encode("ascii")
    if parent_sha:
        commit.kvlm[b"parent"] = parent_sha.encode("ascii")

    author_line = _format_author(author, timestamp)
    commit.kvlm[b"author"] = author_line.encode("utf-8")
    commit.kvlm[b"committer"] = author_line.encode("utf-8")
    # Git 约定正文以空行分隔；strip 再补换行以保证兼容
    commit.kvlm[None] = (message.strip() + "\n").encode("utf-8")

    return GitObject.object_write(commit, repo)


def _format_author(author: tuple[str, str] | None, timestamp: datetime) -> str:
    """格式化 `name <email> timestamp timezone` 字段，兼容缺省作者信息。"""
    # 缺省情况下使用内置身份，确保提交可落盘
    name, email = author if author else ("WyagX User", "wyagx@example.com")
    aware_ts = timestamp if timestamp.tzinfo else timestamp.replace(tzinfo=timezone.utc)
    offset = aware_ts.utcoffset() or timedelta()
    total_seconds = int(offset.total_seconds())
    sign = "+" if total_seconds >= 0 else "-"
    total_seconds = abs(total_seconds)
    hours, remainder = divmod(total_seconds, 3600)
    minutes = remainder // 60
    tz = f"{sign}{hours:02}{minutes:02}"
    return f"{name} <{email}> {int(aware_ts.timestamp())} {tz}"


__all__ = ["commit_create", "tree_from_index"]
