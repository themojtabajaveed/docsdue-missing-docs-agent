"""The staff API (M2): staff authentication by verified JWT, tenant-scoped data access through row-level security."""
import pathlib, sys
_SRC = pathlib.Path(__file__).resolve().parents[1]
if str(_SRC) not in sys.path: sys.path.insert(0, str(_SRC))
