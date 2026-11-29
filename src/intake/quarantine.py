"""The API's only handle on the quarantine. It can deposit a received file and withdraw one whose database row did not commit; it cannot read.
Only the intake worker opens quarantined bytes, and only to scan them and hand them to the sandbox (tests/test_static_guards.py enforces both)."""
import uuid
from mdb.store import ObjectStore


class QuarantineWriter:
    __slots__ = ("_put", "_delete")

    def __init__(self, store: ObjectStore):
        object.__setattr__(self, "_put", store.put); object.__setattr__(self, "_delete", store.delete)

    def __setattr__(self, *a): raise AttributeError("QuarantineWriter is read-only")

    def put(self, tenant_id: uuid.UUID, upload_id: uuid.UUID, data: bytes) -> str: return self._put(tenant_id, upload_id, data)

    def delete(self, tenant_id: uuid.UUID, upload_id: uuid.UUID) -> None: self._delete(tenant_id, upload_id)
