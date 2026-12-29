"""Compatibility entry for earlier developer shortcuts. Users run suibili desk."""

import sys

from suibili.cli import main

if __name__ == "__main__":
    args = sys.argv[1:] or ["sample"]
    args[0] = {"mcp": "demo-mcp", "desk": "inbox"}.get(args[0], args[0])
    sys.argv[1:] = ["desk", *args]
    raise SystemExit(main())
