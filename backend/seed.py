from sqlalchemy.dialects.mysql import insert as mysql_insert
from sqlalchemy.dialects.sqlite import insert as sqlite_insert

from backend.storage import database, database_url, requisitions

DEADLINE = "2026-12-18T17:00:00+08:00"


def seed(url=None):
    engine = database(database_url() if url is None else url)
    try:
        with engine.begin() as connection:
            values = dict(
                id="REQ-001", buyer="campus-buyer", budget=90000, status="open",
                lines=[
                    {"id": "BAG", "name": "定制帆布袋", "quantity": 60, "unit": "个", "deadline": DEADLINE},
                    {"id": "BADGE", "name": "参赛证", "quantity": 60, "unit": "张", "deadline": DEADLINE},
                ],
            )
            if connection.dialect.name == "mysql":
                statement = mysql_insert(requisitions).values(**values)
                statement = statement.on_duplicate_key_update(id=requisitions.c.id)
            else:
                statement = sqlite_insert(requisitions).values(**values).on_conflict_do_nothing(index_elements=["id"])
            connection.execute(statement)
    finally:
        engine.dispose()


if __name__ == "__main__":
    seed()
