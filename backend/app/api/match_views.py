"""Match lists as the screens show them: the stored match plus a few looked-up fields.

Shared by My Matches / All Matches (FR5), the Tournaments screen (FR13) and Publish (FR15), so
every list shows the same queue position, tournament name and owner the same way.
"""

from __future__ import annotations

from collections.abc import Iterable

from sqlalchemy import Select, case, or_, select
from sqlalchemy.orm import Session

from app.api.schemas import MatchOut
from app.db.models import Job, JobStatus, Match, MatchRound, Tournament, User

# FR13.3: a tournament's matches are listed by round, from the first round to the final.
ROUND_ORDER = [MatchRound.R32, MatchRound.R16, MatchRound.QUARTER_FINAL, MatchRound.SEMI_FINAL,
               MatchRound.FINAL, MatchRound.OTHER]


def round_sort_key():
    """SQL expression ordering rounds as ROUND_ORDER; matches without a round come last."""
    return case({r.value: i for i, r in enumerate(ROUND_ORDER)}, value=Match.round, else_=len(ROUND_ORDER))


def search(stmt: Select[tuple[Match]], q: str | None) -> Select[tuple[Match]]:
    """FR3.2, FR5.2, FR13.4: case-insensitive, any part of the title or either player's name."""
    if not q or not q.strip():
        return stmt
    pattern = f"%{q.strip()}%"
    return stmt.where(or_(Match.title.ilike(pattern), Match.player1_name.ilike(pattern),
                          Match.player2_name.ilike(pattern)))


def queue_positions(db: Session) -> dict[int, int]:
    """FR6.8: match id -> place in the processing queue (1 = next), first in, first out (FR17.1)."""
    rows = db.execute(select(Job.match_id).where(Job.status == JobStatus.QUEUED.value)
                      .order_by(Job.created_at, Job.id)).scalars()
    return {match_id: i for i, match_id in enumerate(dict.fromkeys(rows), start=1)}


def to_match_out(db: Session, matches: Iterable[Match], *, with_owner: bool = False) -> list[MatchOut]:
    matches = list(matches)
    tournament_ids = {m.tournament_id for m in matches if m.tournament_id is not None}
    names = dict(db.execute(select(Tournament.id, Tournament.name).where(Tournament.id.in_(tournament_ids))).all()) \
        if tournament_ids else {}
    owners: dict[int, str] = {}
    if with_owner:
        owner_ids = {m.owner_id for m in matches if m.owner_id is not None}
        if owner_ids:
            owners = dict(db.execute(select(User.id, User.username).where(User.id.in_(owner_ids))).all())
    positions = queue_positions(db)
    return [
        MatchOut.model_validate(m).model_copy(update={
            "tournament_name": names.get(m.tournament_id),
            "owner_username": owners.get(m.owner_id),
            "queue_position": positions.get(m.id),
        })
        for m in matches
    ]
