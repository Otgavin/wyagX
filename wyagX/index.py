from __future__ import annotations

"""索引文件解析与写入，负责维护 `.git/index` 的二进制结构。"""

from dataclasses import dataclass
from math import ceil
from pathlib import Path
import typing as t

from .repository import GitRepository


@dataclass
class GitIndexEntry:
    """对 index 中单条记录的轻量封装。"""

    ctime: tuple[int, int]
    mtime: tuple[int, int]
    dev: int
    ino: int
    mode_type: int
    mode_perms: int
    uid: int
    gid: int
    fsize: int
    sha: str
    flag_assume_valid: bool
    flag_stage: int
    name: str


class GitIndex:
    def __init__(self, *, version: int = 2, entries: list[GitIndexEntry] | None = None):
        self.version = version
        self.entries: list[GitIndexEntry] = entries or []

    @staticmethod
    def read(repo: GitRepository) -> "GitIndex":
        """读取 `.git/index` 文件并解析为 `GitIndex` 对象。"""
        index_file = repo.gitdir / "index"
        if not index_file.is_file():
            return GitIndex()

        with open(index_file, "rb") as fh:
            raw = fh.read()

        header = raw[0:12]
        signature = header[0:4]
        if signature != b"DIRC":
            raise Exception("Malformed index: bad signature")

        version = int.from_bytes(header[4:8], "big")
        if version != 2:
            raise Exception(f"Unsupported index version {version}")

        count = int.from_bytes(header[8:12], "big")
        entries: list[GitIndexEntry] = []

        content = raw[12:]
        idx = 0

        for _ in range(count):
            ctime_s = int.from_bytes(content[idx : idx + 4], "big")
            ctime_ns = int.from_bytes(content[idx + 4 : idx + 8], "big")
            mtime_s = int.from_bytes(content[idx + 8 : idx + 12], "big")
            mtime_ns = int.from_bytes(content[idx + 12 : idx + 16], "big")
            dev = int.from_bytes(content[idx + 16 : idx + 20], "big")
            ino = int.from_bytes(content[idx + 20 : idx + 24], "big")
            unused = int.from_bytes(content[idx + 24 : idx + 26], "big")
            if unused != 0:
                raise Exception("Malformed index: expected unused bytes to be 0")
            mode = int.from_bytes(content[idx + 26 : idx + 28], "big")
            mode_type = mode >> 12
            if mode_type not in (0b1000, 0b1010, 0b1110):
                raise Exception("Malformed index: invalid mode type")
            mode_perms = mode & 0o777
            uid = int.from_bytes(content[idx + 28 : idx + 32], "big")
            gid = int.from_bytes(content[idx + 32 : idx + 36], "big")
            fsize = int.from_bytes(content[idx + 36 : idx + 40], "big")
            sha = format(int.from_bytes(content[idx + 40 : idx + 60], "big"), "040x")
            flags = int.from_bytes(content[idx + 60 : idx + 62], "big")
            flag_assume_valid = bool(flags & 0b1000000000000000)
            flag_extended = bool(flags & 0b0100000000000000)
            if flag_extended:
                raise Exception("Extended flags are not supported")
            flag_stage = flags & 0b0011000000000000
            name_length = flags & 0b0000111111111111

            idx += 62
            if name_length < 0xFFF:
                name_bytes = content[idx : idx + name_length]
                idx += name_length + 1  # includes trailing null
            else:
                end = content.find(b"\x00", idx + 0xFFF)
                name_bytes = content[idx:end]
                idx = end + 1

            name = name_bytes.decode("utf-8")
            idx = 8 * ceil(idx / 8)

            entries.append(
                GitIndexEntry(
                    ctime=(ctime_s, ctime_ns),
                    mtime=(mtime_s, mtime_ns),
                    dev=dev,
                    ino=ino,
                    mode_type=mode_type,
                    mode_perms=mode_perms,
                    uid=uid,
                    gid=gid,
                    fsize=fsize,
                    sha=sha,
                    flag_assume_valid=flag_assume_valid,
                    flag_stage=flag_stage,
                    name=name,
                )
            )

        return GitIndex(version=version, entries=entries)

    def write(self, repo: GitRepository) -> None:
        """将当前索引条目重新写回 `.git/index` 文件。"""
        path = repo.gitdir / "index"
        with open(path, "wb") as fh:
            fh.write(b"DIRC")
            fh.write(self.version.to_bytes(4, "big"))
            fh.write(len(self.entries).to_bytes(4, "big"))

            idx = 0
            for entry in self.entries:
                # 紧跟 Git 索引格式依次写入 stat/权限信息
                fh.write(entry.ctime[0].to_bytes(4, "big"))
                fh.write(entry.ctime[1].to_bytes(4, "big"))
                fh.write(entry.mtime[0].to_bytes(4, "big"))
                fh.write(entry.mtime[1].to_bytes(4, "big"))
                fh.write(entry.dev.to_bytes(4, "big"))
                fh.write(entry.ino.to_bytes(4, "big"))
                fh.write((0).to_bytes(2, "big"))
                mode = (entry.mode_type << 12) | entry.mode_perms
                fh.write(mode.to_bytes(2, "big"))
                fh.write(entry.uid.to_bytes(4, "big"))
                fh.write(entry.gid.to_bytes(4, "big"))
                fh.write(entry.fsize.to_bytes(4, "big"))
                fh.write(int(entry.sha, 16).to_bytes(20, "big"))

                assume_valid = 0x1 << 15 if entry.flag_assume_valid else 0
                name_bytes = entry.name.encode("utf-8")
                length = min(len(name_bytes), 0xFFF)
                flags = assume_valid | entry.flag_stage | length
                fh.write(flags.to_bytes(2, "big"))

                fh.write(name_bytes)
                fh.write(b"\x00")

                idx += 62 + len(name_bytes) + 1
                if idx % 8:
                    # 索引记录需要按 8 字节对齐，必要时补零
                    padding = 8 - (idx % 8)
                    fh.write(b"\x00" * padding)
                    idx += padding


__all__ = ["GitIndex", "GitIndexEntry"]
