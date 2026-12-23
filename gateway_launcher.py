#!/usr/bin/env python3
"""Start LiteLLM with the system proxy applied to upstream requests."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import system_proxy

TOKEN_PLAN_ENV = Path.home() / ".config" / "copilot-chatgpt" / "token-plan.env"
TOKEN_PLAN_KEY_ENV = "API_GPT_TOKEN_PLAN"


def load_token_plan_env(path: Path = TOKEN_PLAN_ENV) -> None:
    """Load the Token Plan key so existing service units work without re-running setup."""
    try:
        lines = path.read_text(encoding="utf-8").splitlines()
    except OSError:
        lines = []
    for line in lines:
        entry = line.strip()
        if not entry or entry.startswith("#") or "=" not in entry:
            continue
        name, _, value = entry.partition("=")
        name = name.strip()
        if name == TOKEN_PLAN_KEY_ENV and name not in os.environ:
            os.environ[name] = value.strip().strip("\"'")
    os.environ.setdefault(TOKEN_PLAN_KEY_ENV, "")


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    system_proxy.clear_managed_environment()
    settings = system_proxy.apply_to_environ()
    load_token_plan_env()
    if settings:
        print("Gateway upstream requests use the system proxy.", file=sys.stderr, flush=True)
    litellm = Path(sys.executable).absolute().parent / "litellm"
    os.execv(str(litellm), [str(litellm), *arguments])
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
