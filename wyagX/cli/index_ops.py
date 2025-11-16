from __future__ import annotations

from pathlib import Path
import typing as t

import typer

from .core import app, require_repo

from ..index import GitIndex
from ..objects import GitObject, GitTag, GitTree
from ..refs import ref_list
from ..status import summarize_branch, summarize_head_index, summarize_index_worktree
from ..worktree import add_paths, remove_paths


@app.command(help="Show the working tree status")
def status() -> None:
    repo = require_repo()
    index = GitIndex.read(repo)

    typer.echo(summarize_branch(repo))
    typer.echo("Changes to be committed:")
    staged = summarize_head_index(repo, index)
    if staged:
        for line in staged:
            typer.echo(line)
    else:
        typer.echo("  (nothing to commit)")

    typer.echo("")

    changes, untracked = summarize_index_worktree(repo, index)
    typer.echo("Changes not staged for commit:")
    if changes:
        for line in changes:
            typer.echo(line)
    else:
        typer.echo("  (no changes)")

    if untracked:
        typer.echo("")
        typer.echo("Untracked files:")
        for path in untracked:
            # 保持 Git status 的缩进格式
            typer.echo(f"  {path.as_posix()}")


@app.command(help="Remove files from the working tree and from the index")
def rm(
    paths: list[Path] = typer.Argument(..., help="Paths to remove"),
    cached: bool = typer.Option(
        False,
        "--cached",
        help="Only remove paths from the index, keep working tree files",
    ),
) -> None:
    repo = require_repo()
    remove_paths(repo, paths, delete=not cached)


@app.command(help="Add file contents to the index")
def add(
    paths: list[Path] = typer.Argument(..., help="Paths to add"),
) -> None:
    repo = require_repo()

    files_to_add: list[Path] = []
    for path in paths:
        if path.is_dir():
            files_to_add.extend(path.rglob("*"))
        else:
            files_to_add.append(path)

    files_to_add = [file for file in files_to_add if file.is_file() and ".git" not in file.parts]
    # 递归目录时会包含 .git，自行过滤掉
    add_paths(repo, files_to_add)


@app.command(help="Display tree objects")
def ls_tree(
    tree: str = typer.Argument(
        ...,
        help="The tree object to display",
    ),
    recursive: bool = typer.Option(
        False,
        "-r",
        "--recursive",
        help="Recursively display subtrees",
    ),
) -> None:
    repo = require_repo()
    _ls_tree(repo, tree, recursive)


def _ls_tree(repo: GitRepository, ref: str, recursive: bool, prefix: str = "") -> None:
    sha = GitObject.object_find(repo, ref, fmt=b"tree", follow=True)
    tree = GitObject.object_read(repo, sha)
    if tree is None:
        raise Exception(f"Tree {ref} missing")

    for item in tree.items:
        mode = item.mode.decode("ascii")
        if mode.startswith("04"):
            obj_type = "tree"
        elif mode.startswith("10") or mode.startswith("12"):
            obj_type = "blob"
        elif mode.startswith("16"):
            obj_type = "commit"
        else:
            raise Exception(f"Unknown object mode {mode}")

        path = f"{prefix}{item.path}"
        typer.echo(f"{mode} {obj_type} {item.sha} {path}")
        if recursive and obj_type == "tree":
            # DFS 输出子树，前缀携带父目录
            _ls_tree(repo, item.sha, True, prefix=f"{path}/")


@app.command("show-ref", help="List references")
def show_refs() -> None:
    repo = require_repo()
    refs = ref_list(repo)
    for line in _iter_refs(refs, prefix="refs"):
        typer.echo(line)


def _iter_refs(refs: dict[str, t.Any], prefix: str = "") -> t.Iterator[str]:
    for name, value in sorted(refs.items()):
        full_name = f"{prefix}/{name}" if prefix else name
        if isinstance(value, dict):
            yield from _iter_refs(value, prefix=full_name)
        else:
            # 叶子节点输出 "<sha> refs/heads/main" 风格
            yield f"{value} {full_name}"


@app.command(help="List and create tags")
def tag(
    create_tag_object: bool = typer.Option(
        False,
        "-a",
        "--add",
        help="Whether to add a new tag object",
    ),
    name: str | None = typer.Argument(
        None,
        help="The name of the tag",
    ),
    object_: str = typer.Argument(
        "HEAD",
        help="The object the tag points to",
    ),
) -> None:
    repo = require_repo()

    if name:
        GitTag.tag_create(repo, name, object_, create_tag_object=create_tag_object)
    else:
        refs = ref_list(repo)
        tags = refs.get("tags", {})
        for tag_name in sorted(tags):
            # 默认为只读模式，列出所有 tag 名
            typer.echo(tag_name)
