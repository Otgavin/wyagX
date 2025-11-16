from __future__ import annotations

from pathlib import Path

import typer

from .core import (
    app,
    require_repo,
    _commit_parents,
    _find_merge_base,
    _is_ancestor,
)

from ..commit import commit_create, tree_from_index
from ..diffutil import commit_map, snapshot_to_tree, tree_snapshot
from ..objects import GitCommit, GitObject, GitTree
from ..refs import (
    branch_create,
    branch_delete,
    branch_get_active,
    branch_iter,
    iter_ref_shas,
    ref_list,
    ref_resolve,
)
from ..repository import GitRepository
from ..status import summarize_branch, summarize_head_index, summarize_index_worktree
from ..index import GitIndex
from ..worktree import add_paths, checkout_tree, remove_paths, reset_index_from_tree


@app.command(help="List, create, or delete branches")
def branch(
    name: str | None = typer.Argument(
        None,
        help="Branch name to create or delete",
    ),
    delete: bool = typer.Option(
        False,
        "-d",
        "--delete",
        help="Delete the specified branch",
    ),
    start_point: str = typer.Option(
        "HEAD",
        "--start-point",
        help="Create branch at this commit",
    ),
) -> None:
    repo = require_repo()

    if name is None:
        active = branch_get_active(repo)
        head_sha = ref_resolve(repo, "HEAD")
        branches = branch_iter(repo)
        if active is None and head_sha is not None:
            for branch_name, sha in branches.items():
                if sha == head_sha:
                    active = branch_name
                    break
        for branch_name, sha in branches.items():
            # 模拟 `git branch` 输出，当前分支前缀 *
            prefix = "*" if branch_name == active else " "
            typer.echo(f"{prefix} {branch_name} {sha[:7]}")
        return

    if delete:
        branch_delete(repo, name)
        typer.echo(f"Deleted branch {name}")
        return

    sha = GitObject.object_find(repo, start_point, fmt=b"commit", follow=True)
    branch_create(repo, name, sha)
    typer.echo(f"Created branch {name} at {sha[:7]}")


