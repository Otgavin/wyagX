from __future__ import annotations

"""工作区操作：包含 checkout、add、rm 等命令共用的帮助函数。"""

from pathlib import Path
import typing as t

from .index import GitIndex, GitIndexEntry
from .objects import GitObject, GitTree
from .repository import GitRepository


def checkout_tree(repo: GitRepository, tree: GitTree, destination: Path) -> None:
    """递归将 tree 对象写入目标目录，构造工作区快照。"""
    destination.mkdir(parents=True, exist_ok=True)

    for leaf in tree.items:
        obj = GitObject.object_read(repo, leaf.sha)
        if obj is None:
            continue
        target = destination / leaf.path
        if obj.fmt == b"tree":
            # 目录：递归创建
            checkout_tree(repo, obj, target)
        elif obj.fmt == b"blob":
            target.parent.mkdir(parents=True, exist_ok=True)
            with open(target, "wb") as fh:
                fh.write(obj.blobdata)


def reset_index_from_tree(repo: GitRepository, tree: GitTree) -> None:
    """用指定 tree 的快照重置索引，使其与工作区同步。"""
    entries: list[GitIndexEntry] = []

    def _collect(current: GitTree, prefix: Path) -> None:
        for leaf in current.items:
            if leaf.mode.startswith(b"04"):
                subtree = GitObject.object_read(repo, leaf.sha)
                if isinstance(subtree, GitTree):
                    _collect(subtree, prefix / leaf.path)
                continue

            rel_path = (prefix / leaf.path)
            full_path = repo.worktree / rel_path
            if not full_path.exists():
                continue

            stat = full_path.stat()
            mode_type = int(leaf.mode[:2], 8)
            mode_perms = int(leaf.mode[2:], 8)

            # 构造新的 GitIndexEntry，沿用工作区最新的 stat 元数据
            entries.append(
                GitIndexEntry(
                    ctime=(int(stat.st_ctime), stat.st_ctime_ns % 1_000_000_000),
                    mtime=(int(stat.st_mtime), stat.st_mtime_ns % 1_000_000_000),
                    dev=stat.st_dev,
                    ino=stat.st_ino,
                    mode_type=mode_type,
                    mode_perms=mode_perms,
                    uid=stat.st_uid,
                    gid=stat.st_gid,
                    fsize=stat.st_size,
                    sha=leaf.sha,
                    flag_assume_valid=False,
                    flag_stage=0,
                    name=rel_path.as_posix(),
                )
            )

    _collect(tree, Path("."))
    entries.sort(key=lambda entry: entry.name)
    GitIndex(version=2, entries=entries).write(repo)


def remove_paths(
    repo: GitRepository,
    paths: list[Path],
    *,
    delete: bool = True,
    skip_missing: bool = False,
    index: GitIndex | None = None,
    persist: bool = True,
) -> tuple[GitIndex, set[Path]]:
    """从索引中移除指定路径，必要时同步删除工作区文件。"""
    index = index or GitIndex.read(repo)
    targets = _normalize_relative_paths(repo, paths)

    kept: list[GitIndexEntry] = []
    removed: set[Path] = set()
    matched_targets: set[Path] = set()

    def _matches(entry_path: Path, target: Path) -> bool:
        if entry_path == target:
            return True
        try:
            return entry_path.is_relative_to(target)
        except ValueError:
            return False

    for entry in index.entries:
        entry_path = Path(entry.name)
        if any(_matches(entry_path, target) for target in targets):
            removed.add(entry_path)
            for target in targets:
                if _matches(entry_path, target):
                    matched_targets.add(target)
            if delete:
                full = repo.worktree / entry_path
                if full.exists():
                    full.unlink()
        else:
            kept.append(entry)

    if not skip_missing:
        missing = targets - matched_targets
        if missing:
            missing_str = ", ".join(str(path) for path in sorted(missing))
            raise Exception(f"Paths not found in index: {missing_str}")

    index.entries = kept
    if persist:
        index.write(repo)

    return index, targets


def add_paths(repo: GitRepository, paths: list[Path]) -> None:
    """将路径列表加入索引：写入 blob、更新元数据并持久化 index。"""
    index = GitIndex.read(repo)
    index, targets = remove_paths(
        repo,
        paths,
        delete=False,
        skip_missing=True,
        index=index,
        persist=False,
    )

    for rel_path in sorted(targets):
        full_path = repo.worktree / rel_path
        if not full_path.is_file():
            raise Exception(f"Path {rel_path} is not a regular file")

        with open(full_path, "rb") as fh:
            sha = GitObject.object_hash(fh, b"blob", repo)

        stat = full_path.stat()
        ctime = (int(stat.st_ctime), stat.st_ctime_ns % 1_000_000_000)
        mtime = (int(stat.st_mtime), stat.st_mtime_ns % 1_000_000_000)
        mode_type = 0b1000
        mode_perms = stat.st_mode & 0o777

        # 新条目直接 append，稍后统一写盘
        index.entries.append(
            GitIndexEntry(
                ctime=ctime,
                mtime=mtime,
                dev=stat.st_dev,
                ino=stat.st_ino,
                mode_type=mode_type,
                mode_perms=mode_perms,
                uid=stat.st_uid,
                gid=stat.st_gid,
                fsize=stat.st_size,
                sha=sha,
                flag_assume_valid=False,
                flag_stage=0,
                name=rel_path.as_posix(),
            )
        )

    index.write(repo)


def _normalize_relative_paths(repo: GitRepository, paths: list[Path]) -> set[Path]:
    """将输入路径归一化为相对于工作区的相对路径并校验合法性。"""
    worktree = repo.worktree.resolve()
    targets: set[Path] = set()

    for raw in paths:
        candidate = Path(raw)
        absolute = candidate if candidate.is_absolute() else (worktree / candidate)
        absolute = absolute.resolve()
        try:
            relative = absolute.relative_to(worktree)
        except ValueError as exc:
            # 禁止添加工作区外的路径，防止误删系统文件
            raise Exception(f"Path {raw} is outside the working tree") from exc
        targets.add(relative)

    return targets


__all__ = ["add_paths", "checkout_tree", "remove_paths", "reset_index_from_tree"]
