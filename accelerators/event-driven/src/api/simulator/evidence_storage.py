"""Private Blob Storage for uploaded evidence, with an in-memory twin for offline tests."""

from __future__ import annotations

import os
from threading import Lock

from azure.core.exceptions import ResourceExistsError, ResourceNotFoundError
from azure.storage.blob import BlobServiceClient, ContentSettings


CONTAINER = os.getenv("EVIDENCE_BLOB_CONTAINER", "evidence")


class MemoryEvidenceBlobStore:
    def __init__(self):
        self.blobs: dict[str, tuple[bytes, str, str]] = {}
        self.lock = Lock()

    def put(self, path: str, data: bytes, content_type: str, sha256: str) -> bool:
        with self.lock:
            if path in self.blobs:
                if self.blobs[path][2] != sha256:
                    raise ValueError("evidence blob path already exists with different content")
                return False
            self.blobs[path] = (data, content_type, sha256)
            return True

    def get(self, path: str) -> tuple[bytes, str, str]:
        with self.lock:
            try:
                return self.blobs[path]
            except KeyError as exc:
                raise FileNotFoundError(path) from exc

    def delete(self, path: str) -> None:
        with self.lock:
            self.blobs.pop(path, None)

    def clear(self) -> None:
        with self.lock:
            self.blobs.clear()


class AzureEvidenceBlobStore:
    def __init__(self, endpoint: str, credential):
        self.container = BlobServiceClient(account_url=endpoint, credential=credential).get_container_client(CONTAINER)

    def put(self, path: str, data: bytes, content_type: str, sha256: str) -> bool:
        blob = self.container.get_blob_client(path)
        try:
            blob.upload_blob(data, overwrite=False, metadata={"sha256": sha256},
                             content_settings=ContentSettings(content_type=content_type))
            return True
        except ResourceExistsError:
            existing = blob.get_blob_properties()
            if (existing.metadata or {}).get("sha256") != sha256:
                raise ValueError("evidence blob path already exists with different content")
            return False

    def get(self, path: str) -> tuple[bytes, str, str]:
        blob = self.container.get_blob_client(path)
        try:
            properties = blob.get_blob_properties()
            content = blob.download_blob().readall()
        except ResourceNotFoundError as exc:
            raise FileNotFoundError(path) from exc
        content_type = properties.content_settings.content_type or ""
        sha256 = (properties.metadata or {}).get("sha256", "")
        return content, content_type, sha256

    def delete(self, path: str) -> None:
        self.container.delete_blob(path, delete_snapshots="include")


def make_evidence_blob_store(endpoint: str, credential, *, memory: bool):
    if memory:
        return MemoryEvidenceBlobStore()
    if not endpoint:
        raise ValueError("EVIDENCE_BLOB_ENDPOINT is required when the API uses Azure Table Storage")
    return AzureEvidenceBlobStore(endpoint, credential)
