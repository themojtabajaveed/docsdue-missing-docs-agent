"""Throwaway real PostgreSQL cluster for tests: unix socket only (listen_addresses=''), scram-sha-256 for every role except the
bootstrap superuser, which is trusted on this private socket only. Nothing here is used outside tests and `make` targets.
Fails loudly if the PostgreSQL server binaries are missing (no silent skip: a skipped isolation test is not evidence)."""
import glob, os, pathlib, secrets, shutil, subprocess, tempfile, time
import psycopg2
import psycopg2.sql

INSTALL_HINT = "install PostgreSQL 16 server binaries (Debian/Ubuntu: apt-get install postgresql-16) or put initdb/pg_ctl on PATH"
MIN_MAJOR = 16        # the role GRANT ... WITH INHERIT/SET syntax used by provisioning needs 16


class HarnessError(RuntimeError): pass


def find_bin_dir() -> pathlib.Path:
    cands = [pathlib.Path(p).parent for p in filter(None, [shutil.which("initdb")])]
    cands += sorted((pathlib.Path(p) for p in glob.glob("/usr/lib/postgresql/*/bin")), reverse=True)
    for d in cands:
        if (d / "initdb").is_file() and (d / "pg_ctl").is_file() and (d / "postgres").is_file(): return d
    raise HarnessError(f"PostgreSQL server binaries not found: {INSTALL_HINT}")


class Cluster:
    """One cluster = one data directory + one socket directory under a SHORT path (unix socket paths are limited to ~107 bytes)."""

    def __init__(self, base: str | None = None):
        self.bin = find_bin_dir()
        self.root_user = os.geteuid() == 0
        self.base = pathlib.Path(tempfile.mkdtemp(prefix="mdapg-", dir=base or os.environ.get("MDA_PG_TMP") or tempfile.gettempdir()))
        self.data = self.base / "data"
        self.sock = self.base / "s"
        self.port = 54329                       # only names the socket file; nothing listens on TCP
        self.passwords: dict[str, str] = {}     # per-run random role passwords, never written to disk by the harness
        self._started = False

    # -- process control -------------------------------------------------------------------------------------------------
    def _run(self, args, check=True, env=None, **kw):
        cmd = [str(a) for a in args]
        if self.root_user: cmd = ["runuser", "-u", "postgres", "--"] + cmd     # postgres refuses to run as root
        r = subprocess.run(cmd, capture_output=True, text=True, env=env, **kw)
        if check and r.returncode != 0: raise HarnessError(f"{pathlib.Path(str(args[0])).name} failed ({r.returncode}): {r.stderr.strip()[:600]}")
        return r

    def init(self):
        if self.root_user:
            os.chmod(self.base, 0o755)
            self.data.mkdir(); self.sock.mkdir(); os.chmod(self.sock, 0o755)
            shutil.chown(self.data, "postgres", "postgres"); os.chmod(self.data, 0o700)
            shutil.chown(self.sock, "postgres", "postgres")
        else:
            self.data.mkdir(mode=0o700); self.sock.mkdir(mode=0o755)
        self._run([self.bin / "initdb", "-D", self.data, "-U", "postgres", "--auth-local=trust", "--auth-host=reject", "-E", "UTF8", "--locale=C.UTF-8", "-N"])
        # -N (no fsync at initdb) only speeds up the throwaway init; the server below runs with fsync ON so the restart/crash test is honest.
        hba = self.data / "pg_hba.conf"
        text = "local all postgres trust\nlocal all all scram-sha-256\n"
        self._write(hba, text)
        conf = (f"listen_addresses = ''\nunix_socket_directories = '{self.sock}'\nport = {self.port}\npassword_encryption = scram-sha-256\n"
                "fsync = on\nsynchronous_commit = on\nlog_statement = 'none'\nlog_connections = off\nshared_buffers = 32MB\nmax_connections = 60\n")
        self._append(self.data / "postgresql.conf", conf)
        return self

    def _write(self, path, text):
        pathlib.Path(path).write_text(text)
        if self.root_user: shutil.chown(path, "postgres", "postgres")

    def _append(self, path, text):
        with open(path, "a") as f: f.write(text)

    def start(self):
        self._run([self.bin / "pg_ctl", "-D", self.data, "-l", self.data / "server.log", "-w", "-t", "60", "start"])
        self._started = True
        self.wait_ready()
        major = int(self.admin_scalar("show server_version_num")) // 10000
        if major < MIN_MAJOR: raise HarnessError(f"PostgreSQL {major} found; {MIN_MAJOR}+ is required")
        return self

    def stop(self, mode="fast"):
        if self._started:
            self._run([self.bin / "pg_ctl", "-D", self.data, "-m", mode, "-w", "-t", "60", "stop"], check=False)
            self._started = False

    def restart(self, mode="fast"):
        """mode='immediate' simulates a crash (no shutdown checkpoint); the next start performs WAL recovery."""
        self.stop(mode); return self.start()

    def wait_ready(self, seconds=30):
        end = time.time() + seconds
        while time.time() < end:
            if self._run([self.bin / "pg_isready", "-h", self.sock, "-p", self.port], check=False).returncode == 0: return
            time.sleep(0.2)
        raise HarnessError("PostgreSQL did not become ready: " + (self.data / "server.log").read_text()[-800:])

    def destroy(self):
        self.stop("immediate")
        shutil.rmtree(self.base, ignore_errors=True)

    def __enter__(self): return self.init().start()
    def __exit__(self, *a): self.destroy()

    # -- connections -----------------------------------------------------------------------------------------------------
    def connect(self, dbname="postgres", user="postgres", password=None, **kw):
        return psycopg2.connect(host=str(self.sock), port=self.port, dbname=dbname, user=user, password=password, connect_timeout=10, **kw)

    def admin_scalar(self, sql):
        c = self.connect(); c.autocommit = True
        try:
            with c.cursor() as cur: cur.execute(sql); return cur.fetchone()[0]
        finally: c.close()

    def create_database(self, name) -> str:
        c = self.connect(); c.autocommit = True
        try:
            with c.cursor() as cur:
                cur.execute(psycopg2.sql.SQL("CREATE DATABASE {} TEMPLATE template0 ENCODING 'UTF8' LC_COLLATE 'C.UTF-8' LC_CTYPE 'C.UTF-8'").format(psycopg2.sql.Identifier(name)))
        finally: c.close()
        return name

    def new_passwords(self):
        self.passwords = {k: secrets.token_urlsafe(32) for k in ("mda_authenticator", "mda_service")}      # mda_owner stays NOLOGIN: the administrator connection uses SET ROLE
        return self.passwords

    def env_for(self, dbname, role="mda_authenticator") -> dict:
        """The environment a runtime process would receive. The password is the per-run random one."""
        return {"MDA_DB_HOST": str(self.sock), "MDA_DB_PORT": str(self.port), "MDA_DB_NAME": dbname, "MDA_DB_USER": role,
                "MDA_DB_PASSWORD": self.passwords[role], "MDA_DB_SSLMODE": "disable"}
