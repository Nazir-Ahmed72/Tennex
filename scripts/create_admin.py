"""Create the first administrator account (SRS FR22.14).

Usage (from the repository root):
    .venv\\Scripts\\python scripts\\create_admin.py --email admin@example.com --username admin --full-name "Admin"

The password is asked twice and never echoed. For automation it can come from the
TENNEX_ADMIN_PASSWORD environment variable instead (never pass it on the command line, where it
would end up in the shell history). The database is migrated to the latest version first.
"""

from __future__ import annotations

import argparse
import getpass
import os
import sys
from pathlib import Path

REPO_ROOT = Path(__file__).resolve().parents[1]
sys.path.insert(0, str(REPO_ROOT / "backend"))

from app.accounts import AccountError, create_first_admin  # noqa: E402
from app.config import get_settings  # noqa: E402
from app.db.migrate import upgrade_to_head  # noqa: E402
from app.db.session import get_session_factory  # noqa: E402

PASSWORD_ENV = "TENNEX_ADMIN_PASSWORD"


def _read_password() -> str:
    from_env = os.environ.get(PASSWORD_ENV)
    if from_env:
        return from_env
    first = getpass.getpass("Password (8+ characters, letters and digits): ")
    if getpass.getpass("Repeat password: ") != first:
        raise AccountError("The two passwords do not match")
    return first


def main(argv: list[str] | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    parser.add_argument("--email", required=True)
    parser.add_argument("--username", required=True)
    parser.add_argument("--full-name", required=True)
    args = parser.parse_args(argv)

    upgrade_to_head(get_settings().database_url)
    try:
        with get_session_factory()() as db:
            admin = create_first_admin(db, args.email, args.username, args.full_name, _read_password())
    except AccountError as exc:
        print(f"Not created: {exc}", file=sys.stderr)
        return 1
    print(f"Administrator created: id {admin.id}, username {admin.username}. Sign in at the web app.")
    return 0


if __name__ == "__main__":
    sys.exit(main())
