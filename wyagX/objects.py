from __future__ import annotations

"""对象层：封装 Git 的 blob/tree/commit/tag 读写、解析逻辑。"""

from dataclasses import dataclass
from pathlib import Path
import hashlib
import re
import typing as t
import zlib

from abc import ABC, abstractmethod

from .repository import GitRepository


class GitObject(ABC):
    """Git 对象的抽象基类，统一提供序列化、反序列化与查找功能。

    通过该类我们可以在不区分具体对象类型的情况下完成持久化读写，
    新的对象类型只需覆写序列化相关方法即可融入整体流程。
    """

    fmt: bytes

    def __init__(self, data: bytes | None = None) -> None:
        if data is not None:
            self.deserialize(data)
        else:
            self.init()

    @abstractmethod
    def serialize(self, repo: GitRepository | None = None) -> bytes:
        """Serialize the object into the format stored in ``.git/objects``."""

    @abstractmethod
    def deserialize(self, data: bytes) -> None:
        """Populate object fields from serialized ``data``."""

    def init(self) -> None:
        """Populate default values. Subclasses override when needed."""

    @staticmethod
    def object_read(repo: GitRepository, sha: str) -> "GitObject | None":
        """根据 SHA 从对象库读取、解压并实例化具体 Git 对象。"""
        path = repo.gitdir / "objects" / sha[0:2] / sha[2:]
        if not path.is_file():
            return None

        with open(path, "rb") as fh:
            # Git 对象是 zlib 压缩的 header+body，这里一次性读出
            raw = zlib.decompress(fh.read())

        type_end = raw.find(b" ")
        fmt = raw[:type_end]

        size_end = raw.find(b"\x00", type_end)
        size = int(raw[type_end + 1 : size_end].decode("ascii"))
        if size != len(raw) - size_end - 1:
            raise Exception(f"Malformed object {sha}: bad length")

        body = raw[size_end + 1 :]

        cls: type[GitObject]
        if fmt == b"commit":
            cls = GitCommit
        elif fmt == b"tree":
            cls = GitTree
        elif fmt == b"blob":
            cls = GitBlob
        elif fmt == b"tag":
            cls = GitTag
        else:  # pragma: no cover - defensive guard
            raise Exception(f"Unknown type {fmt.decode('ascii')}")

        return cls(body)

    @staticmethod
    def object_write(obj: "GitObject", repo: GitRepository | None = None) -> str:
        """序列化对象并写入对象库；若 repo 为 None 则仅计算哈希。"""
        data = obj.serialize(repo)
        payload = obj.fmt + b" " + str(len(data)).encode("ascii") + b"\x00" + data
        sha = hashlib.sha1(payload).hexdigest()

        if repo is not None:
            path = repo.gitdir / "objects" / sha[0:2] / sha[2:]
            path.parent.mkdir(parents=True, exist_ok=True)
            if not path.exists():
                # 仅在磁盘不存在时写入，避免破坏已有对象
                with open(path, "wb") as fh:
                    fh.write(zlib.compress(payload))

        return sha

    @staticmethod
    def object_hash(
        fh, fmt: bytes, repo: GitRepository | None = None
    ) -> str:  # pragma: no cover - thin wrapper
        """读取文件句柄中的数据，根据指定类型计算对象哈希。"""
        data = fh.read()

        obj: GitObject
        if fmt == b"commit":
            obj = GitCommit(data)
        elif fmt == b"tree":
            obj = GitTree(data)
        elif fmt == b"blob":
            obj = GitBlob(data)
        elif fmt == b"tag":
            obj = GitTag(data)
        else:
            raise Exception(f"Unknown type {fmt.decode('ascii')}")

        return GitObject.object_write(obj, repo)

    @staticmethod
    def object_find(
        repo: GitRepository,
        name: str,
        *,
        fmt: bytes | None = None,
        follow: bool = False,
    ) -> str:
        """解析人类友好的引用名称，必要时校验目标对象类型。"""
        candidates = GitObject.object_resolve(repo, name)
        if not candidates:
            raise Exception(f"Unknown object {name}")
        if len(candidates) > 1:
            raise Exception(f"Ambiguous object {name}")

        sha = candidates[0]
        if fmt is None:
            return sha

        while True:
            obj = GitObject.object_read(repo, sha)
            if obj is None:
                raise Exception(f"Object {sha} missing from disk")
            if obj.fmt == fmt:
                return sha
            if not follow:
                raise Exception(f"Object {name} is not a {fmt.decode('ascii')}")
            if obj.fmt == b"tag":
                # tag 指向其他对象，若允许 follow 则继续沿着 object 字段解析
                sha = obj.kvlm[b"object"].decode("ascii")
                continue
            if obj.fmt == b"commit" and fmt == b"tree":
                # Git CLI 中允许 git cat-file -p <commit>^{tree}
                return obj.kvlm[b"tree"].decode("ascii")
            raise Exception(f"Unable to resolve {name} as {fmt.decode('ascii')}")

    @staticmethod
    def object_resolve(repo: GitRepository, name: str) -> list[str]:
        """返回与给定前缀或引用名称匹配的所有 SHA 候选。"""
        if not name.strip():
            return []

        from .refs import ref_resolve

        if name == "HEAD":
            head = ref_resolve(repo, "HEAD")
            return [head] if head else []

        # 处理类似 "name~n" 的语法
        if "~" in name:
            base, _, count_str = name.partition("~")
            try:
                count = int(count_str or "1")
            except ValueError:
                count = None
            if count is not None:
                base_refs = GitObject.object_resolve(repo, base or "HEAD")
                resolved: list[str] = []
                for ref in base_refs:
                    current = ref
                    ok = True
                    for _ in range(count):
                        commit = GitObject.object_read(repo, current)
                        if commit is None or getattr(commit, "fmt", b"") != b"commit":
                            ok = False
                            break
                        parents = commit.kvlm.get(b"parent")
                        if not parents:
                            ok = False
                            break
                        if isinstance(parents, list):
                            current = parents[0].decode("ascii")
                        else:
                            current = parents.decode("ascii")
                    if ok:
                        resolved.append(current)
                if resolved:
                    return resolved

        direct_refs = [
            f"refs/heads/{name}",
            f"refs/tags/{name}",
            f"refs/remotes/{name}",
            name,
        ]

        candidates: list[str] = []
        for ref in direct_refs:
            resolved = ref_resolve(repo, ref)
            if resolved:
                candidates.append(resolved)

        regex = re.compile(r"^[0-9A-Fa-f]{4,40}$")

        if regex.match(name):
            name = name.lower()
            prefix = name[:2]
            suffix = name[2:]
            folder = repo.gitdir / "objects" / prefix
            if folder.is_dir():
                for path in folder.iterdir():
                    if path.name.startswith(suffix):
                        # 允许用户输入对象前缀，逐个补全所有匹配项
                        candidates.append(prefix + path.name)

            for ref_prefix in ("refs/tags/", "refs/heads/", "refs/remotes/"):
                resolved = ref_resolve(repo, ref_prefix + name)
                if resolved:
                    candidates.append(resolved)

        return candidates


