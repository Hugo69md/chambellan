from alembic import context

import app.domain.models  # noqa: F401  (registers tables for autogenerate)
from app.config import Settings
from app.db.session import Base, make_engine

engine = make_engine(context.config.attributes.get("url") or Settings().database_url)
with engine.connect() as connection:
    # render_as_batch: SQLite can't ALTER most things, batch mode recreates the table.
    context.configure(connection=connection, target_metadata=Base.metadata, render_as_batch=True)
    with context.begin_transaction():
        context.run_migrations()
