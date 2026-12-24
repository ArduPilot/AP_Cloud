from __future__ import annotations

import contextlib
import os
import shutil
from pathlib import Path
from typing import Iterator

from app.storage.base import Storage


class LocalStorage(Storage):
    def __init__(self, root: Path):
        self.root = Path(root)
        self.root.mkdir(parents=True, exist_ok=True)

    def _p(self, key: str) -> Path:
        p = (self.root / key).resolve()
        if self.root.resolve() not in p.parents:
            raise ValueError("bad storage key")
        return p

    def put_path(self, key: str, src: Path, *, move: bool = True) -> None:
        dst = self._p(key)
        dst.parent.mkdir(parents=True, exist_ok=True)
        if move:
            try:
                os.replace(src, dst)
            except OSError:  # cross-device
                shutil.move(str(src), dst)
        else:
            shutil.copyfile(src, dst)

    def delete(self, key: str) -> None:
        self._p(key).unlink(missing_ok=True)

    def exists(self, key: str) -> bool:
        return self._p(key).exists()

    def size(self, key: str) -> int:
        return self._p(key).stat().st_size

    @contextlib.contextmanager
    def local_copy(self, key: str) -> Iterator[Path]:
        yield self._p(key)

    def local_path(self, key: str) -> Path | None:
        return self._p(key)
