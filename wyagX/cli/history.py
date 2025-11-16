from __future__ import annotations

import difflib

import typer

from .core import (
    app,
    require_repo,
    _collect_topo,
    _collect_branch_labels,
    _resolve_roots,
    _commit_parents,
)

from ..diffutil import commit_map, tree_snapshot, working_tree_snapshot
from ..ai import openai_generate
from ..objects import GitObject


@app.command(help="Display history of a given commit")
def log(
    commit: str = typer.Argument(
        "HEAD",
        metavar="commit",
        help="The commit to start from",
    ),
    all_refs: bool = typer.Option(
        False,
        "--all",
        help="Traverse commits reachable from all references",
    ),
) -> None:
    repo = require_repo()
    roots = _resolve_roots(repo, commit, all_refs)
    order = _collect_topo(repo, roots)
    if not order:
        raise Exception("No commits found")

    from .core import _format_message  # local import to avoid cycle

    branch_labels = _collect_branch_labels(repo)
    # 输出 Graphviz dot，方便用户用 dot/xdot 渲染可视化历史
    typer.echo("digraph log {")
    typer.echo("  node [shape=rect];")
    for sha in order:
        commit_obj = GitObject.object_read(repo, sha)
        if commit_obj is None:
            continue
        label = _format_message(commit_obj).replace("\\", "\\\\").replace('"', '\\"')
        extra = branch_labels.get(sha)
        if extra:
            label = f"{label} [ {', '.join(extra)} ]"
        typer.echo(f"  c_{sha[:7]} [label=\"{sha[:7]}: {label}\"]")
        for parent in _commit_parents(repo, sha):
            typer.echo(f"  c_{sha[:7]} -> c_{parent[:7]};")
    typer.echo("}")


@app.command(help="Show changes between commits or the working tree")
def diff(
    rev1: str | None = typer.Argument(
        None,
        metavar="rev1",
        help="Left side commit (defaults to HEAD when comparing with working tree)",
    ),
    rev2: str | None = typer.Argument(
        None,
        metavar="rev2",
        help="Right side commit (defaults to working tree)",
    ),
    summary: bool = typer.Option(
        False,
        "--summary",
        help="使用 AI 总结差异",
    ),
) -> None:
    repo = require_repo()

    def snapshot_commit(rev: str) -> tuple[dict[str, str], dict[str, bytes]]:
        mapping = commit_map(repo, rev)
        return mapping, tree_snapshot(repo, mapping)

    if rev1 is None and rev2 is None:
        left_map, left_data = snapshot_commit("HEAD")
        right_data = working_tree_snapshot(repo)
    elif rev2 is None:
        left_map, left_data = snapshot_commit(rev1)
        right_data = working_tree_snapshot(repo)
    else:
        left_map, left_data = snapshot_commit(rev1)
        _, right_data = snapshot_commit(rev2)

    left_paths = set(left_data.keys())
    right_paths = set(right_data.keys())

    added = sorted(right_paths - left_paths)
    removed = sorted(left_paths - right_paths)
    common = sorted(left_paths & right_paths)
    diff_chunks: list[str] = []

    def emit_diff(path: str, left: bytes | None, right: bytes | None) -> None:
        left_text = (left or b"").decode("utf-8", errors="replace").splitlines()
        right_text = (right or b"").decode("utf-8", errors="replace").splitlines()
        snippet = list(
            difflib.unified_diff(
                left_text,
                right_text,
                fromfile=f"a/{path}",
                tofile=f"b/{path}",
                lineterm="",
            )
        )
        diff_chunks.extend(snippet)
        for line in snippet:
            typer.echo(line)

    for path in added:
        emit_diff(path, None, right_data[path])

    for path in removed:
        emit_diff(path, left_data[path], None)

    for path in common:
        left_bytes = left_data[path]
        right_bytes = right_data[path]
        if left_bytes == right_bytes:
            continue
        emit_diff(path, left_bytes, right_bytes)

    if summary:
        diff_text = "\n".join(diff_chunks).strip()
        if not diff_text:
            typer.echo("无改动可总结")
            return
        # 让 AI 对统一 diff 文本做一次压缩描述
        content = openai_generate(repo, f"请总结以下 diff 的主要更改，用中文简短说明：\n\n{diff_text}")
        typer.echo("\nAI Summary:")
        typer.echo(content)
