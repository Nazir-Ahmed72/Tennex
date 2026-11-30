"""Migration 0002 (refinement 5): users, tournaments, jobs, events, game states, settings."""

from datetime import date

import pytest
from alembic import command
from sqlalchemy import create_engine, inspect, select, text
from sqlalchemy.exc import IntegrityError

from app.contracts.common import Point2D
from app.contracts.events import Event, EventSource, EventType
from app.contracts.game_state import GameState, MatchPhase
from app.db import session as db_session
from app.db.migrate import alembic_config, upgrade_to_head
from app.db.models import (
    EventRow,
    GameStateRow,
    Job,
    JobStatus,
    Match,
    Setting,
    Tournament,
    User,
    UserRole,
    UserStatus,
    Visibility,
)
from app.db.records import event_to_row, row_to_event, row_to_state, state_to_row


@pytest.fixture
def session(db_url: str):
    upgrade_to_head(db_url)
    with db_session.get_session_factory()() as s:
        yield s


def _user(n: int = 1, **kw) -> User:
    return User(email=f"u{n}@x.com", username=f"user{n}", password_hash="h", full_name=f"User {n}", **kw)


def _event(match_id: int, **kw) -> Event:
    base = dict(
        match_id=match_id,
        type=EventType.ACE,
        frame_idx=120,
        t_ms=4000,
        player_id=1,
        serve_number=1,
        location_m=Point2D(x=1.0, y=5.2),
        ends_point=True,
        point_winner=1,
        confidence=0.8,
        details={"speed": 41.5, "close_call": False},
    )
    return Event(**(base | kw))


def _state(match_id: int, after: str | None) -> GameState:
    return GameState(
        match_id=match_id,
        after_event_id=after,
        points=(1, 0),
        point_display=("15", "0"),
        games=(0, 0),
        sets_won=(0, 0),
        server=1,
        serve_number=1,
        serve_side="ad",
        phase=MatchPhase.IN_PROGRESS,
    )


# ---------------------------------------------------------------- migration


def test_upgrade_keeps_existing_matches_with_defaults(db_url: str):
    cfg = alembic_config(db_url)
    command.upgrade(cfg, "0001")
    engine = create_engine(db_url)
    try:
        with engine.begin() as conn:
            conn.execute(
                text(
                    "INSERT INTO matches (title, source_type, status, progress, created_at, updated_at) "
                    "VALUES ('old', 'path', 'completed', 1.0, '2026-10-12', '2026-10-12')"
                )
            )
        command.upgrade(cfg, "head")
        with engine.connect() as conn:
            row = conn.execute(text("SELECT title, visibility, best_of, owner_id FROM matches")).one()
        assert tuple(row) == ("old", "private", 3, None)
    finally:
        engine.dispose()


def test_downgrade_to_0001_and_back(db_url: str):
    cfg = alembic_config(db_url)
    command.upgrade(cfg, "head")
    command.downgrade(cfg, "0001")
    engine = create_engine(db_url)
    try:
        insp = inspect(engine)
        assert "users" not in insp.get_table_names()
        assert "owner_id" not in {c["name"] for c in insp.get_columns("matches")}
    finally:
        engine.dispose()
    command.upgrade(cfg, "head")


# ---------------------------------------------------------------- users


def test_user_defaults_pending_general(session):
    session.add(_user())
    session.commit()
    u = session.scalars(select(User)).one()
    assert (u.role, u.status, u.failed_login_count) == (UserRole.GENERAL.value, UserStatus.PENDING.value, 0)
    assert u.created_at is not None and u.approved_at is None and u.locked_until is None


@pytest.mark.parametrize("field", ["email", "username"])
def test_user_email_and_username_unique(session, field):
    session.add(_user(1))
    session.commit()
    other = _user(2)
    setattr(other, field, getattr(_user(1), field))
    session.add(other)
    with pytest.raises(IntegrityError):
        session.commit()


def test_approved_by_points_to_admin(session):
    admin = _user(1, role=UserRole.ADMIN.value, status=UserStatus.ACTIVE.value)
    session.add(admin)
    session.flush()
    session.add(_user(2, status=UserStatus.ACTIVE.value, approved_by=admin.id))
    session.commit()
    with pytest.raises(IntegrityError):
        session.add(_user(3, approved_by=999))
        session.commit()


