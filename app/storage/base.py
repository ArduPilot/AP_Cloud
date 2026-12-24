from __future__ import annotations

import abc
import contextlib
import uuid
from pathlib import Path
from typing import Iterator


def new_storage_key() -> str:
    u = uuid.uuid4().hex
    return f"{u[:2]}/{u}"


class Storage(abc.ABC):
    """Object storage addressed by opaque keys. Logical paths live in the DB only."""

    @abc.abstractmethod
    def put_path(self, key: str, src: Path, *, move: bool = True) -> None: ...

    @abc.abstractmethod
    def delete(self, key: str) -> None: ...

    @abc.abstractmethod
    def exists(self, key: str) -> bool: ...

    @abc.abstractmethod
    def size(self, key: str) -> int: ...

    @abc.abstractmethod
    @contextlib.contextmanager
    def local_copy(self, key: str) -> Iterator[Path]:
        """Yield a readable local path (the object itself for local storage)."""

    def local_path(self, key: str) -> Path | None:
        return None

    def presigned_url(self, key: str, *, expires: int, filename: str, content_type: str,
                      inline: bool) -> str | None:
        return None
