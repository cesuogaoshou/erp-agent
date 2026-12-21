from alembic import context

from backend.storage import database, database_url, metadata

url = (
    context.config.attributes.get("database_url")
    or context.config.get_main_option("sqlalchemy.url")
    or database_url()
)


def include_object(object_, name, type_, reflected, compare_to):
    if context.get_context().dialect.name == "mysql":
        if type_ in {"index", "unique_constraint"} and name == "uq_pending_draft_per_requisition":
            return False
        if type_ == "column" and object_.table.name == "drafts" and name == "pending_requisition_id":
            return False
    return True


if context.is_offline_mode():
    context.configure(url=url, target_metadata=metadata, literal_binds=True)
    with context.begin_transaction():
        context.run_migrations()
else:
    engine = database(url)
    try:
        with engine.connect() as connection:
            context.configure(connection=connection, target_metadata=metadata, include_object=include_object)
            with context.begin_transaction():
                context.run_migrations()
    finally:
        engine.dispose()
