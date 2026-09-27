from sqlalchemy import inspect, text
from sqlmodel import Session, SQLModel, create_engine

from . import config

config.DATA_DIR.mkdir(parents=True, exist_ok=True)
engine = create_engine(
    f"sqlite:///{config.DB_PATH}", connect_args={"check_same_thread": False}
)


def init_db() -> None:
    from . import models  # noqa: F401

    SQLModel.metadata.create_all(engine)
    # create_all doesn't add columns to existing tables.
    added = {
        "series": {"description": "VARCHAR NOT NULL DEFAULT ''", "look_requests": "JSON",
                   "ref_requests": "JSON", "set_requests": "JSON", "bible_history": "JSON",
                   "entry_requests": "JSON", "theme": "VARCHAR NOT NULL DEFAULT 'default'"},
        "chapter": {"requested": "BOOLEAN NOT NULL DEFAULT 0"},
    }
    for table, columns in added.items():
        existing = {c["name"] for c in inspect(engine).get_columns(table)}
        for name, ddl in columns.items():
            if name not in existing:
                with engine.begin() as conn:
                    conn.execute(text(f"ALTER TABLE {table} ADD COLUMN {name} {ddl}"))


def get_session():
    with Session(engine) as session:
        yield session
