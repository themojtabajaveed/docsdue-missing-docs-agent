"""A private clamd for the tests: its own config and unix socket in a temp directory, the system signature database (installed and refreshed by
scripts/setup_clamav.sh). Missing clamd or signatures is a FAILURE of the scanner tests, never a skip: a skipped scanner test is not evidence."""
import pathlib, shutil, socket, subprocess, tempfile, time

DB_DIR = "/var/lib/clamav"


class Clamd:
    def __init__(self):
        exe = shutil.which("clamd") or ("/usr/sbin/clamd" if pathlib.Path("/usr/sbin/clamd").exists() else None)
        if not exe: raise RuntimeError("clamd is not installed: run scripts/setup_clamav.sh")
        if not any(pathlib.Path(DB_DIR).glob("daily.c[vl]d")): raise RuntimeError(f"no ClamAV signatures in {DB_DIR}: run scripts/setup_clamav.sh")
        self.dir = pathlib.Path(tempfile.mkdtemp(prefix="mdaclam-"))
        self.socket = str(self.dir / "clamd.sock")
        (self.dir / "clamd.conf").write_text(f"LocalSocket {self.socket}\nDatabaseDirectory {DB_DIR}\nForeground yes\nStreamMaxLength 25M\nLogFile {self.dir}/clamd.log\n")
        self.proc = subprocess.Popen([exe, "-c", str(self.dir / "clamd.conf")], stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
        deadline = time.monotonic() + 180
        while time.monotonic() < deadline:
            if self.proc.poll() is not None: raise RuntimeError(f"clamd exited with {self.proc.returncode}: {(self.dir / 'clamd.log').read_text()[-500:] if (self.dir / 'clamd.log').exists() else ''}")
            if self.ping(): return
            time.sleep(0.5)
        self.stop(); raise RuntimeError("clamd did not become ready within 180 s")

    def ping(self) -> bool:
        s = socket.socket(socket.AF_UNIX)
        try: s.settimeout(2); s.connect(self.socket); s.sendall(b"zPING\0"); return s.recv(16).startswith(b"PONG")
        except OSError: return False
        finally: s.close()

    def stop(self):
        if self.proc.poll() is None:
            self.proc.terminate()
            try: self.proc.wait(20)
            except subprocess.TimeoutExpired: self.proc.kill()
        shutil.rmtree(self.dir, ignore_errors=True)
