"""Tests never use live cloud storage, even when local .env enables Azure."""
import pytest

@pytest.fixture(scope="session", autouse=True)
def offline_document_storage():
    from backend.app.config import get_settings
    from backend.app.documents import blob_storage
    def disabled():
        raise AssertionError("Live cloud storage is disabled in regression tests")
    with pytest.MonkeyPatch.context() as patch:
        patch.setenv("DOCUMENT_STORAGE_BACKEND", "postgres")
        patch.setenv("AZURE_STORAGE_ACCOUNT_URL", "")
        patch.setattr(get_settings(), "DOCUMENT_STORAGE_BACKEND", "postgres")
        patch.setattr(blob_storage, "get_document_store", disabled)
        yield
