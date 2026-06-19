#!/usr/bin/env python3
from __future__ import annotations

import argparse
import os
import subprocess
import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))

from utilities.env_loader import load_env
from utilities.questrade_auth import refresh_questrade_session
from utilities.questrade_state import load_questrade_state, persist_questrade_state


def parse_args() -> argparse.Namespace:
    ap = argparse.ArgumentParser(
        description="Refresh Questrade token, persist rotated refresh token, then run a downstream command."
    )
    ap.add_argument(
        "--print-session",
        action="store_true",
        help="Print refreshed session metadata and exit without running a command.",
    )
    ap.add_argument(
        "command",
        nargs=argparse.REMAINDER,
        help="Command to run after '--'. Example: -- python3 market_data/scripts/foo.py",
    )
    return ap.parse_args()


def main() -> int:
    args = parse_args()
    load_env()
    load_questrade_state()
    session = refresh_questrade_session(persist_rotated_token=True)
    expires_at = session.expires_at_utc.replace(microsecond=0).isoformat()

    persist_questrade_state(
        {
            "QT_REFRESH_TOKEN": session.refresh_token,
            "QT_API_SERVER": session.api_server.rstrip("/"),
            "QT_ACCESS_TOKEN": session.access_token,
            "QT_ACCESS_TOKEN_EXPIRES_AT_UTC": expires_at,
        }
    )

    if args.print_session:
        print(f"api_server={session.api_server.rstrip('/')}")
        print(f"access_token_len={len(session.access_token)}")
        print(f"refresh_token_rotated=1")
        print(f"expires_in={session.expires_in}")
        print(f"expires_at_utc={expires_at}")
        return 0

    cmd = list(args.command)
    if cmd and cmd[0] == "--":
        cmd = cmd[1:]
    if not cmd:
        raise SystemExit("No downstream command provided. Use '-- <command ...>' or --print-session.")

    env = os.environ.copy()
    env["QT_API_SERVER"] = session.api_server.rstrip("/")
    env["QT_ACCESS_TOKEN"] = session.access_token
    env["QT_ACCESS_TOKEN_EXPIRES_AT_UTC"] = expires_at
    env["QT_REFRESH_TOKEN"] = session.refresh_token

    print(
        "[questrade] auth ok "
        f"api_server={env['QT_API_SERVER']} "
        f"expires_at_utc={expires_at}"
    )
    return subprocess.run(cmd, env=env, cwd=str(ROOT)).returncode


if __name__ == "__main__":
    raise SystemExit(main())
