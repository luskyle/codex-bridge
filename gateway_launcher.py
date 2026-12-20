#!/usr/bin/env python3
"""Start LiteLLM with the system proxy applied to upstream requests."""

from __future__ import annotations

import os
import sys
from pathlib import Path

import system_proxy


def main(argv: list[str] | None = None) -> int:
    arguments = list(sys.argv[1:] if argv is None else argv)
    system_proxy.clear_managed_environment()
    settings = system_proxy.apply_to_environ()
    if settings:
        print("Gateway upstream requests use the system proxy.", file=sys.stderr, flush=True)
    litellm = Path(sys.executable).absolute().parent / "litellm"
    os.execv(str(litellm), [str(litellm), *arguments])
    return 1


if __name__ == "__main__":
    raise SystemExit(main())
