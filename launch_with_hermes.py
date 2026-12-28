from __future__ import annotations

import os
import subprocess
import sys
from pathlib import Path
from typing import Mapping

ROOT = Path(__file__).resolve().parent
DEFAULT_PROVIDER = "openkodo"
DEFAULT_MODEL = "deepseek-v4.1-flash-1214"


def build_hermes_cli_environment(inherited: Mapping[str, str]) -> dict[str, str]:
    """Select the active Hermes model and leave its OAuth credentials in Hermes."""
    result = dict(inherited)
    result["AI_BACKEND"] = "hermes-cli"
    result.setdefault("HERMES_GM_PROVIDER", DEFAULT_PROVIDER)
    result.setdefault("HERMES_GM_MODEL", DEFAULT_MODEL)
    result.pop("AI_API_KEY", None)
    return result


def main() -> None:
    env = build_hermes_cli_environment(os.environ)
    command = [sys.executable, str(ROOT / "server.py"), *sys.argv[1:]]
    result = subprocess.run(command, env=env, check=False)
    if result.returncode:
        raise SystemExit(result.returncode)


if __name__ == "__main__":
    main()
