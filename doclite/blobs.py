"""S3-compatible storage (R2 or S3). Sync boto3 calls run in threads."""
import asyncio
import os

import boto3
from botocore.config import Config
from botocore.exceptions import ClientError


class S3Blobs:
    def __init__(self, bucket: str, region: str = "auto", endpoint_url: str | None = None, path_style: bool = False):
        self.bucket = bucket
        # SigV4 + virtual-host addressing so the signature covers Content-Length (see the files doc); path style only for MinIO in tests
        cfg = Config(signature_version="s3v4", s3={"addressing_style": "path" if path_style else "virtual"})
        self.s3 = boto3.client("s3", region_name=region, endpoint_url=endpoint_url, config=cfg)

    def presign_put(self, key: str, size: int, content_type: str, ttl_s: int) -> tuple[str, dict]:
        """Single-file PUT URL whose signature covers Content-Type, Content-Length and If-None-Match: *."""
        url = self.s3.generate_presigned_url(
            "put_object",
            Params={"Bucket": self.bucket, "Key": key, "ContentType": content_type, "ContentLength": size, "IfNoneMatch": "*"},
            ExpiresIn=ttl_s, HttpMethod="PUT",
        )
        # Claude sets Content-Length itself, so it is not listed
        return url, {"Content-Type": content_type, "If-None-Match": "*"}

    def _size(self, key: str) -> int | None:
        try:
            return self.s3.head_object(Bucket=self.bucket, Key=key)["ContentLength"]
        except ClientError:
            return None

    def _copy(self, src: str, dst: str) -> None:
        self.s3.copy_object(Bucket=self.bucket, Key=dst, CopySource={"Bucket": self.bucket, "Key": src})

    def _download(self, key: str, path: str) -> None:
        self.s3.download_file(self.bucket, key, path)

    def _delete(self, key: str) -> None:
        self.s3.delete_object(Bucket=self.bucket, Key=key)

    async def size(self, key): return await asyncio.to_thread(self._size, key)
    async def copy(self, src, dst): await asyncio.to_thread(self._copy, src, dst)
    async def download(self, key, path): await asyncio.to_thread(self._download, key, path)
    async def delete(self, key): await asyncio.to_thread(self._delete, key)


def blobs_from_env() -> S3Blobs:
    e = os.environ
    return S3Blobs(e["S3_BUCKET"], e.get("S3_REGION", "auto"), e.get("S3_ENDPOINT_URL"))
