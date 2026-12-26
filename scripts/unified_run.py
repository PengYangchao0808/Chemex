"""Compatibility alias for offline host preparation."""
import sys
from chemex.engine.host_cli import main

if __name__ == "__main__":
    raise SystemExit(main(["prep-batch", *sys.argv[1:]]))
