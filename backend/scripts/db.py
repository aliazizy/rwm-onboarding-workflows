"""Database management CLI for Brades.

Provides commands for:
- Role bootstrap (database/00_roles.sql)
- Database creation & lifecycle (exact brades_dev and pattern brades_verify_*)
- Deep baseline schema-drift inspection and stamping
- Alembic migration execution
- Automated verification tests
"""
import argparse
import os
import re
import sys
import uuid
from pathlib import Path
from typing import Optional
from urllib.parse import urlsplit, urlunsplit
import psycopg2
from psycopg2 import sql
from alembic import command
from alembic.config import Config

REPO_ROOT = Path(__file__).resolve().parents[2]
ALEMBIC_INI = REPO_ROOT / "backend" / "alembic.ini"
CORE_SCHEMA_SQL = REPO_ROOT / "database" / "01_core_schema.sql"
ROLES_SQL = REPO_ROOT / "database" / "00_roles.sql"
if str(REPO_ROOT) not in sys.path:
    sys.path.insert(0, str(REPO_ROOT))

def replace_dsn_dbname(dsn: str, dbname: str) -> str:
    """Properly replace the database name in a DSN preserving user, pass, host, port, and query params."""
    parts = urlsplit(dsn)
    new_path = f"/{dbname}"
    return urlunsplit((parts.scheme, parts.netloc, new_path, parts.query, parts.fragment))


def get_bootstrap_dsn(dbname: Optional[str] = "postgres") -> str:
    """Get connection DSN for bootstrap/admin user."""
    base_dsn = os.environ.get("BOOTSTRAP_DATABASE_URL", "postgresql://localhost:5432/postgres")
    if dbname:
        return replace_dsn_dbname(base_dsn, dbname)
    return base_dsn


def get_app_dsn(dbname: str) -> str:
    base_dsn = os.environ.get("DATABASE_URL", "postgresql://brades_app_user@localhost:5432/brades_dev")
    return replace_dsn_dbname(base_dsn, dbname)


def get_auth_dsn(dbname: str) -> str:
    base_dsn = os.environ.get("AUTH_DATABASE_URL", "postgresql://brades_auth_user@localhost:5432/brades_dev")
    return replace_dsn_dbname(base_dsn, dbname)


def validate_dbname(name: str, allow_dev: bool = True, allow_verify: bool = True) -> None:
    """Strict database name validation.

    Requires an exact 'brades_dev' match for development,
    and a strict 'brades_verify_[a-zA-Z0-9_]+' regex match for verify databases.
    """
    if not isinstance(name, str) or not name:
        raise ValueError("Database name must be a non-empty string.")
    if not re.match(r"^[a-zA-Z0-9_]+$", name):
        raise ValueError(f"Database name '{name}' contains illegal characters.")

    is_dev = name == "brades_dev"
    is_verify = bool(re.match(r"^brades_verify_[a-zA-Z0-9_]+$", name))

    if allow_dev and is_dev:
        return
    if allow_verify and is_verify:
        return

    allowed = []
    if allow_dev:
        allowed.append("exact 'brades_dev'")
    if allow_verify:
        allowed.append("pattern 'brades_verify_*'")
    raise ValueError(f"Invalid database name '{name}'. Allowed: {', '.join(allowed)}.")


def bootstrap_roles() -> None:
    """Run database/00_roles.sql using bootstrap credentials."""
    print("Executing cluster roles bootstrap from database/00_roles.sql...")
    dsn = get_bootstrap_dsn("postgres")
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    with conn.cursor() as cur:
        with open(ROLES_SQL, "r", encoding="utf-8") as f:
            cur.execute(f.read())

        app_pw = os.environ.get("APP_DB_PASSWORD")
        if app_pw:
            cur.execute(sql.SQL("ALTER ROLE brades_app_user WITH PASSWORD %s;"), [app_pw])
            print("Set brades_app_user password from environment.")

        auth_pw = os.environ.get("AUTH_DB_PASSWORD")
        if auth_pw:
            cur.execute(sql.SQL("ALTER ROLE brades_auth_user WITH PASSWORD %s;"), [auth_pw])
            print("Set brades_auth_user password from environment.")

    conn.close()
    print("Cluster roles bootstrapped successfully.")


def create_database(name: str) -> None:
    """Create database if it does not already exist."""
    validate_dbname(name, allow_dev=True, allow_verify=True)
    dsn = get_bootstrap_dsn("postgres")
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute("SELECT 1 FROM pg_database WHERE datname = %s", (name,))
        if not cur.fetchone():
            cur.execute(sql.SQL("CREATE DATABASE {}").format(sql.Identifier(name)))
            print(f"Created database '{name}'.")
        else:
            print(f"Database '{name}' already exists.")
    conn.close()


