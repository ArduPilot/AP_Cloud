"""S3-compatible storage (AWS S3, GCS via S3 interop, Garage, SeaweedFS)."""
from __future__ import annotations

import contextlib
import tempfile
from pathlib import Path
from typing import Iterator

from app.config import Settings
from app.storage.base import Storage


class S3Storage(Storage):
    def __init__(self, settings: Settings, client=None):
        import boto3
        from botocore.config import Config

        self.bucket = settings.s3_bucket
        self.prefix = settings.s3_prefix.strip("/")
        self.tmp = settings.data_dir / ".tmp"
        self.tmp.mkdir(parents=True, exist_ok=True)
        self.client = client or boto3.client(
            "s3",
            endpoint_url=settings.s3_endpoint or None,
            aws_access_key_id=settings.s3_access_key or None,
            aws_secret_access_key=settings.s3_secret_key or None,
            region_name=settings.s3_region,
            config=Config(signature_version="s3v4", s3={"addressing_style": "path"}),
        )

    def _k(self, key: str) -> str:
        return f"{self.prefix}/{key}" if self.prefix else key

    def put_path(self, key: str, src: Path, *, move: bool = True) -> None:
        self.client.upload_file(str(src), self.bucket, self._k(key))
        if move:
            Path(src).unlink(missing_ok=True)

    def delete(self, key: str) -> None:
        self.client.delete_object(Bucket=self.bucket, Key=self._k(key))

    def exists(self, key: str) -> bool:
        try:
            self.client.head_object(Bucket=self.bucket, Key=self._k(key))
            return True
        except Exception:
            return False

    def size(self, key: str) -> int:
        return self.client.head_object(Bucket=self.bucket, Key=self._k(key))["ContentLength"]

    @contextlib.contextmanager
    def local_copy(self, key: str) -> Iterator[Path]:
        with tempfile.TemporaryDirectory(dir=self.tmp) as d:
            p = Path(d) / "object"
            self.client.download_file(self.bucket, self._k(key), str(p))
            yield p

    def presigned_url(self, key, *, expires, filename, content_type, inline):
        from urllib.parse import quote

        disp = ("inline" if inline else "attachment") + f"; filename*=UTF-8''{quote(filename)}"
        return self.client.generate_presigned_url(
            "get_object",
            Params={"Bucket": self.bucket, "Key": self._k(key), "ResponseContentDisposition": disp,
                    "ResponseContentType": content_type},
            ExpiresIn=expires,
        )
