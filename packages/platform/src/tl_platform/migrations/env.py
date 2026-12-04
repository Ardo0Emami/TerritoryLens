"""Alembic environment: forward-only, runs as tl_migrator via MIGRATION_DATABASE_URL."""

import os

from alembic import context
from sqlalchemy import create_engine

config = context.config
url = config.attributes.get("url") or os.environ["MIGRATION_DATABASE_URL"]

with create_engine(url).connect() as connection:
    context.configure(connection=connection, target_metadata=None)
    with context.begin_transaction():
        context.run_migrations()
