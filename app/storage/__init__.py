from __future__ import annotations

from app.config import Settings
from app.storage.base import Storage


def get_storage(settings: Settings) -> Storage:
    if settings.storage_backend == "s3":
        from app.storage.s3 import S3Storage

        return S3Storage(settings)
    from app.storage.local import LocalStorage

    return LocalStorage(settings.objects_dir)


__all__ = ["Storage", "get_storage"]
