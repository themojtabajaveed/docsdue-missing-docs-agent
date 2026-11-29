"""Runtime settings, read once from the environment. Secrets are never printed: repr() and error messages name variables, not values."""
import dataclasses, os, pathlib


class ConfigError(RuntimeError): pass


def _req(env, name):
    v = env.get(name, "")
    if not v: raise ConfigError(f"required environment variable {name} is not set")
    return v


def _base_url(env) -> str | None:
    u = (env.get("MDA_PUBLIC_BASE_URL") or "").rstrip("/")
    if u and not u.startswith("https://"): raise ConfigError("MDA_PUBLIC_BASE_URL must be an https:// URL")
    return u or None


def _quarantine(env) -> str:
    q, s = pathlib.Path(_req(env, "MDA_QUARANTINE_DIR")).resolve(), pathlib.Path(_req(env, "MDA_STORE_DIR")).resolve()
    if q == s or q in s.parents or s in q.parents: raise ConfigError("MDA_QUARANTINE_DIR and MDA_STORE_DIR must be separate directories, neither inside the other")
    return str(q)


@dataclasses.dataclass(frozen=True)
class Settings:
    db_host: str
    db_port: int
    db_name: str
    db_user: str
    db_password: str = dataclasses.field(repr=False)
    db_sslmode: str
    jwt_issuer: str
    jwt_audience: str
    jwks_file: str | None
    jwks_url: str | None
    store_dir: str
    quarantine_dir: str | None = None
    max_upload_bytes: int = 20 * 1024 * 1024
    pool_max: int = 10
    public_base_url: str | None = None          # e.g. https://upload.example; used to show staff the full link once (the path alone otherwise)
    link_cookie_secure: bool = True             # the access-code session cookie is Secure unless a local test server runs over plain http

    @classmethod
    def from_env(cls, env=os.environ) -> "Settings":
        host = _req(env, "MDA_DB_HOST")
        user = env.get("MDA_DB_USER", "mda_authenticator")
        if user != "mda_authenticator":
            raise ConfigError("MDA_DB_USER must be mda_authenticator: the API never connects as an owner, superuser or service role")
        sslmode = env.get("MDA_DB_SSLMODE", "verify-full")
        if not host.startswith("/") and sslmode not in ("verify-full", "verify-ca"):
            raise ConfigError("MDA_DB_SSLMODE must be verify-full or verify-ca for a TCP database connection")
        jf, ju = env.get("MDA_JWKS_FILE") or None, env.get("MDA_JWKS_URL") or None
        if bool(jf) == bool(ju): raise ConfigError("set exactly one of MDA_JWKS_FILE or MDA_JWKS_URL")
        if ju and not ju.startswith("https://"): raise ConfigError("MDA_JWKS_URL must be an https:// URL")
        pw = _req(env, "MDA_DB_PASSWORD")
        if len(pw) < 24: raise ConfigError("MDA_DB_PASSWORD is shorter than 24 characters")
        return cls(db_host=host, db_port=int(env.get("MDA_DB_PORT", "5432")), db_name=_req(env, "MDA_DB_NAME"), db_user=user, db_password=pw,
                   db_sslmode=sslmode, jwt_issuer=_req(env, "MDA_JWT_ISSUER"), jwt_audience=_req(env, "MDA_JWT_AUDIENCE"), jwks_file=jf, jwks_url=ju,
                   store_dir=str(pathlib.Path(_req(env, "MDA_STORE_DIR"))), quarantine_dir=_quarantine(env),
                   max_upload_bytes=int(env.get("MDA_MAX_UPLOAD_BYTES", 20 * 1024 * 1024)), pool_max=int(env.get("MDA_POOL_MAX", "10")),
                   public_base_url=_base_url(env), link_cookie_secure=env.get("MDA_LINK_COOKIE_INSECURE", "") != "1")