@app.command(help="Checkout a commit or tree into the working directory")
def checkout(
    commit: str = typer.Argument(..., help="The commit (or tree) to checkout"),
    path: Path = typer.Option(
        Path("."),
        "-p",
        "--path",
        metavar="path",
        show_default=True,
        help="The path to checkout into",
    ),
    force: bool = typer.Option(
        False, "--force", "-f", help="Overwrite local changes and remove extra files"
    ),
) -> None:
    repo = require_repo()

    # 解析对象
    sha = GitObject.object_find(repo, commit, follow=True)
    obj = GitObject.object_read(repo, sha)
    if obj is None:
        raise Exception(f"Object {commit} not found")

    commit_sha: str | None = None
    branch_ref: str | None = None

    # 允许 checkout commit 或 tree
    if obj.fmt == b"commit":
        commit_sha = sha
        # 若参数与分支名匹配且 tip 等于该 commit，则记录引用名，便于更新 HEAD
        candidate_ref = f"refs/heads/{commit}"
        if ref_resolve(repo, candidate_ref) == commit_sha:
            branch_ref = candidate_ref

        tree_sha = obj.kvlm[b"tree"].decode("ascii")
        tree = GitObject.object_read(repo, tree_sha)
    elif obj.fmt == b"tree":
        tree = obj
    else:
        raise Exception("Can only checkout commit or tree objects")

    # 准备目标路径
    target_path = path.resolve()
    if path.exists():
        if not path.is_dir():
            raise Exception(f"{path} is not a directory")
    else:
        path.mkdir(parents=True)

    # 仅当写入仓库根（工作区）时，执行覆盖保护 + 对齐清理 + HEAD/index 更新
    if target_path == repo.worktree:
        # 1) 计算 checkout 计划：将写入/将删除/目标需要的路径集合
        to_write, to_delete, want_paths = _plan_checkout(repo, tree, target_path)

        # 2) 复用 status 的口径进行冲突检查
        index = GitIndex.read(repo)
        staged_paths = summarize_head_index(repo, index, return_paths=True)                # set[Path]
        changed_paths, untracked_paths = summarize_index_worktree(repo, index, return_paths=True)  # set[Path], set[Path]

        dirty = set(staged_paths) | set(changed_paths)
        conflicts = (dirty & (to_write | to_delete)) | (set(untracked_paths) & to_write)
        if conflicts and not force:
            msg = "\n".join(f"  {p.as_posix()}" for p in sorted(conflicts))
            raise Exception(
                "Checkout would overwrite local changes:\n"
                f"{msg}\n\n"
                "Use --force to discard local modifications."
            )

        # 3) 对齐清理：按计划删除文件，再清理空目录（完整跳过 .git/.wyagX 子树）
        for rel in sorted(to_delete):
            p = target_path / rel
            if _is_in_gitdir(repo, p):
                continue
            try:
                p.unlink()
            except FileNotFoundError:
                pass

        # 删除空目录（自底向上）
        dirs = sorted([d for d in target_path.rglob("*") if d.is_dir()], reverse=True)
        for d in dirs:
            if _is_in_gitdir(repo, d):
                continue
            rel = d.relative_to(target_path)
            if not any(p == rel or str(p).startswith(str(rel) + "/") for p in want_paths):
                try:
                    d.rmdir()
                except OSError:
                    pass

    checkout_tree(repo, tree, target_path)

    # 更新 HEAD / index（仅当写到工作区根）
    if target_path == repo.worktree:
        if commit_sha is not None:
            head_path = repo.gitdir / "HEAD"
            if branch_ref is not None:
                head_path.write_text(f"ref: {branch_ref}\n", encoding="utf-8")
            else:
                # detached HEAD
                head_path.write_text(f"{commit_sha}\n", encoding="utf-8")
        reset_index_from_tree(repo, tree)

        where = f"{branch_ref}" if branch_ref else (commit_sha or "<tree>")
        typer.echo(f"Checked out {where}{' (force)' if force else ''} into working tree.")
    else:
        typer.echo(f"Checked out tree into: {target_path}")


