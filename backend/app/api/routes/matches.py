"""Match endpoints (SRS Module 9; SEC-1, FR22.7, FR22.8).

Phase 2 provides the single-match read that exercises the ownership rule; upload, list, delete,
events, game states and video streaming are added in Phase 3. Every endpoint that takes a
match id must use OwnedMatch.
"""

from __future__ import annotations

from fastapi import APIRouter

from app.api.deps import OwnedMatch
from app.api.schemas import MatchOut
from app.db.models import Match

router = APIRouter(prefix="/api/matches", tags=["matches"])


@router.get("/{match_id}", response_model=MatchOut)
def get_match(match: OwnedMatch) -> Match:
    """FR22.7: the owner or an administrator gets the match; anyone else gets 404 (FR22.8)."""
    return match
