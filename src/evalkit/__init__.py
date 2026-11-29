"""Evaluation kit (M1): manifests, input pre-flight, strict output schema, failure-accounted metrics, runner.
Nothing here calls a model unless the caller passes a provider; the offline paths need no network and no keys."""
import pathlib, sys
SRC = pathlib.Path(__file__).resolve().parents[1]
ROOT = SRC.parent
for _p in (SRC, SRC / "extract"):
    if str(_p) not in sys.path: sys.path.insert(0, str(_p))