@app.command(help="Merge another branch or commit into the current branch")
def merge(
    revision: str = typer.Argument(
        ...,
        help="Commit or branch to merge",
    ),
) -> None:
    repo = require_repo()
    current_branch = branch_get_active(repo)
    head_sha = ref_resolve(repo, "HEAD")
    if head_sha is None:
        raise Exception("Current HEAD is unknown; cannot merge")
    if current_branch is None:
        raise Exception("Cannot merge while HEAD is detached")

    target_sha = GitObject.object_find(repo, revision, fmt=b"commit", follow=True)

    if head_sha == target_sha:
        typer.echo("Already up to date")
        return

    if _is_ancestor(repo, head_sha, target_sha):
        commit = GitObject.object_read(repo, target_sha)
        tree_sha = commit.kvlm[b"tree"].decode("ascii")
        tree = GitObject.object_read(repo, tree_sha)
        checkout_tree(repo, tree, repo.worktree)
        reset_index_from_tree(repo, tree)

        branch_path = repo.gitdir / "refs" / "heads" / current_branch
        branch_path.write_text(f"{target_sha}\n", encoding="utf-8")
        (repo.gitdir / "HEAD").write_text(f"ref: refs/heads/{current_branch}\n", encoding="utf-8")
        typer.echo(f"Fast-forward merge to {target_sha[:7]}")
        return

    base_sha = _find_merge_base(repo, head_sha, target_sha)
    if base_sha is None:
        raise Exception("无法找到共同祖先，无法合并")

    base_snapshot = tree_snapshot(repo, commit_map(repo, base_sha))
    head_snapshot = tree_snapshot(repo, commit_map(repo, head_sha))
    target_snapshot = tree_snapshot(repo, commit_map(repo, target_sha))

    result_snapshot = dict(head_snapshot)
    conflicts: list[str] = []

    unified_paths = set(base_snapshot) | set(head_snapshot) | set(target_snapshot)

    for path in sorted(unified_paths):
        base_data = base_snapshot.get(path)
        head_data = head_snapshot.get(path)
        target_data = target_snapshot.get(path)

        if head_data == target_data:
            continue

        if base_data is None:
            if head_data is None:
                result_snapshot[path] = target_data  # type: ignore[index]
            elif target_data is None:
                conflicts.append(path)
            else:
                # 文件在双方新增，保守使用目标版本
                result_snapshot[path] = target_data
            continue

        base_lines = base_data.decode("utf-8", errors="replace").splitlines()
        head_lines = head_data.decode("utf-8", errors="replace").splitlines() if head_data else []
        target_lines = target_data.decode("utf-8", errors="replace").splitlines() if target_data else []

        if head_lines == base_lines:
            result_snapshot[path] = target_data
            continue

        if target_lines == base_lines:
            continue

        if head_lines[: len(base_lines)] == base_lines and target_lines[: len(base_lines)] == base_lines:
            combined = head_lines[:]
            for line in target_lines[len(base_lines):]:
                if line not in combined:
                    combined.append(line)
            result_snapshot[path] = "\n".join(combined).encode("utf-8") + b"\n"
            continue

        conflicts.append(path)

    if conflicts:
        conflict_list = "\n".join(conflicts)
        raise Exception(f"合并产生冲突，手动解决以下文件后再提交：\n{conflict_list}")

    new_tree = snapshot_to_tree(repo, result_snapshot)

    merge_commit = GitCommit()
    merge_commit.kvlm = {
        b"tree": new_tree.encode("ascii"),
        b"parent": [head_sha.encode("ascii"), target_sha.encode("ascii")],
        b"author": b"WyagX User <wyagx@example.com> 0 +0000",
        b"committer": b"WyagX User <wyagx@example.com> 0 +0000",
        None: b"Merge commit\n",
    }
    merge_sha = GitObject.object_write(merge_commit, repo)

    branch_path = repo.gitdir / "refs" / "heads" / current_branch
    branch_path.write_text(f"{merge_sha}\n", encoding="utf-8")
    (repo.gitdir / "HEAD").write_text(f"ref: refs/heads/{current_branch}\n", encoding="utf-8")

    tree = GitObject.object_read(repo, new_tree)
    if isinstance(tree, GitTree):
        checkout_tree(repo, tree, repo.worktree)
        reset_index_from_tree(repo, tree)
    typer.echo(f"Merged {revision} into {current_branch}")


