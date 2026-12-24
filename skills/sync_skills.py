"""Synchronize the three maintained workflows and archive retired ones."""
from pathlib import Path
import sys
sys.dont_write_bytecode = True

sys.path.insert(0, str(Path(__file__).resolve().parents[2]))
from chemex.scripts.sync_skills import main

if __name__ == "__main__":
    raise SystemExit(main())
