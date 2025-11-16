from __future__ import annotations

from datetime import datetime
from pathlib import Path
import difflib
import typing as t

import typer

from .core import app, require_repo, _commit_file_lines

from ..commit import commit_create, tree_from_index
from ..config import gitconfig_for_repo, gitconfig_user_get
from ..diffutil import commit_map, tree_snapshot
from ..ai import openai_generate
from ..index import GitIndex
from ..objects import GitObject
from ..refs import branch_get_active, ref_resolve


@app.command(help="Record changes to the repository")
def commit(
    message: str | None = typer.Option(
        None,
        "-m",
        "--message",
        help="The commit message",
    ),
    ai: bool = typer.Option(
        False,
        "--ai",
        help="使用 AI 根据暂存区的差异生成提交信息",
    ),
    author_name: str | None = typer.Option(
        None,
        "--author-name",
        help="Override author name for this commit",
    ),
    author_email: str | None = typer.Option(
        None,
        "--author-email",
        help="Override author email for this commit",
    ),
) -> None:
    repo = require_repo()
    index = GitIndex.read(repo)
    config = gitconfig_for_repo(repo)

    tree_sha = tree_from_index(repo, index)
    parent_sha = ref_resolve(repo, "HEAD")

    if ai:
        staged_snapshot = tree_snapshot(repo, {entry.name: entry.sha for entry in index.entries})
        parent_snapshot: dict[str, bytes] = {}
        if parent_sha:
            parent_snapshot = tree_snapshot(repo, commit_map(repo, parent_sha))

        left_paths = set(parent_snapshot.keys())
        right_paths = set(staged_snapshot.keys())
        added = sorted(right_paths - left_paths)
        removed = sorted(left_paths - right_paths)
        common = sorted(left_paths & right_paths)

        diff_chunks: list[str] = []

        def staged_diff(path: str, left: bytes | None, right: bytes | None) -> None:
            left_text = (left or b"").decode("utf-8", errors="replace").splitlines()
            right_text = (right or b"").decode("utf-8", errors="replace").splitlines()
            diff_chunks.extend(
                difflib.unified_diff(
                    left_text,
                    right_text,
                    fromfile=f"a/{path}",
                    tofile=f"b/{path}",
                    lineterm="",
                )
            )

        for path in added:
            staged_diff(path, None, staged_snapshot[path])
        for path in removed:
            staged_diff(path, parent_snapshot[path], None)
        for path in common:
            left = parent_snapshot[path]
            right = staged_snapshot[path]
            if left != right:
                staged_diff(path, left, right)

        diff_text = "\n".join(diff_chunks).strip()
        if not diff_text:
            raise Exception("AI 未检测到任何暂存区改动，无法生成提交说明")

        prompt = "请为以下 Git diff 生成一句话的中文提交说明，突出主要改动：\n\n" + diff_text
        generated = openai_generate(repo, prompt)
        if not generated:
            raise Exception("AI 未生成有效提交信息")
        message = generated
    elif not message:
        raise typer.BadParameter("Missing commit message; 指定 -m/--message 或使用 --ai")

    if author_name and author_email:
        author = (author_name, author_email)
    else:
        author = gitconfig_user_get(config)

    commit_sha = commit_create(
        repo,
        tree_sha,
        parent_sha,
        author,
        datetime.now(),
        message,
    )

    active_branch = branch_get_active(repo)
    if active_branch:
        ref_path = repo.gitdir / "refs" / "heads" / active_branch
    else:
        ref_path = repo.gitdir / "HEAD"
    ref_path.parent.mkdir(parents=True, exist_ok=True)
    # 游离 HEAD 时直接写入 `.git/HEAD`
    ref_path.write_text(f"{commit_sha}\n", encoding="utf-8")
    typer.echo(commit_sha)