class GitBlob(GitObject):
    fmt = b"blob"

    def init(self) -> None:
        self.blobdata = b""

    def serialize(self, repo: GitRepository | None = None) -> bytes:
        return self.blobdata

    def deserialize(self, data: bytes) -> None:
        self.blobdata = data


class GitCommit(GitObject):
    fmt = b"commit"

    def init(self) -> None:
        self.kvlm: dict[bytes | None, t.Any] = {}

    def serialize(self, repo: GitRepository | None = None) -> bytes:
        return GitCommit.kvlm_serialize(self.kvlm)

    def deserialize(self, data: bytes) -> None:
        self.kvlm = GitCommit.kvlm_parse(data)

    @staticmethod
    def kvlm_parse(
        raw: bytes,
        start: int = 0,
        dct: dict[bytes | None, t.Any] | None = None,
    ) -> dict[bytes | None, t.Any]:
        """解析 KVLM 结构（键值-换行-消息）并返回字典。"""
        if dct is None:
            dct = {}

        spc = raw.find(b" ", start)
        nl = raw.find(b"\n", start)

        # 结束条件：没有更多键值对，只有消息体剩余。这里使用 None 作为键存储消息体。
        if spc < 0 or nl < spc:
            assert nl == start
            dct[None] = raw[start + 1 :]
            return dct

        key = raw[start:spc]
        end = start # 使用 start 和 end 变量来追踪值的开始和结束位置
        # Commit 结构的值如果跨行，要求下一行开头为空格。这里处理这种情况。
        while True:
            end = raw.find(b"\n", end + 1)
            if end == -1 or raw[end + 1] != ord(" "):
                break

        # 将多行值的换行符后面的空格去掉
        value = raw[spc + 1 : end].replace(b"\n ", b"\n")

        if key in dct:
            current = dct[key]
            if isinstance(current, list):
                current.append(value)
            else:
                dct[key] = [current, value]
        else:
            dct[key] = value

        # 递归解析下一个键值对
        return GitCommit.kvlm_parse(raw, end + 1, dct)

    @staticmethod
    def kvlm_serialize(kvlm: dict[bytes | None, t.Any]) -> bytes:
        """将 KVLM 字典重新编码为标准 commit 文本格式。"""
        result = b""
        for key, value in kvlm.items():
            if key is None:
                continue
            values = value if isinstance(value, list) else [value]
            for val in values:
                result += key + b" " + val.replace(b"\n", b"\n ") + b"\n"
        result += b"\n"
        if None in kvlm:
            result += kvlm[None]
        return result


