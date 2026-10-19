"""Shared data contracts between modules (see contracts/README.md for the human-readable spec).

Every module reads and writes data only through these definitions:
  court      - court coordinate system and fixed court geometry
  tracks     - per-frame Parquet tracks (frames, ball, court, players)
  events     - match events and gatekeeper rejections (JSON)
  game_state - scoring state (JSON)
  messages   - WebSocket message envelope
  manifest   - per-match processing manifest with chunk checkpoints
"""


class ContractError(ValueError):
    """Raised when data does not follow a contract. The message lists every problem found."""
