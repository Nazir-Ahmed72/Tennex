"""Generate the machine-readable contract files in contracts/json/.

Run scripts/export_contracts.py after changing any contract; a test fails if
the committed files are out of date, so the spec can never drift from the code.
"""

from __future__ import annotations

import json
from pathlib import Path

from app.contracts.events import Event, GateRejection
from app.contracts.game_state import GameState
from app.contracts.manifest import RunManifest
from app.contracts.messages import WsMessage
from app.contracts.tracks import describe_tracks

JSON_MODELS = {
    "event.schema.json": Event,
    "gate_rejection.schema.json": GateRejection,
    "game_state.schema.json": GameState,
    "ws_message.schema.json": WsMessage,
    "run_manifest.schema.json": RunManifest,
}


def build_contract_files() -> dict[str, str]:
    """File name -> file content (JSON text with a trailing newline)."""
    files = {name: model.model_json_schema() for name, model in JSON_MODELS.items()}
    files["tracks.json"] = describe_tracks()
    return {name: json.dumps(content, indent=2, sort_keys=True) + "\n" for name, content in files.items()}


def write_contract_files(out_dir: Path) -> list[Path]:
    out_dir.mkdir(parents=True, exist_ok=True)
    written = []
    for name, text in build_contract_files().items():
        path = out_dir / name
        path.write_text(text, encoding="utf-8", newline="\n")
        written.append(path)
    return written
