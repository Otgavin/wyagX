from __future__ import annotations

"""工作区状态分析：实现 `status` 命令所需的统计逻辑。"""

from pathlib import Path
import os
import typing as t

from .ignore import GitIgnore, check_ignore, gitignore_read
from .index import GitIndex
from .objects import GitObject
from .refs import branch_get_active, ref_resolve
from .repository import GitRepository


def tree_to_dict(repo: GitRepository, ref: str, *, prefix: str = "") -> dict[str, str]:
    """将 tree 对象递归展开为 {路径: SHA} 的映射，便于比较。"""
    try:
        tree_sha = GitObject.object_find(repo, ref, fmt=b"tree", follow=True)
    except Exception:
        return {}
    tree = GitObject.object_read(repo, tree_sha)
    if tree is None:
        return {}

    result: dict[str, str] = {}
    for leaf in tree.items:
        full_path = f"{prefix}{leaf.path}"
        if leaf.mode.startswith(b"04"):
            result.update(
                tree_to_dict(repo, leaf.sha, prefix=f"{full_path}/"),
            )
        else:
            # 叶子节点是文件：记录路径与 blob SHA，方便 diff
            result[full_path] = leaf.sha
    return result


def summarize_branch(repo: GitRepository) -> str:
    """返回当前分支或游离 HEAD 的描述文本。"""
    branch = branch_get_active(repo)
    if branch is not None:
        return f"On branch {branch}"
    head = ref_resolve(repo, "HEAD") or "unknown"
    return f"HEAD detached at {head}"


def summarize_head_index(
    repo: GitRepository,
    index: GitIndex,
    return_paths: bool = False,
):
    """
    比较 HEAD 与索引。
    - 默认返回: List[str]，用于 status 打印（与原实现兼容）
    - return_paths=True: 返回 Set[Path]，表示“已暂存改动”的路径集合
     （含 new/modified/deleted）
    """
    head = tree_to_dict(repo, "HEAD")           # {name(str): sha(str)}
    staged_lines: List[str] = []
    staged_paths: Set[Path] = set()
    tracked_names = {entry.name for entry in index.entries}

    # 索引中有，而 HEAD 中也有 → modified 或相同
    for entry in index.entries:
        name = entry.name
        if name in head:
            if head[name] != entry.sha:
                staged_lines.append(f"  modified: {name}")
                staged_paths.add(Path(name))
        else:
            # 索引有而 HEAD 没有 → 新文件
            staged_lines.append(f"  new file: {name}")
            staged_paths.add(Path(name))

    # HEAD 中有，但索引没有 → deleted
    for name, _sha in head.items():
        if name not in tracked_names:
            staged_lines.append(f"  deleted: {name}")
            staged_paths.add(Path(name))

    return staged_paths if return_paths else staged_lines


def summarize_index_worktree(
    repo: GitRepository,
    index: GitIndex,
    return_paths: bool = False,
) -> Tuple[List[str], List[Path]] | Tuple[Set[Path], Set[Path]]:
    """
    比较索引与工作区，输出未暂存变化及未跟踪文件。
    - 默认返回: (changes_lines: List[str], untracked_list: List[Path])
    - return_paths=True: (changed_paths: Set[Path], untracked_paths: Set[Path])
    说明：
      * 未暂存变化：索引里有该路径，但工作区内容与索引 blob 不同，或文件消失
      * 未跟踪：工作区存在，但不在索引，且未被 .gitignore 忽略
    """
    ignore = gitignore_read(repo)
    gitdir = repo.gitdir.resolve()

    # 先收集工作区所有文件（排除 .wyagX 子树）
    worktree_files: Set[Path] = set()
    for root, _dirs, files in os.walk(repo.worktree):
        root_path = Path(root).resolve()
        if root_path == gitdir or gitdir in root_path.parents:
            # 忽略 .wyagX 子目录，避免混入内部文件
            continue
        for file in files:
            rel_path = (root_path / file).relative_to(repo.worktree)
            worktree_files.add(rel_path)

    # 计算“未暂存变化”与“未跟踪”
    change_lines: List[str] = []
    changed_paths: Set[Path] = set()
    untracked_paths: Set[Path] = set(worktree_files)

    # 遍历索引，检测与工作区的偏差
    for entry in index.entries:
        rel_path = Path(entry.name)
        full_path = repo.worktree / rel_path

        if not full_path.is_file():
            # 索引里有，但工作区不存在
            change_lines.append(f"  deleted: {entry.name}")
            changed_paths.add(rel_path)
        else:
            # 先用时间戳做快速判断，再比内容 SHA（避免仅元数据变化）
            stat = full_path.stat()
            ctime_ns = entry.ctime[0] * 1_000_000_000 + entry.ctime[1]
            mtime_ns = entry.mtime[0] * 1_000_000_000 + entry.mtime[1]
            if stat.st_ctime_ns != ctime_ns or stat.st_mtime_ns != mtime_ns:
                with open(full_path, "rb") as fh:
                    new_sha = GitObject.object_hash(fh, b"blob")
                if new_sha != entry.sha:
                    change_lines.append(f"  modified: {entry.name}")
                    changed_paths.add(rel_path)

        # 从“候选未跟踪”里移除索引已追踪的路径
        if rel_path in untracked_paths:
            untracked_paths.discard(rel_path)

    # 过滤 .gitignore
    filtered_untracked = [
        p for p in sorted(untracked_paths) if not check_ignore(ignore, p)
    ]
    filtered_untracked_set = {p for p in untracked_paths if not check_ignore(ignore, p)}

    if return_paths:
        return changed_paths, filtered_untracked_set
    return change_lines, filtered_untracked


__all__ = [
    "summarize_branch",
    "summarize_head_index",
    "summarize_index_worktree",
    "tree_to_dict",
]
