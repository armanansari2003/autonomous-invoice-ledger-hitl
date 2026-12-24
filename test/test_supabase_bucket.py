from __future__ import annotations

import io
from types import SimpleNamespace
from unittest.mock import MagicMock

import pytest
from storage3.utils import StorageException

from src.core.exceptions import StorageVaultError
import src.db_providers.supabase_bucket as bucket_mod  # apne actual module path se adjust karo


class FakeStorageBucketAPI:
    def __init__(self, store: dict[str, bytes] | None = None) -> None:
        self.store: dict[str, bytes] = store if store is not None else {}
        self.fail_download_path: str | None = None
        self.fail_upload_path: str | None = None

    def upload(self, path: str, file: bytes, file_options: dict | None = None) -> dict:
        if self.fail_upload_path == path:
            raise StorageException({"message": "Simulated upload error", "statusCode": 400})
        if path in self.store and (not file_options or not file_options.get("upsert")):
            raise StorageException({"message": "Duplicate object", "statusCode": 409})
        self.store[path] = file
        return {"path": path}

    def create_signed_url(self, path: str, expires_in: int = 60) -> dict:
        if path not in self.store:
            raise StorageException({"message": "Object not found", "statusCode": 404})
        return {"signedURL": f"https://example.supabase.co/storage/v1/object/sign/test-bucket/{path}?token=abc&exp={expires_in}"}

    def remove(self, paths: list[str]) -> list[dict]:
        removed = []
        for p in paths:
            self.store.pop(p, None)
            removed.append({"name": p})
        return removed

    def download(self, path: str) -> bytes:
        if self.fail_download_path == path:
            raise StorageException({"message": "Simulated download error", "statusCode": 500})
        if path not in self.store:
            raise StorageException({"message": "File missing", "statusCode": 404})
        return self.store[path]


class FakeStorageNamespace:
    def __init__(self, bucket_api: FakeStorageBucketAPI, bucket_accessible: bool = True) -> None:
        self._bucket_api = bucket_api
        self._bucket_accessible = bucket_accessible

    def get_bucket(self, bucket_name: str) -> dict:
        if not self._bucket_accessible:
            raise StorageException({"message": "Bucket inaccessible", "statusCode": 404})
        return {"id": bucket_name, "name": bucket_name}

    def from_(self, bucket_name: str) -> FakeStorageBucketAPI:
        return self._bucket_api


@pytest.fixture(autouse=True)
def reset_singleton(monkeypatch: pytest.MonkeyPatch):
    bucket_mod.reset_vault_client()
    fake_settings = SimpleNamespace(
        supabase_url="https://example.supabase.co",
        supabase_service_role_key=SimpleNamespace(get_secret_value=lambda: "service-role-secret"),
        supabase_storage_bucket="verified-invoices-prod",
        supabase_signed_url_ttl=120,
    )
    monkeypatch.setattr(bucket_mod, "settings", fake_settings)

    bucket_api = FakeStorageBucketAPI()
    storage_ns = FakeStorageNamespace(bucket_api=bucket_api, bucket_accessible=True)
    fake_client = MagicMock()
    fake_client.storage = storage_ns

    monkeypatch.setattr(bucket_mod, "create_client", lambda **kwargs: fake_client)
    yield bucket_api, storage_ns
    bucket_mod.reset_vault_client()


def test_upload_signed_url_download_and_delete(reset_singleton):
    bucket_api, _ = reset_singleton
    payload = b"%PDF-1.4 fake invoice bytes"

    uploaded = bucket_mod.upload_original_document(
        storage_path="/2026/12/thr_123_invoice.pdf",
        file_data=payload,
    )
    assert uploaded["bucket"] == "verified-invoices-prod"
    assert uploaded["storage_path"] == "2026/12/thr_123_invoice.pdf"
    assert "signedURL" not in uploaded
    assert uploaded["signed_url"].startswith("https://")

    fresh_url = bucket_mod.get_fresh_signed_url("2026/12/thr_123_invoice.pdf")
    assert "exp=120" in fresh_url

    downloaded = bucket_mod.download_document_bytes("2026/12/thr_123_invoice.pdf")
    assert downloaded == payload
    del downloaded

    bucket_mod.delete_document("2026/12/thr_123_invoice.pdf")
    assert "2026/12/thr_123_invoice.pdf" not in bucket_api.store


def test_upload_from_binary_io_stream_resets_cursor():
    stream = io.BytesIO(b"PNG-IMAGE-BYTES")
    stream.seek(len(stream.getvalue()))  # cursor end par set kiya

    result = bucket_mod.upload_original_document(
        storage_path="2026/12/scan.png",
        file_data=stream,
        content_type="image/png",
    )
    assert result["storage_path"] == "2026/12/scan.png"
    assert bucket_mod.download_document_bytes("2026/12/scan.png") == b"PNG-IMAGE-BYTES"


@pytest.mark.parametrize("bad_data", [b"", io.BytesIO(b"")])
def test_empty_file_raises_storage_vault_error(bad_data):
    with pytest.raises(StorageVaultError, match="empty document"):
        bucket_mod.upload_original_document("2026/12/empty.pdf", bad_data)


@pytest.mark.parametrize("bad_path", ["", "   ", "/"])
def test_empty_path_raises_storage_vault_error(bad_path):
    with pytest.raises(StorageVaultError, match="cannot be empty"):
        bucket_mod.download_document_bytes(bad_path)


def test_download_storage_exception_raises_storage_vault_error(reset_singleton):
    bucket_api, _ = reset_singleton
    bucket_api.fail_download_path = "2026/12/broken.pdf"

    with pytest.raises(StorageVaultError, match="Failed to retrieve document"):
        bucket_mod.download_document_bytes("2026/12/broken.pdf")


def test_bucket_inaccessible_raises_storage_vault_error(reset_singleton):
    _, storage_ns = reset_singleton
    storage_ns._bucket_accessible = False

    with pytest.raises(StorageVaultError, match="inaccessible"):
        bucket_mod.get_supabase_bucket()