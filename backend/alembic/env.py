"""Alembic environment configuration.

Migrations are applied using administrative/bootstrap credentials.
The version table is isolated inside the 'alembic' schema to avoid polluting
the 'public' tenant schema and to preserve strict Row-Level Security checks.
"""
import os
from logging.config import fileConfig
from sqlalchemy import engine_from_config, pool, text
from alembic import context

config = context.config

if config.config_file_name is not None:
    fileConfig(config.config_file_name)

target_metadata = None


def get_migration_url() -> str:
    """Retrieve migration database URL.

    Checks:
    1. context.get_x_argument(as_dictionary=True).get('db_url')
    2. config.get_main_option('sqlalchemy.url')
    3. os.environ['MIGRATION_DATABASE_URL'] or os.environ['BOOTSTRAP_DATABASE_URL']
    4. Default to local postgres on brades_dev
    """
    x_args = context.get_x_argument(as_dictionary=True)
    if "db_url" in x_args and x_args["db_url"]:
        return x_args["db_url"]

    opt = config.get_main_option("sqlalchemy.url")
    if opt and not opt.startswith("%("):
        return opt

    env_url = os.environ.get("MIGRATION_DATABASE_URL") or os.environ.get("BOOTSTRAP_DATABASE_URL")
    if env_url:
        return env_url

    return "postgresql://localhost:5432/brades_dev"


def run_migrations_offline() -> None:
    """Run migrations in 'offline' mode."""
    url = get_migration_url()
    context.configure(
        url=url,
        target_metadata=target_metadata,
        literal_binds=True,
        dialect_opts={"paramstyle": "named"},
        version_table="alembic_version",
        version_table_schema="alembic",
    )

    with context.begin_transaction():
        context.run_migrations()


def run_migrations_online() -> None:
    """Run migrations in 'online' mode."""
    url = get_migration_url()
    configuration = config.get_section(config.config_ini_section, {})
    configuration["sqlalchemy.url"] = url

    connectable = engine_from_config(
        configuration,
        prefix="sqlalchemy.",
        poolclass=pool.NullPool,
    )

    with connectable.connect() as connection:
        # Ensure the isolated alembic schema exists before configuring version table
        connection.execute(text("CREATE SCHEMA IF NOT EXISTS alembic;"))
        connection.commit()

        context.configure(
            connection=connection,
            target_metadata=target_metadata,
            version_table="alembic_version",
            version_table_schema="alembic",
            transaction_per_migration=True,
        )

        with context.begin_transaction():
            context.run_migrations()


if context.is_offline_mode():
    run_migrations_offline()
else:
    run_migrations_online()
