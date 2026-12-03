"""Tournaments screen for Tournament Organizers (SRS M13; FR13.1-FR13.5; SEC-2).

Tournament functions are for Tournament Organizers only (SEC-2): every other role, including
administrators, gets 403. Tournaments and their matches are private to the organizer who created
them, so another organizer's tournament answers 404, like a missing one (FR22.8).
Uploading into a tournament uses the normal upload endpoint with tournament_id and round (FR6.3,
FR13.5).
"""

from __future__ import annotations

import logging
from typing import Annotated

from fastapi import APIRouter, Depends, Query, status
from sqlalchemy import func, select
from sqlalchemy.exc import IntegrityError

from app.api.deps import DbSession, require_role
from app.api.errors import api_error
from app.api.match_views import round_sort_key, search, to_match_out
from app.api.schemas import MatchOut, TournamentCreate, TournamentListOut, TournamentOut
from app.db.models import Match, MatchRound, MatchStatus, Tournament, User, UserRole

logger = logging.getLogger(__name__)

router = APIRouter(prefix="/api/tournaments", tags=["tournaments"])

OrganizerUser = Annotated[User, Depends(require_role(UserRole.ORGANIZER))]


def _own_tournament(db: DbSession, user: User, tournament_id: int) -> Tournament:
    tournament = db.get(Tournament, tournament_id)
    if tournament is None or tournament.organizer_id != user.id:
        raise api_error(status.HTTP_404_NOT_FOUND, "tournament_not_found", "Tournament not found")
    return tournament


def _with_count(db: DbSession, tournament: Tournament) -> TournamentOut:
    count = db.scalar(select(func.count()).select_from(Match).where(Match.tournament_id == tournament.id))
    return TournamentOut.model_validate(tournament).model_copy(update={"match_count": count or 0})


@router.get("", response_model=TournamentListOut)
def list_tournaments(user: OrganizerUser, db: DbSession) -> TournamentListOut:
    """FR13.1: the organizer's tournaments with their match counts, newest first, and the number of
    their own matches that belong to no tournament ("Other matches")."""
    counts = dict(db.execute(select(Match.tournament_id, func.count()).where(Match.tournament_id.is_not(None))
                             .group_by(Match.tournament_id)).all())
    tournaments = db.scalars(select(Tournament).where(Tournament.organizer_id == user.id)
                             .order_by(Tournament.created_at.desc(), Tournament.id.desc()))
    other = db.scalar(select(func.count()).select_from(Match)
                      .where(Match.owner_id == user.id, Match.tournament_id.is_(None)))
    return TournamentListOut(
        tournaments=[TournamentOut.model_validate(t).model_copy(update={"match_count": counts.get(t.id, 0)})
                     for t in tournaments],
        other_matches=other or 0,
    )


@router.post("", response_model=TournamentOut, status_code=status.HTTP_201_CREATED)
def create_tournament(body: TournamentCreate, user: OrganizerUser, db: DbSession) -> TournamentOut:
    """FR13.2: names are unique per organizer (checked here for a clear message, and by the database)."""
    name = body.name.strip()
    taken = db.scalar(select(Tournament.id).where(Tournament.organizer_id == user.id,
                                                  func.lower(Tournament.name) == name.lower()))
    if taken is not None:
        raise api_error(status.HTTP_409_CONFLICT, "name_taken", "You already have a tournament with this name",
                        field="name")
    tournament = Tournament(organizer_id=user.id, name=name, start_date=body.start_date,
                            end_date=body.end_date, venue=body.venue)
    db.add(tournament)
    try:
        db.commit()
    except IntegrityError:
        db.rollback()
        raise api_error(status.HTTP_409_CONFLICT, "name_taken", "You already have a tournament with this name",
                        field="name") from None
    logger.info("Organizer %s created tournament %s", user.id, tournament.id)
    return _with_count(db, tournament)


def _match_list(db: DbSession, stmt, q: str | None, round_: MatchRound | None,
                status_filter: MatchStatus | None) -> list[MatchOut]:
    if round_ is not None:
        stmt = stmt.where(Match.round == round_.value)
    if status_filter is not None:
        stmt = stmt.where(Match.status == status_filter.value)
    stmt = search(stmt, q).order_by(round_sort_key(), Match.created_at.desc(), Match.id.desc())
    return to_match_out(db, db.scalars(stmt))


# Declared before /{tournament_id} so "other" is not read as a tournament id.
@router.get("/other/matches", response_model=list[MatchOut])
def other_matches(
    user: OrganizerUser, db: DbSession, q: str | None = None,
    status_filter: Annotated[MatchStatus | None, Query(alias="status")] = None,
) -> list[MatchOut]:
    """FR13.1: the organizer's matches that belong to no tournament."""
    stmt = select(Match).where(Match.owner_id == user.id, Match.tournament_id.is_(None))
    return _match_list(db, stmt, q, None, status_filter)


@router.get("/{tournament_id}", response_model=TournamentOut)
def get_tournament(tournament_id: int, user: OrganizerUser, db: DbSession) -> TournamentOut:
    return _with_count(db, _own_tournament(db, user, tournament_id))


@router.get("/{tournament_id}/matches", response_model=list[MatchOut])
def tournament_matches(
    tournament_id: int, user: OrganizerUser, db: DbSession, q: str | None = None,
    round_: Annotated[MatchRound | None, Query(alias="round")] = None,
    status_filter: Annotated[MatchStatus | None, Query(alias="status")] = None,
) -> list[MatchOut]:
    """FR13.3, FR13.4: by round, then newest upload first; search by player, filter by round and status."""
    _own_tournament(db, user, tournament_id)
    stmt = select(Match).where(Match.tournament_id == tournament_id)
    return _match_list(db, stmt, q, round_, status_filter)
