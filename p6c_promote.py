"""Compatibility import for chemex.workbench.p6c_promote."""
import sys
from .workbench import p6c_promote as _impl
if __name__ == "__main__":
    raise SystemExit(_impl.main())
sys.modules[__name__] = _impl
