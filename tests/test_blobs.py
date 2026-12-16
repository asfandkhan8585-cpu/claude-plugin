"""Real presigned PUT against S3-compatible storage. Set DOCLITE_TEST_S3=http://localhost:59000 (MinIO, minioadmin/minioadmin)."""
import os

import boto3
import httpx
import pytest

from doclite.blobs import S3Blobs

pytestmark = pytest.mark.skipif(not os.environ.get("DOCLITE_TEST_S3"), reason="no S3 endpoint")


def test_presigned_put_is_size_bound_and_write_once(monkeypatch):
    ep = os.environ["DOCLITE_TEST_S3"]
    monkeypatch.setenv("AWS_ACCESS_KEY_ID", "minioadmin")
    monkeypatch.setenv("AWS_SECRET_ACCESS_KEY", "minioadmin")
    b = S3Blobs("doclite-test", "us-east-1", ep, path_style=True)
    try:
        b.s3.create_bucket(Bucket="doclite-test")
    except b.s3.exceptions.BucketAlreadyOwnedByYou:
        pass
    data = b"%PDF-1.7 " + b"x" * 500
    url, headers = b.presign_put("staging/t1", len(data), "application/pdf", 1500)
    assert "content-length" in url.lower().split("x-amz-signedheaders=")[1].split("&")[0].replace("%3b", ";").lower()
    assert httpx.put(url, content=data + b"1", headers=headers).status_code >= 400  # wrong size
    assert httpx.put(url, content=data, headers=headers).status_code == 200
    assert httpx.put(url, content=data, headers=headers).status_code >= 400  # write-once
    assert b._size("staging/t1") == len(data)
    b._copy("staging/t1", "files/t1")
    assert b._size("files/t1") == len(data)
    b._delete("staging/t1")
    assert b._size("staging/t1") is None
