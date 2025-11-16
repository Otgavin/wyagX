from __future__ import annotations

from pathlib import Path
import sys
import typing as t

import typer

from .core import app, require_repo, _commit_file_lines, _commit_parents

from ..diffutil import blob_data, commit_entries, commit_map, tree_snapshot
from ..index import GitIndex, GitIndexEntry
from ..objects import GitCommit, GitObject, GitTreeLeaf
from ..repository import GitRepository


@app.command(help="Initialize a new git repository")
def init(
    directory: Path = typer.Argument(
        Path("."),
        help="Where to create the repository",
    ),
) -> None:
    GitRepository.repo_create(directory)
    repo = GitRepository(directory)
    typer.echo(f"Initialized empty Git repository in {repo.gitdir.resolve()}")


@app.command(help="Provide content of repository objects")
def cat_file(
    type_: t.Literal["blob", "tree", "commit", "tag"] = typer.Option(
        "blob",
        "-t",
        "--type",
        metavar="type",
        show_default=True,
        help="Specify the type of the object",
    ),
    object_id: str = typer.Argument(
        ...,
        metavar="object",
        help="The SHA-1 hash of the object to display",
    ),
) -> None:
    repo = require_repo()
    sha = GitObject.object_find(repo, object_id, fmt=type_.encode("ascii"), follow=True)
    obj = GitObject.object_read(repo, sha)
    if obj is None:
        typer.echo(f"Object {object_id} not found", err=True)
        raise typer.Exit(1)
    # Typer 默认写文本；这里直接写入 stdout buffer 避免编码问题
    sys.stdout.buffer.write(obj.serialize(repo))


@app.command(help="Compute the object ID and optionally create a blob from a file")
def hash_object(
    type_: t.Literal["blob", "tree", "commit", "tag"] = typer.Option(
        "blob",
        "-t",
        "--type",
        metavar="type",
        show_default=True,
        help="Specify the type of the object",
    ),
    write: bool = typer.Option(
        False,
        "-w",
        "--write",
        help="Write the object to the object database",
    ),
    path: Path = typer.Argument(
        ...,
        metavar="file",
        help="Read object data from <file>",
    ),
) -> None:
    repo = require_repo() if write else None
    with open(path, "rb") as fh:
        sha = GitObject.object_hash(fh, type_.encode("ascii"), repo)
    typer.echo(sha)


@app.command(help="Restore paths from a commit or the index")
def restore(
    paths: list[Path] = typer.Argument(..., help="Paths to restore"),
    source: str = typer.Option("HEAD", "--source", help="Commit-ish or INDEX"),
    staged: bool = typer.Option(
        False,
        "--staged",
        help="Restore to the index instead of the working tree",
    ),
) -> None:
    repo = require_repo()
    requested = [p.as_posix() for p in paths]
    source_upper = source.upper()

    if source_upper == "INDEX":
        index = GitIndex.read(repo)
        entry_map = {entry.name: entry for entry in index.entries}
        snapshot_bytes = {
            name: blob_data(repo, entry.sha)
            for name, entry in entry_map.items()
        }
        leaf_map: dict[str, t.Any] = entry_map
    else:
        leaf_map = commit_entries(repo, source)
        sha_map = commit_map(repo, source)
        snapshot_bytes = tree_snapshot(repo, sha_map)

    if staged:
        index = GitIndex.read(repo)
        new_entries = [entry for entry in index.entries if entry.name not in requested]

        for name in requested:
            data = snapshot_bytes.get(name)
            leaf = leaf_map.get(name)
            if data is None or leaf is None:
                typer.echo(f"warning: {name} not found in {source}")
                continue

            if source_upper == "INDEX" and isinstance(leaf, GitIndexEntry):
                # 直接复用索引记录，避免重新计算 metadata
                new_entries.append(leaf)
                typer.echo(f"restored {name} to index")
                continue

            if not isinstance(leaf, GitTreeLeaf):
                typer.echo(f"warning: {name} missing tree metadata")
                continue

            mode_type = int(leaf.mode[:2], 8)
            mode_perms = int(leaf.mode[2:], 8)
            entry = GitIndexEntry(
                ctime=(0, 0),
                mtime=(0, 0),
                dev=0,
                ino=0,
                mode_type=mode_type,
                mode_perms=mode_perms,
                uid=0,
                gid=0,
                fsize=len(data),
                sha=leaf.sha,
                flag_assume_valid=False,
                flag_stage=0,
                name=name,
            )
            new_entries.append(entry)
            typer.echo(f"restored {name} to index")

        new_entries.sort(key=lambda entry: entry.name)
        GitIndex(version=index.version, entries=new_entries).write(repo)
        return

    for name, path in zip(requested, paths):
        data = snapshot_bytes.get(name)
        if data is None:
            typer.echo(f"warning: {name} not found in {source}")
            continue
        dest = repo.worktree / path
        dest.parent.mkdir(parents=True, exist_ok=True)
        dest.write_bytes(data)
        typer.echo(f"restored {name}")


@app.command(help="Show who last modified each line of a file")
def blame(
    path: Path = typer.Argument(..., help="Path to file"),
    source: str = typer.Option("HEAD", "--source", help="Commit to inspect"),
) -> None:
    repo = require_repo()
    commit_sha = GitObject.object_find(repo, source, fmt=b"commit", follow=True)
    final_lines = _commit_file_lines(repo, commit_sha, path)
    if final_lines is None:
        raise Exception(f"File {path} not found in {source}")

    labels = [commit_sha] * len(final_lines)
    current_sha = commit_sha
    visited: set[str] = set()

    while True:
        parents = _commit_parents(repo, current_sha)
        if not parents:
            break
        parent_sha = parents[0]
        if parent_sha in visited:
            break
        visited.add(parent_sha)

        parent_lines = _commit_file_lines(repo, parent_sha, path)
        if parent_lines is None:
            current_sha = parent_sha
            continue

        matcher = difflib.SequenceMatcher(None, parent_lines, final_lines)
        for tag, i1, i2, j1, j2 in matcher.get_opcodes():
            if tag == "equal":
                for idx in range(j1, j2):
                    if labels[idx] == current_sha:
                        # 将未被更改的行归功于更早的父提交
                        labels[idx] = parent_sha
        current_sha = parent_sha

    cache: dict[str, GitObject] = {}
    for lineno, (sha, text) in enumerate(zip(labels, final_lines), start=1):
        if sha not in cache:
            cache[sha] = GitObject.object_read(repo, sha)
        commit = cache[sha]
        author = "unknown"
        if isinstance(commit, GitCommit):
            author_field = commit.kvlm.get(b"author")
            if isinstance(author_field, bytes):
                author = author_field.decode("utf-8", errors="replace")
        typer.echo(f"{lineno:>4} {sha[:7]} {author} | {text}")
