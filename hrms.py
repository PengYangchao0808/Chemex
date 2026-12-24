"""Compatibility import for chemex.tools.hrms."""
import sys
from .tools import hrms as _impl
if __name__ == "__main__":
    raise SystemExit(_impl._main())
sys.modules[__name__] = _impl