# ---------------------------------------------------------------- matches and tournaments


def test_match_owner_tournament_and_defaults(session):
    org = _user(1, role=UserRole.ORGANIZER.value)
    session.add(org)
    session.flush()
    t = Tournament(organizer_id=org.id, name="Campus Open", start_date=date(2026, 11, 1))
    session.add(t)
    session.flush()
    session.add(Match(title="SF", owner_id=org.id, tournament_id=t.id, round="sf", player1_name="A", player2_name="B"))
    session.commit()
    m = session.scalars(select(Match)).one()
    assert (m.visibility, m.best_of, m.surface) == (Visibility.PRIVATE.value, 3, None)

    session.delete(t)  # deleting a tournament keeps its matches
    session.commit()
    session.expire_all()
    assert session.get(Match, m.id).tournament_id is None


def test_match_best_of_must_be_3_or_5(session):
    session.add(Match(title="x", best_of=4))
    with pytest.raises(IntegrityError):
        session.commit()


def test_match_owner_must_exist(session):
    session.add(Match(title="x", owner_id=42))
    with pytest.raises(IntegrityError):
        session.commit()


# ---------------------------------------------------------------- jobs


def test_job_defaults_and_progress_range(session):
    session.add(Match(title="m"))
    session.flush()
    session.add(Job(match_id=1))
    session.commit()
    job = session.scalars(select(Job)).one()
    assert (job.status, job.progress, job.stage, job.pid) == (JobStatus.QUEUED.value, 0.0, None, None)
    job.progress = 1.5
    with pytest.raises(IntegrityError):
        session.commit()


# ---------------------------------------------------------------- events and game states


def test_event_round_trip_through_row(session):
    session.add(Match(title="m"))
    session.flush()
    event = _event(1)
    session.add(event_to_row(event))
    session.commit()
    session.expire_all()
    row = session.get(EventRow, event.event_id)
    assert (row.type, row.t_ms, row.ends_point, row.point_winner) == ("ace", 4000, True, 1)
    assert "type" not in row.data and row.data["details"]["speed"] == 41.5
    assert row_to_event(row) == event


def test_manual_correction_row_keeps_supersedes(session):
    session.add(Match(title="m"))
    session.flush()
    original = _event(1)
    fix = _event(1, type=EventType.FAULT, ends_point=False, point_winner=None, source=EventSource.MANUAL,
                 supersedes=original.event_id)
    session.add_all([event_to_row(original), event_to_row(fix)])
    session.commit()
    rows = session.scalars(select(EventRow).where(EventRow.supersedes == original.event_id)).all()
    assert [row_to_event(r) for r in rows] == [fix]


def test_game_state_round_trip_through_row(session):
    session.add(Match(title="m"))
    session.flush()
    state = _state(1, after="abc")
    session.add(state_to_row(state, t_ms=4000))
    session.commit()
    session.expire_all()
    row = session.scalars(select(GameStateRow)).one()
    assert (row.after_event_id, row.t_ms) == ("abc", 4000)
    assert row_to_state(row) == state


def test_deleting_match_cascades_to_jobs_events_states(session):
    session.add(Match(title="m"))
    session.flush()
    session.add_all([Job(match_id=1), event_to_row(_event(1)), state_to_row(_state(1, None), 0)])
    session.commit()
    session.delete(session.get(Match, 1))
    session.commit()
    for model in (Job, EventRow, GameStateRow):
        assert session.scalars(select(model)).all() == []


def test_event_needs_existing_match(session):
    session.add(event_to_row(_event(7)))
    with pytest.raises(IntegrityError):
        session.commit()


# ---------------------------------------------------------------- settings


def test_setting_stores_json(session):
    session.add(Setting(key="engine", value={"min_gap_s": 2.0, "rules": ["R1", "R2"]}))
    session.commit()
    session.expire_all()
    assert session.get(Setting, "engine").value == {"min_gap_s": 2.0, "rules": ["R1", "R2"]}