@app.command(help="Reapply commits on top of another base")
def rebase(
    upstream: str = typer.Argument(
        ...,
        help="New base commit or branch",
    ),
) -> None:
    repo = require_repo()
    current_branch = branch_get_active(repo)
    if current_branch is None:
        raise Exception("Rebase requires an active branch (HEAD must not be detached)")

    head_sha = ref_resolve(repo, "HEAD")
    if head_sha is None:
        raise Exception("HEAD is missing; cannot rebase")

    upstream_sha = GitObject.object_find(repo, upstream, fmt=b"commit", follow=True)

    if _is_ancestor(repo, upstream_sha, head_sha):
        typer.echo("Current branch already up to date")
        return

    if _is_ancestor(repo, head_sha, upstream_sha):
        commit = GitObject.object_read(repo, upstream_sha)
        tree_sha = commit.kvlm[b"tree"].decode("ascii")
        tree = GitObject.object_read(repo, tree_sha)
        checkout_tree(repo, tree, repo.worktree)
        reset_index_from_tree(repo, tree)
        branch_path = repo.gitdir / "refs" / "heads" / current_branch
        branch_path.write_text(f"{upstream_sha}\n", encoding="utf-8")
        (repo.gitdir / "HEAD").write_text(f"ref: refs/heads/{current_branch}\n", encoding="utf-8")
        typer.echo("Fast-forward rebase")
        return

    base_sha = _find_merge_base(repo, upstream_sha, head_sha)
    if base_sha is None:
        raise Exception("No common ancestor found; cannot rebase")

    commits_to_replay: list[str] = []
    cursor = head_sha
    while cursor != base_sha:
        parents = _commit_parents(repo, cursor)
        if len(parents) != 1:
            raise Exception("Rebase currently supports only linear history (no merge commits)")
        commits_to_replay.append(cursor)
        cursor = parents[0]
    commits_to_replay.reverse()

    new_parent = upstream_sha
    new_snapshot = tree_snapshot(repo, commit_map(repo, upstream_sha))

    for commit_sha in commits_to_replay:
        commit = GitObject.object_read(repo, commit_sha)
        parent_sha = _commit_parents(repo, commit_sha)[0]

        parent_snapshot = tree_snapshot(repo, commit_map(repo, parent_sha))
        current_snapshot = tree_snapshot(repo, commit_map(repo, commit_sha))

        mut_snapshot = dict(new_snapshot)

        parent_paths = set(parent_snapshot.keys())
        current_paths = set(current_snapshot.keys())

        for path in sorted(parent_paths - current_paths):
            if path in mut_snapshot and mut_snapshot[path] != parent_snapshot[path]:
                raise Exception(f"Conflict deleting {path}; aborting rebase")
            mut_snapshot.pop(path, None)

        for path in sorted(current_paths - parent_paths):
            # 新增文件：直接带入当前 commit 的版本
            mut_snapshot[path] = current_snapshot[path]

        for path in sorted(parent_paths & current_paths):
            parent_data = parent_snapshot[path]
            current_data = current_snapshot[path]
            base_data = mut_snapshot.get(path)
            if base_data is not None and base_data != parent_data:
                raise Exception(f"Conflict modifying {path}; aborting rebase")
            if parent_data == current_data:
                continue
            mut_snapshot[path] = current_data

        new_tree_sha = snapshot_to_tree(repo, mut_snapshot)

        new_commit = GitObject.object_read(repo, commit_sha)
        new_commit.kvlm[b"tree"] = new_tree_sha.encode("ascii")
        new_commit.kvlm[b"parent"] = new_parent.encode("ascii")
        new_parent = GitObject.object_write(new_commit, repo)
        new_snapshot = mut_snapshot

    branch_path = repo.gitdir / "refs" / "heads" / current_branch
    branch_path.write_text(f"{new_parent}\n", encoding="utf-8")

    (repo.gitdir / "HEAD").write_text(f"ref: refs/heads/{current_branch}\n", encoding="utf-8")

    final_commit = GitObject.object_read(repo, new_parent)
    tree_sha = final_commit.kvlm[b"tree"].decode("ascii")
    tree = GitObject.object_read(repo, tree_sha)
    checkout_tree(repo, tree, repo.worktree)
    reset_index_from_tree(repo, tree)
    typer.echo(f"Rebased onto {upstream_sha[:7]}")

def _is_in_gitdir(repo, p: Path) -> bool:
    """
    判断路径 p 是否位于仓库的 gitdir（repo.gitdir）子树内。
    任何 repo.gitdir/* 都必须跳过，避免破坏配置与对象库。
    """
    try:
        return repo.gitdir.resolve() == p.resolve() or repo.gitdir.resolve() in p.resolve().parents
    except FileNotFoundError:
        # 某些中间路径可能不存在；保守返回 False
        return False
    

def _collect_tree_paths(repo, tree, base: Path = Path(".")) -> set[Path]:
    """
    递归收集目标 tree 中应存在的相对路径集合（文件与目录占位）。
    返回的是相对工作区根的 Path 集合（不包含 repo.gitdir）。
    """
    want: set[Path] = set()
    for item in getattr(tree, "items", []):
        rel = base / item.path
        want.add(rel)
        obj = GitObject.object_read(repo, item.sha)
        if obj and getattr(obj, "fmt", b"") == b"tree":
            want |= _collect_tree_paths(repo, obj, rel)

    # 加上所有父目录，便于后续目录是否应保留的判断
    dirs = set()
    for p in list(want):
        for parent in p.parents:
            if parent == Path("."):
                break
            dirs.add(parent)
    return want | dirs


