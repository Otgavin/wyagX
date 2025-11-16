from __future__ import annotations

"""引用管理：提供创建、解析与罗列 Git 引用的工具函数。"""

from pathlib import Path
import typing as t

from .repository import GitRepository


def ref_create(repo: GitRepository, ref: str, sha: str) -> None:
    """在 `refs` 空间下创建或覆盖引用文件。"""
    path = repo.gitdir / "refs" / ref
    path.parent.mkdir(parents=True, exist_ok=True)
    # Git 引用文件内容就是目标 SHA
    path.write_text(f"{sha}\n", encoding="utf-8")


def ref_resolve(repo: GitRepository, ref: str | Path) -> str | None:
    """读取引用并展开符号引用；若不存在则返回 None。"""
    path = repo.gitdir / Path(ref)
    if not path.is_file():
        return None

    data = path.read_text(encoding="utf-8").strip()
    if data.startswith("ref: "):
        target = data[5:]
        # 符号引用：递归解引用直至拿到最终 SHA
        return ref_resolve(repo, target)
    return data


def ref_list(
    repo: GitRepository, path: Path | None = None
) -> dict[str, str | dict[str, t.Any]]:
    """递归列出指定目录下的所有引用，返回层级结构的字典。"""
    base = path if path is not None else repo.gitdir / "refs"
    result: dict[str, str | dict[str, t.Any]] = {}

    if not base.exists():
        return result

    for entry in sorted(base.iterdir()):
        if entry.is_dir():
            result[entry.name] = ref_list(repo, entry)
        else:
            rel = entry.relative_to(repo.gitdir).as_posix()
            resolved = ref_resolve(repo, rel)
            if resolved:
                # 叶子节点直接存储 SHA，便于后续 flatten
                result[entry.name] = resolved
    return result


def iter_ref_shas(refs: dict[str, t.Any]) -> list[str]:
    """将 ref_list 的嵌套结构拍平成 SHA 列表。"""
    shas: list[str] = []
    for value in refs.values():
        if isinstance(value, dict):
            shas.extend(iter_ref_shas(value))
        elif isinstance(value, str):
            shas.append(value)
    return shas


def branch_get_active(repo: GitRepository) -> str | None:
    """解析 HEAD 当前指向的分支名，游离状态下返回 None。"""
    head_file = repo.gitdir / "HEAD"
    data = head_file.read_text(encoding="utf-8").strip()
    if data.startswith("ref: refs/heads/"):
        return data[len("ref: refs/heads/") :]
    return None


def branch_iter(repo: GitRepository) -> dict[str, str]:
    """返回所有本地分支及其指向的提交哈希。"""
    heads_dir = repo.gitdir / "refs" / "heads"
    branches: dict[str, str] = {}
    if not heads_dir.exists():
        return branches

    for entry in sorted(heads_dir.rglob("*")):
        if entry.is_dir():
            continue
        rel = entry.relative_to(heads_dir).as_posix()
        sha = ref_resolve(repo, f"refs/heads/{rel}")
        if sha:
            branches[rel] = sha
    return branches


def branch_create(repo: GitRepository, name: str, sha: str) -> None:
    branch_path = repo.gitdir / "refs" / "heads" / name
    if branch_path.exists():
        raise Exception(f"Branch {name} already exists")
    branch_path.parent.mkdir(parents=True, exist_ok=True)
    branch_path.write_text(f"{sha}\n", encoding="utf-8")


def branch_delete(repo: GitRepository, name: str) -> None:
    active = branch_get_active(repo)
    if active == name:
        raise Exception("Cannot delete the current checked out branch")
    branch_path = repo.gitdir / "refs" / "heads" / name
    if not branch_path.exists():
        raise Exception(f"Branch {name} does not exist")
    branch_path.unlink()


__all__ = [
    "branch_create",
    "branch_delete",
    "branch_get_active",
    "branch_iter",
    "iter_ref_shas",
    "ref_create",
    "ref_list",
    "ref_resolve",
]