@dataclass(order=True)
class GitTreeLeaf:
    mode: bytes
    path: str
    sha: str

    @staticmethod
    def from_raw(raw: bytes, start: int = 0) -> tuple[int, "GitTreeLeaf"]:
        mode_end = raw.find(b" ", start)
        assert mode_end - start in (5, 6)
        mode = raw[start:mode_end]
        if len(mode) == 5:
            mode = b"0" + mode

        path_end = raw.find(b"\x00", mode_end)
        path = raw[mode_end + 1 : path_end].decode("utf-8")

        sha_int = int.from_bytes(raw[path_end + 1 : path_end + 21], "big")
        sha = f"{sha_int:040x}"
        return path_end + 21, GitTreeLeaf(mode=mode, path=path, sha=sha) # 利用 pos 记录下一个位置，方便继续解析


class GitTree(GitObject):
    fmt = b"tree"

    def init(self) -> None:
        self.items: list[GitTreeLeaf] = []

    def serialize(self, repo: GitRepository | None = None) -> bytes:
        return GitTree.tree_serialize(self)

    def deserialize(self, data: bytes) -> None:
        self.items = GitTree.leaves_from_bytes(data)

    @staticmethod
    def leaves_from_bytes(raw: bytes) -> list[GitTreeLeaf]:
        """从原始 tree 数据流中依次解析出目录项。"""
        pos = 0
        leaves: list[GitTreeLeaf] = []
        while pos < len(raw):
            pos, leaf = GitTreeLeaf.from_raw(raw, pos)
            leaves.append(leaf)
        return leaves

    # 由于不同排序的目录项会导致不同的 tree SHA，这里统一使用路径排序
    @staticmethod
    def tree_serialize(tree: "GitTree") -> bytes:
        """将目录项排序后编码为 Git tree 对象的二进制格式。"""
        tree.items.sort(key=GitTree._sort_key)
        result = b""
        for item in tree.items:
            result += item.mode + b" " + item.path.encode("utf-8") + b"\x00"
            result += int(item.sha, 16).to_bytes(20, "big")
        # tree 内容完全由排序结果和 SHA 决定，保证幂等
        return result

    @staticmethod
    def _sort_key(leaf: GitTreeLeaf) -> str:
        return leaf.path + ("/" if leaf.mode.startswith(b"04") else "")


class GitTag(GitObject):
    fmt = b"tag"

    def init(self) -> None:
        self.kvlm: dict[bytes | None, t.Any] = {}

    def serialize(self, repo: GitRepository | None = None) -> bytes:
        return GitCommit.kvlm_serialize(self.kvlm)

    def deserialize(self, data: bytes) -> None:
        self.kvlm = GitCommit.kvlm_parse(data)

@staticmethod
def tag_create(
    repo: GitRepository,
    name: str,
    ref: str,
    *,
    create_tag_object: bool = False,
) -> None:
    from .refs import ref_create
    from .config import gitconfig_for_repo, gitconfig_user_get

    sha = GitObject.object_find(repo, ref)

    if create_tag_object:
        tag = GitTag()
        tag.kvlm[b"object"] = sha.encode()
        tag.kvlm[b"type"] = b"commit"
        tag.kvlm[b"tag"] = name.encode()

        # 从配置解析 tagger，失败时使用回退值
        try:
            cfg = gitconfig_for_repo(repo)
            user = gitconfig_user_get(cfg)
        except Exception:
            user = None

        if user is not None:
            uname, uemail = user
            tagger_str = f"{uname} <{uemail}>"
        else:
            tagger_str = "WyagX User <wyagx@example.com>"
        tag.kvlm[b"tagger"] = tagger_str.encode("utf-8")

        # 简要 tag 信息
        tag.kvlm[None] = b"Tag created by WyagX\n"

        tag_sha = GitObject.object_write(tag, repo)
        ref_create(repo, f"tags/{name}", tag_sha)
    else:
        # 轻量 tag：直接把引用指向目标对象
        ref_create(repo, f"tags/{name}", sha)


__all__ = [
    "GitBlob",
    "GitCommit",
    "GitObject",
    "GitTag",
    "GitTree",
    "GitTreeLeaf",
]