def drop_database(name: str) -> None:
    """Drop database. STRICTLY restricted to brades_verify_* databases."""
    if name == "brades_dev":
        raise ValueError("Refusing to drop development database 'brades_dev'.")
    validate_dbname(name, allow_dev=False, allow_verify=True)

    dsn = get_bootstrap_dsn("postgres")
    conn = psycopg2.connect(dsn)
    conn.autocommit = True
    with conn.cursor() as cur:
        cur.execute(
            """
            SELECT pg_terminate_backend(pid)
              FROM pg_stat_activity
             WHERE datname = %s AND pid <> pg_backend_pid();
            """,
            (name,),
        )
        cur.execute(sql.SQL("DROP DATABASE IF EXISTS {}").format(sql.Identifier(name)))
        print(f"Dropped verify database '{name}'.")
    conn.close()


def verify_baseline_schema(name: str) -> None:
    """Verify full auth/public definitions against the frozen SQL baseline.

    A fresh reference database on the same cluster avoids hand-maintained counts
    or substring checks. The target is read-only; stamping is allowed only after
    a complete schema dump match, including functions, triggers and ACLs.
    """
    from backend.scripts.schema_baseline import verify_schema
    validate_dbname(name)
    print(f"Verifying frozen baseline definitions on '{name}'...")
    verify_schema(get_bootstrap_dsn(name))
    print(f"Baseline schema verification passed for '{name}'.")


def get_alembic_config(dbname: str) -> Config:
    validate_dbname(dbname, allow_dev=True, allow_verify=True)
    cfg = Config(str(ALEMBIC_INI))
    target_dsn = get_bootstrap_dsn(dbname)
    cfg.set_main_option("sqlalchemy.url", target_dsn)
    return cfg


def run_migrations(dbname: str, target: str = "head") -> None:
    validate_dbname(dbname, allow_dev=True, allow_verify=True)
    print(f"Running Alembic migrations on '{dbname}' to target '{target}'...")
    cfg = get_alembic_config(dbname)
    command.upgrade(cfg, target)
    print(f"Migrations to '{target}' completed for '{dbname}'.")


def stamp_baseline(dbname: str) -> None:
    """Verify baseline schema and stamp Alembic revision 0001."""
    validate_dbname(dbname, allow_dev=True, allow_verify=True)
    verify_baseline_schema(dbname)
    print(f"Stamping baseline revision '0001' on '{dbname}'...")
    cfg = get_alembic_config(dbname)
    command.stamp(cfg, "0001")
    print(f"Successfully stamped '0001' on '{dbname}'.")


def main() -> None:
    parser = argparse.ArgumentParser(description="Brades database utility")
    subparsers = parser.add_subparsers(dest="command", required=True)

    # bootstrap-roles
    subparsers.add_parser("bootstrap-roles", help="Bootstrap cluster roles from 00_roles.sql")

    # create-db
    p_create = subparsers.add_parser("create-db", help="Create database")
    p_create.add_argument("name", help="Database name (exact 'brades_dev' or 'brades_verify_*')")

    # drop-db
    p_drop = subparsers.add_parser("drop-db", help="Drop database (restricted to 'brades_verify_*')")
    p_drop.add_argument("name", help="Database name (must start with brades_verify_)")

    # verify-baseline
    p_ver = subparsers.add_parser("verify-baseline", help="Verify schema conforms exactly to baseline")
    p_ver.add_argument("name", help="Database name")

    # migrate
    p_mig = subparsers.add_parser("migrate", help="Run migrations")
    p_mig.add_argument("--db", default="brades_dev", help="Database name")
    p_mig.add_argument("--target", default="head", help="Migration target")

    # stamp-baseline
    p_stamp = subparsers.add_parser("stamp-baseline", help="Verify baseline and stamp 0001")
    p_stamp.add_argument("--db", default="brades_dev", help="Database name")

    args = parser.parse_args()

    if args.command == "bootstrap-roles":
        bootstrap_roles()
    elif args.command == "create-db":
        create_database(args.name)
    elif args.command == "drop-db":
        drop_database(args.name)
    elif args.command == "verify-baseline":
        verify_baseline_schema(args.name)
    elif args.command == "migrate":
        run_migrations(args.db, args.target)
    elif args.command == "stamp-baseline":
        stamp_baseline(args.db)


if __name__ == "__main__":
    main()
