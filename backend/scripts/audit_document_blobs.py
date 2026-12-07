"""Read-only reconciliation of Azure payloads against committed PostgreSQL metadata.

Run as an administrator, never through a client-facing endpoint. No deletion is
performed: an interrupted cross-system transaction can leave an unreferenced
private blob. Confirm transaction outcomes and backups before manual removal.
"""
import argparse
from datetime import datetime, timedelta, timezone
import json
import psycopg
from backend.scripts.db import get_bootstrap_dsn, validate_dbname
from backend.app.documents.blob_storage import get_document_store


def compare_inventory(references, inventory, now, minimum_age_hours=24):
    cutoff = now - timedelta(hours=minimum_age_hours)
    return {
        "referenced_count": len(references),
        "current_blob_count": len(inventory),
        "missing_payloads": sorted(references - inventory.keys()),
        "unreferenced_older_than_grace_period": sorted(
            key for key, created in inventory.items() if key not in references and created < cutoff),
    }


def audit(dbname, minimum_age_hours=24):
    validate_dbname(dbname)
    if minimum_age_hours < 1:
        raise ValueError("Use a grace period of at least one hour")
    with psycopg.connect(get_bootstrap_dsn(dbname)) as conn:
        conn.execute("SET TRANSACTION READ ONLY")
        references = {row[0] for row in conn.execute(
            "SELECT blob_storage_key FROM public.case_documents WHERE blob_storage_key LIKE 'azure:%'")}
    store = get_document_store()
    inventory = {"azure:" + blob.name: blob.creation_time
        for blob in store.client.get_container_client(store.container).list_blobs(name_starts_with="v1/tenants/")}
    return compare_inventory(references, inventory, datetime.now(timezone.utc), minimum_age_hours)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--db", default="brades_dev")
    parser.add_argument("--minimum-age-hours", type=int, default=24)
    args = parser.parse_args()
    print(json.dumps(audit(args.db, args.minimum_age_hours), indent=2))

if __name__ == "__main__":
    main()
