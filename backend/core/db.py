from contextlib import contextmanager

from fastapi import HTTPException
from sqlalchemy import MetaData, create_engine, select

from core.config import DATABASE_URL

metadata = MetaData()
engine = create_engine(DATABASE_URL, pool_pre_ping=True)

@contextmanager
def transaction():
    with engine.begin() as conn:
        yield conn


def lookup(conn, table, code, lock=False):
    statement = select(table).where(table.c.code == code)
    if lock:
        statement = statement.with_for_update()
    row = conn.execute(statement).mappings().first()
    if row is None:
        raise HTTPException(404, f'编号 {code} 不存在')
    return dict(row)


def records(conn, table, filters=(), limit=150):
    statement = select(table).where(*filters).order_by(table.c.code.desc()).limit(limit)
    return [dict(row) for row in conn.execute(statement).mappings()]
