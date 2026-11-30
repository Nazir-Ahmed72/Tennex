from alembic.script import ScriptDirectory
from sqlalchemy import create_engine, inspect, text

from app.db import session as db_session
from app.db.base import Base
from app.db.migrate import alembic_config, upgrade_to_head
from app.db.models import Match, MatchStatus


def test_migrations_create_tables_matching_models(db_url: str):
    upgrade_to_head(db_url)
    engine = create_engine(db_url)
    try:
        insp = inspect(engine)
        assert set(Base.metadata.tables) <= set(insp.get_table_names())
        for name, table in Base.metadata.tables.items():
            migrated = {c["name"] for c in insp.get_columns(name)}
            modelled = {c.name for c in table.columns}
            assert migrated == modelled, name
        head = ScriptDirectory.from_config(alembic_config()).get_current_head()
        with engine.connect() as conn:
            assert conn.execute(text("SELECT version_num FROM alembic_version")).scalar() == head
    finally:
        engine.dispose()


def test_upgrade_twice_is_harmless(db_url: str):
    upgrade_to_head(db_url)
    upgrade_to_head(db_url)


def test_insert_and_read_match_with_defaults(db_url: str):
    upgrade_to_head(db_url)
    with db_session.get_session_factory()() as s:
        s.add(Match(title="Final"))
        s.commit()
    with db_session.get_session_factory()() as s:
        m = s.query(Match).one()
        assert m.id == 1
        assert m.status == MatchStatus.REGISTERED.value
        assert m.progress == 0.0
        assert m.created_at is not None and m.updated_at is not None


def test_sqlite_foreign_keys_enabled(db_url: str):
    with db_session.get_engine().connect() as conn:
        assert conn.execute(text("PRAGMA foreign_keys")).scalar() == 1


def test_check_connection(db_url: str):
    assert db_session.check_connection() is True


def test_get_db_yields_and_closes(db_url: str):
    gen = db_session.get_db()
    session = next(gen)
    assert session.execute(text("SELECT 1")).scalar() == 1
    gen.close()
