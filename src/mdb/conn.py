"""Connection settings from the environment. Secrets are read from variables only and are never echoed in errors or repr()."""
import os
import psycopg2


class ConfigError(RuntimeError): pass


def _req(env, name):
    v = env.get(name, "")
    if not v: raise ConfigError(f"required environment variable {name} is not set")
    return v


def admin_connection_from_env(env=os.environ):
    """Superuser/administrator connection used by provisioning and the migration runner. MDA_ADMIN_USER / MDA_ADMIN_PASSWORD (password optional on a trusted socket)."""
    host, name = _req(env, "MDA_DB_HOST"), _req(env, "MDA_DB_NAME")
    kw = dict(host=host, port=int(env.get("MDA_DB_PORT", "5432")), dbname=name, user=_req(env, "MDA_ADMIN_USER"),
              password=env.get("MDA_ADMIN_PASSWORD") or None, connect_timeout=10)
    if not host.startswith("/"): kw["sslmode"] = env.get("MDA_DB_SSLMODE", "verify-full")
    return psycopg2.connect(**kw), name


def service_connection_from_env(env=os.environ):
    """Login as the internal service role (operator tools and workers). MDA_DB_HOST / MDA_DB_NAME / MDA_SERVICE_PASSWORD; the host must be set, never defaulted."""
    host, name, pw = _req(env, "MDA_DB_HOST"), _req(env, "MDA_DB_NAME"), _req(env, "MDA_SERVICE_PASSWORD")
    kw = dict(host=host, port=int(env.get("MDA_DB_PORT", "5432")), dbname=name, user="mda_service", password=pw, connect_timeout=10)
    if not host.startswith("/"): kw["sslmode"] = env.get("MDA_DB_SSLMODE", "verify-full")
    return psycopg2.connect(**kw)
