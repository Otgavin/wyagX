from __future__ import annotations

from datetime import datetime
from pathlib import Path
import typing as t

import typer

from ..objects import GitCommit, GitObject, GitTreeLeaf
from ..refs import iter_ref_shas, ref_list, ref_resolve
from ..repository import GitRepository


app = typer.Typer()


def main() -> None:
    app()


def require_repo(path: Path | None = None) -> GitRepository:
    try:
        return GitRepository.repo_find(path)
    except Exception as exc:
        # 在 CLI 层转换为用户友好的错误提示
        typer.echo(f"错误：{exc}", err=True)
        raise typer.Exit(1) from exc


def _commit_file_lines(repo: GitRepository, commit_sha: str, path: Path) -> list[str] | None:
    from ..diffutil import commit_map, blob_data

    mapping = commit_map(repo, commit_sha)
    blob_sha = mapping.get(path.as_posix())
    if blob_sha is None:
        return None
    data = blob_data(repo, blob_sha)
    return data.decode("utf-8", errors="replace").splitlines()


def _collect_ancestors(repo: GitRepository, sha: str) -> dict[str, int]:
    distances = {sha: 0}
    queue = [sha]
    while queue:
        current = queue.pop(0)
        distance = distances[current]
        for parent in _commit_parents(repo, current):
            if parent not in distances:
                # 记录每个祖先到起点的距离，便于 merge-base 计算
                distances[parent] = distance + 1
                queue.append(parent)
    return distances


def _find_merge_base(repo: GitRepository, left: str, right: str) -> str | None:
    left_dist = _collect_ancestors(repo, left)
    right_dist = _collect_ancestors(repo, right)
    candidates = set(left_dist.keys()) & set(right_dist.keys())
    if not candidates:
        return None
    # 选择距离和最小的共同祖先
    return min(candidates, key=lambda sha: left_dist[sha] + right_dist[sha])


def _commit_parents(repo: GitRepository, sha: str) -> list[str]:
    commit = GitObject.object_read(repo, sha)
    if commit is None or getattr(commit, "fmt", b"") != b"commit":
        return []
    parents = commit.kvlm.get(b"parent", [])
    if isinstance(parents, bytes):
        parents = [parents]
    return [parent.decode("ascii") for parent in parents]


def _is_ancestor(repo: GitRepository, ancestor: str, descendant: str) -> bool:
    stack = [descendant]
    visited: set[str] = set()
    while stack:
        current = stack.pop()
        if current == ancestor:
            return True
        if current in visited:
            continue
        visited.add(current)
        stack.extend(_commit_parents(repo, current))
    return False


def _resolve_roots(repo: GitRepository, commit: str, all_refs: bool) -> list[str]:
    if all_refs:
        refs = ref_list(repo)
        seen: set[str] = set()
        roots: list[str] = []
        for sha in iter_ref_shas(refs):
            if sha and sha not in seen and GitObject.object_read(repo, sha) is not None:
                roots.append(sha)
                seen.add(sha)
        head_sha = ref_resolve(repo, "HEAD")
        if head_sha and head_sha not in seen and GitObject.object_read(repo, head_sha) is not None:
            roots.append(head_sha)
            seen.add(head_sha)
        if not roots:
            raise Exception("No commits found via references")
        return roots
    # 默认仅从用户指定的 commit 起点向后遍历
    start = GitObject.object_find(repo, commit, fmt=b"commit", follow=True)
    return [start]


def _collect_topo(repo: GitRepository, roots: list[str]) -> list[str]:
    visited: set[str] = set()
    order: list[str] = []

    def dfs(sha: str) -> None:
        if sha in visited:
            return
        visited.add(sha)
        for parent in _commit_parents(repo, sha):
            dfs(parent)
        # 先处理父节点再 append，可得到拓扑序
        order.append(sha)

    for root in roots:
        dfs(root)
    order.reverse()
    return order


def _collect_branch_labels(repo: GitRepository) -> dict[str, list[str]]:
    mapping: dict[str, list[str]] = {}
    from ..refs import branch_iter, branch_get_active

    branches = branch_iter(repo)
    for name, sha in branches.items():
        mapping.setdefault(sha, []).append(name)
    head_sha = ref_resolve(repo, "HEAD")
    active = branch_get_active(repo)
    if head_sha:
        if active and branches.get(active) == head_sha:
            head_label = f"HEAD -> {active}"
        else:
            head_label = "HEAD"
        # HEAD 可能与分支重合，也可能处于游离态
        mapping.setdefault(head_sha, []).insert(0, head_label)
    return mapping


def _format_message(commit: GitCommit) -> str:
    message = commit.kvlm.get(None, b"").decode("utf-8", errors="replace").strip()
    return message.split("\n", 1)[0]
