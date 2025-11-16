from __future__ import annotations

"""存放仓库层逻辑：负责定位、创建 Git 仓库等功能。"""

from pathlib import Path
import typing as t

import tomli_w
import tomllib


class GitRepository:
    """Git 仓库的高层封装，统一访问工作区、Git 目录及配置文件。"""

    def __init__(self, path: Path, *, force: bool = False) -> None:
        """初始化 Git 仓库对象。"""
        self.worktree = path.resolve()
        default_gitdir = self.worktree / ".git"

        # 如果强制初始化，则不检查目录合法性。
        if force:
            self.gitdir = default_gitdir
        elif default_gitdir.is_dir():
            self.gitdir = default_gitdir
        else:
            raise Exception(f"Not a git repository {path}")

        self.conf: dict[str, t.Any] | None = None

        config_file = self.gitdir / "config.toml"

        if config_file.is_file():
            with open(config_file, "rb") as fh:
                # WyagX 使用 toml 取代 INI，这里直接解析为 dict
                self.conf = tomllib.load(fh)
        elif not force:
            raise Exception("Configuration file missing")

        if not force and self.conf is not None:
            try:
                version = self.conf["core"]["repositoryformatversion"]
            except KeyError as exc:  # pragma: no cover - defensive
                raise Exception("Configuration file missing required fields") from exc
            if version != 0:
                raise Exception(f"Unsupported repositoryformatversion {version}")

    @staticmethod
    def repo_create(path: Path) -> None:
        """在指定路径创建新的仓库目录结构，并写入默认配置。"""
        repo = GitRepository(path, force=True)

        if repo.worktree.exists():
            if not repo.worktree.is_dir():
                raise Exception(f"{path} is not a directory")
        else:
            repo.worktree.mkdir(parents=True)

        if repo.gitdir.exists():
            raise Exception(f"Git repository already exists at {repo.gitdir}")

        for subdir in ("branches", "objects", "refs/tags", "refs/heads"):
            (repo.gitdir / subdir).mkdir(parents=True, exist_ok=True)

        (repo.gitdir / "description").write_text(
            "Unnamed repository; edit this file to name the repository",
            encoding="utf-8",
        )

        (repo.gitdir / "HEAD").write_text(
            "ref: refs/heads/master\n",
            encoding="utf-8",
        )

        config_path = repo.gitdir / "config.toml"
        config = GitRepository.repo_default_config()
        with open(config_path, "wb") as fh:
            # tomli_w dump 会自动写成标准 TOML，方便后续解析
            tomli_w.dump(config, fh)

    @staticmethod
    def repo_default_config() -> dict[str, t.Any]:
        """返回初始化仓库时写入的默认配置。"""
        return {
            "core": {
                "repositoryformatversion": 0,
                "filemode": True,
                "bare": False,
                "logallrefupdates": True,
            }
        }


    @staticmethod
    def repo_find(path: Path | None = None, *, required: bool = True) -> "GitRepository":
        """沿父目录向上查找仓库根目录；若 required 为真，找不到则抛错。"""
        if path is None:
            path = Path(".")

        path = path.resolve()

        if (path / ".git").is_dir():
            return GitRepository(path)

        if path.parent == path:
            if required:
                raise Exception("No git repository found")
            return None

        return GitRepository.repo_find(path.parent, required=required)


__all__ = ["GitRepository"]