# === 新增辅助函数 ===
def _build_tree_file_set(repo, tree, base: Path = Path(".")) -> set[Path]:
    """递归收集目标 tree 中所有 *文件* 路径（相对工作区的 Path 集合）。"""
    out: set[Path] = set()
    for item in getattr(tree, "items", []):
        rel = base / item.path
        obj = GitObject.object_read(repo, item.sha)
        if obj and getattr(obj, "fmt", b"") == b"tree":
            out |= _build_tree_file_set(repo, obj, rel)
        else:
            out.add(rel)
    return out


def _plan_checkout(repo, target_tree, target_path: Path) -> tuple[set[Path], set[Path], set[Path]]:
    """
    计算 checkout 计划：
      - to_write: 将被创建/覆盖的 *文件* 路径集合（来自目标 tree）
      - to_delete: 当前工作区存在但目标不再需要的 *文件* 路径集合
      - want_paths: 目标需要的所有路径（文件 + 目录），用于判断目录保留与清理
    """
    to_write = _build_tree_file_set(repo, target_tree)
    want_paths = _collect_tree_paths(repo, target_tree)

    to_delete: set[Path] = set()
    for p in target_path.rglob("*"):
        if not p.is_file() or _is_in_gitdir(repo, p):
            continue
        rel = p.relative_to(target_path)
        if rel not in want_paths:
            to_delete.add(rel)

    return to_write, to_delete, want_paths


def _would_overwrite_changes(target_path: Path, repo, tree) -> list[Path]:
    """
    粗略覆盖检测：若写入会覆盖当前已存在且内容不同的文件，收集为冲突列表。
    仅用于保护工作区（不涉及 index 的复杂比较）。
    """
    conflicts: list[Path] = []
    for item in getattr(tree, "items", []):
        rel = Path(item.path)
        dst = target_path / rel
        if _is_in_gitdir(repo, dst):
            # 绝不写入 .git 子树；如出现，直接跳过（双保险）
            continue

        obj = GitObject.object_read(repo, item.sha)
        if obj and getattr(obj, "fmt", b"") == b"tree":
            conflicts += _would_overwrite_changes(target_path / rel, repo, obj)
            continue

        if obj and getattr(obj, "fmt", b"") == b"blob":
            if dst.exists():
                try:
                    cur = dst.read_bytes()
                except Exception:
                    conflicts.append(rel)
                    continue
                new = getattr(obj, "blobdata", None)
                if new is not None and new != cur:
                    conflicts.append(rel)
    return conflicts


def _prune_worktree(target_path: Path, want_paths: set[Path], repo) -> list[Path]:
    """
    删除工作区中不在目标 tree 的文件与空目录；完整跳过 repo.gitdir 子树。
    返回被删除的相对路径列表（用于调试/日志）。
    """
    removed: list[Path] = []

    # 先删文件
    for p in target_path.rglob("*"):
        if _is_in_gitdir(repo, p):
            continue
        if p.is_file():
            rel = p.relative_to(target_path)
            if rel not in want_paths:
                try:
                    p.unlink()
                    removed.append(rel)
                except Exception:
                    pass

    # 再自底向上删空目录
    dirs = sorted([d for d in target_path.rglob("*") if d.is_dir()], reverse=True)
    for d in dirs:
        if _is_in_gitdir(repo, d):
            continue
        rel = d.relative_to(target_path)
        # 若 want 中没有以该目录为前缀的路径，且目录为空 → 删除
        if not any(p == rel or str(p).startswith(str(rel) + "/") for p in want_paths):
            try:
                d.rmdir()
                removed.append(rel)
            except OSError:
                pass

    return removed
