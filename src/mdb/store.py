"""Private object storage behind a small interface. Keys are built HERE from (tenant_id, object_id) - callers never pass a path or key -
so a request cannot name another tenant's object. LocalObjectStore keeps files under one private directory (0700 dirs, 0600 files, no symlinks anywhere on the path).
It is the development/pilot-rehearsal backend; a private cloud bucket implementing the same interface replaces it once hosting is decided (ADR-007).
NOTE: authorization is decided by the database row (RLS) BEFORE the store is touched; the store's own tenant check is a second, independent barrier."""
import os, pathlib, stat, uuid
from typing import Protocol


class StoreError(RuntimeError): pass
class ObjectNotFound(StoreError): pass


def object_key(tenant_id: uuid.UUID, object_id: uuid.UUID) -> str:
    if not isinstance(tenant_id, uuid.UUID) or not isinstance(object_id, uuid.UUID): raise StoreError("tenant_id and object_id must be UUIDs")
    return f"{tenant_id}/{object_id}"


class ObjectStore(Protocol):
    def put(self, tenant_id: uuid.UUID, object_id: uuid.UUID, data: bytes) -> str: ...
    def get(self, tenant_id: uuid.UUID, object_id: uuid.UUID) -> bytes: ...
    def delete(self, tenant_id: uuid.UUID, object_id: uuid.UUID) -> None: ...


_DIR_FLAGS = os.O_RDONLY | os.O_DIRECTORY | os.O_NOFOLLOW | os.O_CLOEXEC
MAX_OBJECT_BYTES = 64 * 1024 * 1024        # hard ceiling for one read; the API enforces its own (smaller) upload limit


class LocalObjectStore:
    """Every path component is opened with O_NOFOLLOW relative to its parent's file descriptor, so a symlink ANYWHERE on the way (any ancestor of the
    root, the tenant directory, the object file) is refused at the moment of use. There is no 'check, then open' gap to race, and files are read from
    the descriptor that was fstat-ed, never re-opened by name."""
    def __init__(self, root):
        root = pathlib.Path(os.path.abspath(root))                         # absolute but NOT symlink-resolved: we want to see the links
        self._parts = root.parts[1:]
        if not self._parts: raise StoreError("object store root must not be the filesystem root")
        try: fd = self._open_root()
        except FileNotFoundError:
            os.makedirs(root, mode=0o700, exist_ok=True)
            fd = self._open_root()                                          # re-walk: nothing on the path may be a link
        try:
            st = os.fstat(fd)
            if st.st_uid != os.geteuid(): raise StoreError("object store root is not owned by the service user")
            os.fchmod(fd, 0o700)
            self._root_id = (st.st_dev, st.st_ino)
        finally: os.close(fd)
        self.root = root

    def _open_root(self) -> int:
        """Walk from '/' one component at a time with O_NOFOLLOW. Raises StoreError on a symlink or a non-directory."""
        fd = os.open("/", _DIR_FLAGS)
        try:
            for part in self._parts:
                nxt = os.open(part, _DIR_FLAGS, dir_fd=fd)
                os.close(fd); fd = nxt
            return fd
        except OSError as e:
            os.close(fd)
            if isinstance(e, FileNotFoundError): raise
            raise StoreError("object store root path contains a symlink or a non-directory") from e

    def _root_fd(self) -> int:
        try: fd = self._open_root()
        except FileNotFoundError: raise StoreError("object store root is missing") from None
        st = os.fstat(fd)
        if getattr(self, "_root_id", None) not in (None, (st.st_dev, st.st_ino)):
            os.close(fd); raise StoreError("object store root was replaced after startup")
        return fd

    def _tenant_fd(self, root_fd, tenant_id, create=False) -> int:
        name = str(tenant_id)
        if create:
            try: os.mkdir(name, 0o700, dir_fd=root_fd)
            except FileExistsError: pass
        try: return os.open(name, _DIR_FLAGS, dir_fd=root_fd)
        except FileNotFoundError: raise ObjectNotFound(name)
        except OSError as e: raise StoreError("tenant directory is not a plain directory inside the store") from e

    def put(self, tenant_id, object_id, data: bytes) -> str:
        key = object_key(tenant_id, object_id)                              # validates both are real UUID objects: no strings, no path fragments
        if not isinstance(data, (bytes, bytearray)): raise StoreError("data must be bytes")
        if len(data) > MAX_OBJECT_BYTES: raise StoreError("object too large")
        root_fd = self._root_fd()
        try:
            t_fd = self._tenant_fd(root_fd, tenant_id, create=True)
            try:
                tmp = f".tmp-{uuid.uuid4().hex}"
                fd = os.open(tmp, os.O_WRONLY | os.O_CREAT | os.O_EXCL | os.O_NOFOLLOW | os.O_CLOEXEC, 0o600, dir_fd=t_fd)
                try:
                    with os.fdopen(fd, "wb") as f:
                        f.write(data); f.flush(); os.fsync(f.fileno())
                    try: os.link(tmp, str(object_id), src_dir_fd=t_fd, dst_dir_fd=t_fd, follow_symlinks=False)      # atomic create-if-absent: never overwrites
                    except FileExistsError: raise StoreError("object already exists; objects are write-once") from None
                    os.fsync(t_fd)
                finally:
                    try: os.unlink(tmp, dir_fd=t_fd)
                    except FileNotFoundError: pass
            finally: os.close(t_fd)
        finally: os.close(root_fd)
        return key

    def get(self, tenant_id, object_id) -> bytes:
        key = object_key(tenant_id, object_id)
        root_fd = self._root_fd()
        try:
            t_fd = self._tenant_fd(root_fd, tenant_id)
            try:
                try: fd = os.open(str(object_id), os.O_RDONLY | os.O_NOFOLLOW | os.O_NONBLOCK | os.O_CLOEXEC, dir_fd=t_fd)    # NONBLOCK: a FIFO cannot hang us
                except FileNotFoundError: raise ObjectNotFound(key) from None
                except OSError: raise ObjectNotFound(key) from None                                                          # ELOOP = the name is a symlink
                try:
                    st = os.fstat(fd)
                    if not stat.S_ISREG(st.st_mode) or st.st_nlink != 1: raise ObjectNotFound(key)                            # regular, single-link files only
                    if st.st_size > MAX_OBJECT_BYTES: raise StoreError("stored object exceeds the size ceiling")
                    with os.fdopen(fd, "rb", closefd=False) as f: data = f.read(st.st_size + 1)
                    if len(data) != st.st_size: raise StoreError("stored object changed while being read")
                    return data
                finally: os.close(fd)
            finally: os.close(t_fd)
        finally: os.close(root_fd)

    def delete(self, tenant_id, object_id) -> None:
        object_key(tenant_id, object_id)
        root_fd = self._root_fd()
        try:
            try: t_fd = self._tenant_fd(root_fd, tenant_id)
            except ObjectNotFound: return
            try:
                try: os.unlink(str(object_id), dir_fd=t_fd)
                except FileNotFoundError: pass
            finally: os.close(t_fd)
        finally: os.close(root_fd)
