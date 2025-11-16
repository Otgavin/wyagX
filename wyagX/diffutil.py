from __future__ import annotations

"""差异工具：提供树/工作区快照的收集与比较逻辑。"""

from pathlib import Path
import typing as t
import os
import hashlib

from .objects import GitBlob, GitObject, GitTree, GitTreeLeaf
from .repository import GitRepository


def _collect_tree(repo: GitRepository, tree: GitTree, base: Path) -> dict[str, str]:
    result: dict[str, str] = {}
    for leaf in tree.items:
        path = (base / leaf.path).as_posix()
        if leaf.mode.startswith(b"04"):
            # 目录项：递归下潜，累积子项路径
            subtree = GitObject.object_read(repo, leaf.sha)
            if isinstance(subtree, GitTree):
                result.update(_collect_tree(repo, subtree, Path(path)))
        else:
            # 普通文件：记录路径 -> blob SHA
            result[path] = leaf.sha
    return result


def tree_map(repo: GitRepository, ref: str) -> dict[str, str]:
    sha = GitObject.object_find(repo, ref, fmt=b"tree", follow=True)
    tree = GitObject.object_read(repo, sha)
    if not isinstance(tree, GitTree):
        return {}
    return _collect_tree(repo, tree, Path("."))


def tree_entries(repo: GitRepository, ref: str) -> dict[str, GitTreeLeaf]:
    sha = GitObject.object_find(repo, ref, fmt=b"tree", follow=True)
    tree = GitObject.object_read(repo, sha)
    if not isinstance(tree, GitTree):
        return {}

    result: dict[str, GitTreeLeaf] = {}

    def walk(current: GitTree, prefix: Path) -> None:
        for leaf in current.items:
            path = (prefix / leaf.path).as_posix()
            if leaf.mode.startswith(b"04"):
                # 为每层目录保留原始 GitTreeLeaf，便于恢复 mode 等元信息
                subtree = GitObject.object_read(repo, leaf.sha)
                if isinstance(subtree, GitTree):
                    walk(subtree, Path(path))
            else:
                result[path] = leaf

    walk(tree, Path("."))
    return result


def commit_map(repo: GitRepository, ref: str) -> dict[str, str]:
    commit_sha = GitObject.object_find(repo, ref, fmt=b"commit", follow=True)
    commit = GitObject.object_read(repo, commit_sha)
    if commit is None:
        return {}
    tree_sha = commit.kvlm[b"tree"].decode("ascii")
    tree = GitObject.object_read(repo, tree_sha)
    if not isinstance(tree, GitTree):
        return {}
    # commit -> tree -> 路径映射，外层逻辑共用
    return _collect_tree(repo, tree, Path("."))


def commit_entries(repo: GitRepository, ref: str) -> dict[str, GitTreeLeaf]:
    commit_sha = GitObject.object_find(repo, ref, fmt=b"commit", follow=True)
    commit = GitObject.object_read(repo, commit_sha)
    if commit is None:
        return {}
    tree_sha = commit.kvlm[b"tree"].decode("ascii")
    return tree_entries(repo, tree_sha)


def blob_data(repo: GitRepository, sha: str) -> bytes:
    obj = GitObject.object_read(repo, sha)
    if isinstance(obj, GitBlob):
        return obj.blobdata
    raise Exception(f"Object {sha} is not a blob")


def working_tree_snapshot(repo: GitRepository) -> dict[str, bytes]:
    result: dict[str, bytes] = {}
    gitdir_prefix = repo.gitdir
    for root, _, files in os.walk(repo.worktree):
        root_path = Path(root)
        if gitdir_prefix in root_path.parents or root_path == gitdir_prefix:
            # 跳过 .git 以防破坏仓库内部文件
            continue
        for fname in files:
            full_path = root_path / fname
            rel_path = full_path.relative_to(repo.worktree).as_posix()
            with open(full_path, "rb") as fh:
                result[rel_path] = fh.read()
    return result


def tree_snapshot(repo: GitRepository, mapping: dict[str, str]) -> dict[str, bytes]:
    return {path: blob_data(repo, sha) for path, sha in mapping.items()}


def sha_blob(data: bytes) -> str:
    return hashlib.sha1(data).hexdigest()


def write_blob(repo: GitRepository, data: bytes) -> str:
    blob = GitBlob()
    blob.blobdata = data
    return GitObject.object_write(blob, repo)


def snapshot_to_tree(repo: GitRepository, snapshot: dict[str, bytes]) -> str:
    """根据路径-内容映射写出新的 tree 对象并返回 SHA。"""

    def build_node(node: t.Any) -> str:
        tree = GitTree()
        for name, value in sorted(node.items()):
            if isinstance(value, dict):
                sha = build_node(value)
                tree.items.append(GitTreeLeaf(mode=b"040000", path=name, sha=sha))
            else:
                sha = write_blob(repo, value)
                tree.items.append(GitTreeLeaf(mode=b"100644", path=name, sha=sha))
        return GitObject.object_write(tree, repo)

    root: dict[str, t.Any] = {}
    for path, data in snapshot.items():
        current = root
        parts = Path(path).parts
        for part in parts[:-1]:
            # 逐级构造嵌套 dict，确保目录节点存在
            current = current.setdefault(part, {})
        current[parts[-1]] = data

    return build_node(root)


__all__ = [
    "blob_data",
    "commit_map",
    "commit_entries",
    "snapshot_to_tree",
    "tree_entries",
    "tree_map",
    "tree_snapshot",
    "working_tree_snapshot",
    "write_blob",
]
