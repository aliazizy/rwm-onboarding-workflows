"""Private, keyless Azure adapter. No public URLs, account keys or SAS tokens."""
from functools import lru_cache
import re
from azure.identity import AzureCliCredential, ManagedIdentityCredential
from azure.storage.blob import BlobServiceClient, ContentSettings
from azure.core.exceptions import AzureError
from backend.app.config import get_settings

class DocumentStorageError(RuntimeError):
    """An unavailable, missing or corrupt payload must fail closed."""


def blob_name(storage_key: str) -> str:
    # Keys come from guarded SQL, never request paths or client-supplied URLs.
    if not re.fullmatch(r"azure:v1/tenants/[0-9a-f]{2,72}/cases/[0-9a-f]{2,72}/documents/doc_[0-9a-f]{32}/[0-9a-f]{64}", storage_key):
        raise DocumentStorageError("Invalid document storage reference")
    return storage_key.removeprefix("azure:")

class AzureDocumentStore:
    def __init__(self, account_url, container, auth_mode, client_id=None):
        credential = (ManagedIdentityCredential(client_id=client_id) if client_id else ManagedIdentityCredential()) if auth_mode == "managed_identity" else AzureCliCredential(process_timeout=15)
        self.client = BlobServiceClient(account_url, credential=credential,
            connection_timeout=10, read_timeout=30, retry_total=2)
        self.container = container

    def put(self, key, content, mime):
        name = blob_name(key)
        try:
            self.client.get_blob_client(self.container, name).upload_blob(
                content, blob_type="BlockBlob", overwrite=False,
                content_settings=ContentSettings(content_type=mime,
                    cache_control="no-store", content_disposition="attachment"),
                metadata={"sha256": name.rsplit("/", 1)[-1]}, timeout=30)
        except AzureError as exc:
            # The server may have accepted a timed-out write. Leave its unique
            # unreferenced object for reconciliation; never overwrite a version.
            raise DocumentStorageError("Document storage is unavailable") from exc

    def get(self, key, expected_size):
        try:
            blob = self.client.get_blob_client(self.container, blob_name(key))
            # Metadata size is DB-validated <= 5 MiB. Bound memory/network reads.
            data = blob.download_blob(offset=0, length=expected_size + 1, timeout=30).readall()
            return bytes(data)
        except AzureError as exc:
            raise DocumentStorageError("Document storage is unavailable") from exc

@lru_cache(maxsize=8)
def _store(account_url, container, auth_mode, client_id):
    return AzureDocumentStore(account_url, container, auth_mode, client_id)

def get_document_store():
    settings = get_settings()
    if not settings.AZURE_STORAGE_ACCOUNT_URL:
        raise DocumentStorageError("Azure document storage is not configured")
    return _store(settings.AZURE_STORAGE_ACCOUNT_URL, settings.AZURE_STORAGE_CONTAINER,
        settings.AZURE_STORAGE_AUTH_MODE, settings.AZURE_STORAGE_MANAGED_IDENTITY_CLIENT_ID)
