"""Compatibility import for chemex.workbench.workbench_note."""
import sys
from .workbench import workbench_note as _impl
if __name__ == "__main__":
    raise SystemExit(_impl.main())
sys.modules[__name__] = _impl
