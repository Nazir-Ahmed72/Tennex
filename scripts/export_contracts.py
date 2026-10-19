"""Regenerate contracts/json/ from the contract definitions in backend/app/contracts/.

Usage (from the repository root):
    .venv\\Scripts\\python scripts\\export_contracts.py
"""

import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.contracts.export import write_contract_files  # noqa: E402

if __name__ == "__main__":
    for path in write_contract_files(REPO_ROOT / "contracts" / "json"):
        print(f"wrote {path.relative_to(REPO_ROOT)}")
