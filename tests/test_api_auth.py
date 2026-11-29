"""Token verification, MFA, session expiry/revocation and configuration. Part of: make test-isolation"""
import base64, datetime as dt, json, time, uuid
import httpx, jwt, pytest
import mda_support as M
from api.auth import AuthError, HttpJwks, StaticJwks, TokenVerifier, MAX_LIFETIME_SECONDS
from api.config import ConfigError, Settings
from mdb import seed, session as S, users as U
from test_isolation import TA, TB, A_CLIENT

UTC = dt.timezone.utc
SUB = seed.user_id("alder", "reviewer")
verifier = lambda: TokenVerifier(StaticJwks(M.KEYS.jwks()), M.ISS, M.AUD)


def reason(token):
    with pytest.raises(AuthError) as ei: verifier().verify(token)
    return ei.value.reason


# ------------------------------------------------------------------------------------------------ verifier
def test_valid_tokens_verify_for_both_algorithms():
    for alg, kid in (("RS256", "rsa1"), ("ES256", "ec1")):
        p = verifier().verify(M.KEYS.mint(SUB, alg=alg, kid=kid))
        assert p.user_id == SUB and p.mfa is True and p.expires_at > p.issued_at


def test_mfa_is_recognised_only_from_the_amr_claim():
    assert verifier().verify(M.KEYS.mint(SUB, mfa=False)).mfa is False
    assert verifier().verify(M.KEYS.mint(SUB, extra={"amr": "mfa"})).mfa is False            # a string is not a list
    assert verifier().verify(M.KEYS.mint(SUB, extra={"amr": ["otp"]})).mfa is False          # only the literal 'mfa' counts
    assert verifier().verify(M.KEYS.mint(SUB, extra={"mfa": True}, mfa=False)).mfa is False   # a custom claim is not amr


@pytest.mark.parametrize("kw,expect", [
    (dict(iss="https://evil.example/"), "bad_issuer"), (dict(aud="someone-else"), "bad_audience"),
    (dict(iat=dt.datetime.now(UTC) - dt.timedelta(hours=2), ttl=60), "expired"),
    (dict(ttl=MAX_LIFETIME_SECONDS + 60), "lifetime_not_allowed"), (dict(ttl=-5), "lifetime_not_allowed"),
    (dict(drop=("exp",)), "invalid:MissingRequiredClaimError"), (dict(drop=("iat",)), "invalid:MissingRequiredClaimError"),
    (dict(drop=("aud",)), "invalid:MissingRequiredClaimError"), (dict(drop=("iss",)), "invalid:MissingRequiredClaimError"), (dict(drop=("sub",)), "invalid:MissingRequiredClaimError"),
    (dict(iat=dt.datetime.now(UTC) + dt.timedelta(hours=1)), "invalid:ImmatureSignatureError"),
    (dict(kid="nope"), "unknown_kid"), (dict(key=M.KEYS.other), "invalid:InvalidSignatureError"),
])
def test_bad_tokens_are_rejected(kw, expect):
    assert reason(M.KEYS.mint(SUB, **kw)) == expect


def test_a_token_without_a_usable_kid_is_refused_before_any_key_lookup():
    assert reason(M.KEYS.mint(SUB, kid="")) == "kid_missing"
    now = int(dt.datetime.now(UTC).timestamp()) - 1
    claims = {"iss": M.ISS, "aud": M.AUD, "sub": str(SUB), "iat": now, "exp": now + 600}
    assert reason(jwt.encode(claims, M.KEYS.rsa, algorithm="RS256")) == "kid_missing"                          # no kid header at all


def test_sub_must_be_a_canonical_uuid():
    assert reason(M.KEYS.mint("not-a-uuid")) == "sub_not_uuid"
    assert reason(M.KEYS.mint(str(SUB).upper())) == "sub_not_canonical_uuid"
    assert reason(M.KEYS.mint(str(SUB).replace("-", ""))) == "sub_not_canonical_uuid"


def test_algorithm_confusion_and_none_are_refused():
    now = int(dt.datetime.now(UTC).timestamp())
    claims = {"iss": M.ISS, "aud": M.AUD, "sub": str(SUB), "iat": now - 1, "exp": now + 600}
    pub_pem = M.KEYS.rsa.public_key().public_bytes(__import__("cryptography").hazmat.primitives.serialization.Encoding.PEM, __import__("cryptography").hazmat.primitives.serialization.PublicFormat.SubjectPublicKeyInfo)
    # HS256 signed with the RSA public key as the shared secret (classic confusion attack)
    b64 = lambda b: base64.urlsafe_b64encode(b).rstrip(b"=").decode()
    h = b64(json.dumps({"alg": "HS256", "kid": "rsa1", "typ": "JWT"}).encode()); p = b64(json.dumps(claims).encode())
    import hashlib, hmac
    sig = b64(hmac.new(pub_pem, f"{h}.{p}".encode(), hashlib.sha256).digest())
    assert reason(f"{h}.{p}.{sig}") == "alg_not_allowed"
    none = f"{b64(json.dumps({'alg': 'none', 'kid': 'rsa1'}).encode())}.{p}."
    assert reason(none) == "alg_not_allowed"
    assert reason(M.KEYS.mint(SUB, alg="ES256", kid="rsa1")) == "key_type_mismatch"        # kid points at an RSA key but the token claims ES256
    assert reason(M.KEYS.mint(SUB, alg="RS256", kid="ec1")) == "key_type_mismatch"


def test_tampered_payload_and_garbage_are_rejected():
    t = M.KEYS.mint(SUB)
    h, p, s = t.split(".")
    forged = json.loads(base64.urlsafe_b64decode(p + "=="))
    forged["sub"] = str(seed.user_id("brindle", "admin"))
    p2 = base64.urlsafe_b64encode(json.dumps(forged).encode()).rstrip(b"=").decode()
    assert reason(f"{h}.{p2}.{s}") == "invalid:InvalidSignatureError"
    for junk in ("", "x", "a.b", "a.b.c", "Bearer " + t, t + "x" * 9000, None, 123, b"bytes"):
        with pytest.raises(AuthError): verifier().verify(junk)


def test_jwks_with_private_material_or_no_keys_is_refused():
    jwks = M.KEYS.jwks()
    with pytest.raises(AuthError, match="private_key"): StaticJwks({"keys": [{**jwks["keys"][0], "d": "AAAA"}]})
    with pytest.raises(AuthError, match="jwks_empty"): StaticJwks({"keys": []})
    with pytest.raises(AuthError, match="kid"): StaticJwks({"keys": [{k: v for k, v in jwks["keys"][0].items() if k != "kid"}]})
    with pytest.raises(AuthError): TokenVerifier(StaticJwks(jwks), "", M.AUD)


# ------------------------------------------------------------------------------------------------ remote JWKS
def _http(handler, clock):
    return HttpJwks("https://idp.example.test/jwks", httpx.Client(transport=httpx.MockTransport(handler)), ttl=300, min_refresh=30, clock=clock)


def test_http_jwks_caches_rotates_and_fails_closed():
    t = [0.0]; calls = []; state = {"jwks": M.KEYS.jwks(), "fail": False}
    def handler(req):
        calls.append(1)
        if state["fail"]: return httpx.Response(500)
        return httpx.Response(200, json=state["jwks"])
    j = _http(handler, lambda: t[0]); v = TokenVerifier(j, M.ISS, M.AUD)
    assert v.verify(M.KEYS.mint(SUB)).user_id == SUB and len(calls) == 1
    v.verify(M.KEYS.mint(SUB)); assert len(calls) == 1, "cached"
    # an unknown kid triggers at most one refetch per min_refresh window
    for _ in range(3):
        with pytest.raises(AuthError, match="unknown_kid"): v.verify(M.KEYS.mint(SUB, kid="rotated"))
    assert len(calls) == 1, "refetch is rate limited inside the window"
    t[0] = 100.0
    with pytest.raises(AuthError, match="unknown_kid"): v.verify(M.KEYS.mint(SUB, kid="rotated"))
    assert len(calls) == 2
    # key rotation: the new key appears at the provider
    new = M.Keys(); state["jwks"] = {"keys": [{**new.jwks()["keys"][0], "kid": "rotated"}]}; t[0] = 200.0
    assert v.verify(new.mint(SUB, kid="rotated")).user_id == SUB
    # provider outage after the cache expires: the cached keys keep working for the bounded grace period only, then it fails closed
    state["fail"] = True; t[0] = 1000.0                                  # cache is 800 s old (ttl 300): stale but inside the 3600 s grace
    assert v.verify(new.mint(SUB, kid="rotated")).user_id == SUB
    with pytest.raises(AuthError, match="unknown_kid"): v.verify(M.KEYS.mint(SUB, kid="rsa1"))      # a stale set never answers for a key it does not hold
    t[0] = 200.0 + 300 + 3600 + 1                                          # beyond ttl + grace
    with pytest.raises(AuthError, match="jwks_fetch_failed"): v.verify(new.mint(SUB, kid="rotated"))


def test_http_jwks_refresh_runs_outside_the_lock_and_cached_keys_keep_serving():
    import threading
    t = [0.0]; gate, started = threading.Event(), threading.Event(); state = {"block": False}
    def handler(req):
        if state["block"]: started.set(); gate.wait(10)
        return httpx.Response(200, json=M.KEYS.jwks())
    j = _http(handler, lambda: t[0]); v = TokenVerifier(j, M.ISS, M.AUD)
    v.verify(M.KEYS.mint(SUB))
    t[0] = 400.0; state["block"] = True                                   # cache is now stale: the next caller starts a (hanging) refresh
    first = threading.Thread(target=lambda: v.verify(M.KEYS.mint(SUB))); first.start()
    assert started.wait(5), "refresh did not start"
    done = []
    second = threading.Thread(target=lambda: done.append(v.verify(M.KEYS.mint(SUB)).user_id)); second.start()
    second.join(3)
    assert done == [SUB], "a request was blocked behind another request's slow JWKS fetch"
    gate.set(); first.join(5)


def test_http_jwks_failed_refreshes_are_spaced_not_hammered():
    t = [0.0]; calls = []; state = {"fail": False}
    def handler(req):
        calls.append(1)
        return httpx.Response(500 if state["fail"] else 200, json=M.KEYS.jwks())
    j = _http(handler, lambda: t[0]); v = TokenVerifier(j, M.ISS, M.AUD)
    v.verify(M.KEYS.mint(SUB)); state["fail"] = True; t[0] = 400.0
    for _ in range(5): v.verify(M.KEYS.mint(SUB))                          # stale-but-in-grace: served from cache
    assert len(calls) == 2, "only one retry inside the min_refresh window"
    t[0] = 440.0; v.verify(M.KEYS.mint(SUB)); assert len(calls) == 3


def test_http_jwks_cold_start_with_the_provider_down_is_a_503():
    j = _http(lambda req: httpx.Response(500), lambda: 0.0)
    with pytest.raises(AuthError, match="jwks_fetch_failed"): TokenVerifier(j, M.ISS, M.AUD).verify(M.KEYS.mint(SUB))


def test_jwks_refuses_weak_rsa_and_non_p256_keys():
    from cryptography.hazmat.primitives.asymmetric import ec, rsa
    weak = rsa.generate_private_key(public_exponent=65537, key_size=1024).public_key().public_numbers()
    with pytest.raises(AuthError, match="rsa_key_too_small"):
        StaticJwks({"keys": [{"kty": "RSA", "kid": "weak", "n": M._b64(weak.n), "e": M._b64(weak.e)}]})
    p384 = ec.generate_private_key(ec.SECP384R1()).public_key().public_numbers()
    with pytest.raises(AuthError, match="ec_curve_not_p256"):
        StaticJwks({"keys": [{"kty": "EC", "kid": "p384", "crv": "P-384", "x": M._b64(p384.x, 48), "y": M._b64(p384.y, 48)}]})
    with pytest.raises(AuthError, match="unparseable"): StaticJwks({"keys": [{"kty": "RSA", "kid": "junk", "n": "!!", "e": "AQAB"}]})
    StaticJwks(M.KEYS.jwks())                                                # the 2048-bit RSA + P-256 test keys still load


def test_http_jwks_must_be_https():
    with pytest.raises(AuthError, match="https"): HttpJwks("http://idp.example.test/jwks", httpx.Client())


def test_jwks_outage_is_a_503_not_an_open_door(env):
    j = _http(lambda req: httpx.Response(503), lambda: 0.0)
    from api.db import Database
    from mdb.store import LocalObjectStore
    from fastapi.testclient import TestClient
    db = Database(env.settings()); env._dbs.append(db)
    app = M.create_app(env.settings(), TokenVerifier(j, M.ISS, M.AUD), db, LocalObjectStore(env.store_dir), M.QuarantineWriter(env.quarantine()))
    r = TestClient(app, raise_server_exceptions=False).get("/v1/me", headers=M.bearer(SUB))
    assert r.status_code == 503 and r.json() == {"error": "unavailable"}


# ------------------------------------------------------------------------------------------------ API behaviour
def test_unauthenticated_and_invalid_tokens_get_a_uniform_401(env):
    api = env.client()
    bodies = set()
    for h in ({}, {"Authorization": "Bearer junk"}, M.bearer(SUB, iss="https://evil.example/"), M.bearer(SUB, aud="x"), M.bearer(SUB, ttl=-10), M.bearer(SUB, kid="nope")):
        r = api.get("/v1/me", headers=h)
        assert r.status_code == 401 and r.headers["www-authenticate"] == "Bearer"
        bodies.add(r.text)
    assert bodies == {'{"error":"unauthorized"}'}, "the response must not reveal WHY a token failed"


def test_admin_without_mfa_is_refused_everywhere_and_other_roles_are_not(env):
    api = env.client(); adm = seed.user_id("alder", "admin")
    no_mfa = M.bearer(adm, mfa=False)
    for url in (f"/v1/tenants/{TA}/clients", f"/v1/tenants/{TA}/members", f"/v1/tenants/{TA}/audit"):
        r = api.get(url, headers=no_mfa)
        assert r.status_code == 403 and r.json() == {"error": "mfa_required"}, url
    assert api.get(f"/v1/tenants/{TA}/members", headers=M.bearer(adm, mfa=True)).status_code == 200
    assert api.get(f"/v1/tenants/{TA}/clients", headers=M.bearer(seed.user_id("alder", "reviewer"), mfa=False)).status_code == 200
    me = api.get("/v1/me", headers=no_mfa).json()
    assert me["mfa"] is False and me["memberships"][0]["mfa_required"] is True


def test_revocation_takes_effect_on_the_next_request_with_the_same_valid_token(env):
    api = env.client(); adm, ro = M.bearer(seed.user_id("alder", "admin")), M.bearer(seed.user_id("alder", "readonly"))
    assert api.get(f"/v1/tenants/{TA}/clients", headers=ro).status_code == 200
    members = api.get(f"/v1/tenants/{TA}/members", headers=adm).json()["items"]
    mid = next(m["membership_id"] for m in members if m["display_name"].startswith("Readonly"))
    assert api.post(f"/v1/tenants/{TA}/members/{mid}/revoke", headers=adm).status_code == 200
    assert api.get(f"/v1/tenants/{TA}/clients", headers=ro).status_code == 404, "the token is still valid but the membership is not"
    assert api.post(f"/v1/tenants/{TA}/members/{mid}/revoke", headers=adm).status_code == 404, "revoking twice is not a success"


def test_session_revocation_watermark_and_disabled_user_return_401(env):
    api = env.client(); sub = seed.user_id("alder", "reviewer")
    old = M.bearer(sub, iat=dt.datetime.now(UTC) - dt.timedelta(minutes=30))
    assert api.get("/v1/me", headers=old).status_code == 200
    svc = env.conn("mda_service")
    try:
        with S.transaction(svc, "mda_service", S.Identity(S.SYSTEM_PRINCIPAL), switch_role=False) as cur:
            cur.execute("UPDATE mda.users SET tokens_valid_after = now() WHERE id = %s", (str(sub),))
        assert api.get("/v1/me", headers=old).status_code == 401, "sessions issued before the watermark are dead"
        assert api.get("/v1/me", headers=M.bearer(sub, iat=dt.datetime.now(UTC) + dt.timedelta(seconds=2))).status_code == 200, "a new login works"
        with S.transaction(svc, "mda_service", S.Identity(S.SYSTEM_PRINCIPAL), switch_role=False) as cur:
            cur.execute("UPDATE mda.users SET disabled_at = now() WHERE id = %s", (str(sub),))
        assert api.get("/v1/me", headers=M.bearer(sub, iat=dt.datetime.now(UTC) + dt.timedelta(seconds=2))).status_code == 401
    finally: svc.close()


def test_operator_cli_disables_enables_and_revokes_sessions_end_to_end(env, monkeypatch, capsys):
    api = env.client(); sub = seed.user_id("alder", "reviewer"); other = seed.user_id("alder", "readonly")
    def cli(*args):
        monkeypatch.setenv("MDA_DB_HOST", str(env.cluster.sock)); monkeypatch.setenv("MDA_DB_PORT", str(env.cluster.port))
        monkeypatch.setenv("MDA_DB_NAME", env.dbname); monkeypatch.setenv("MDA_SERVICE_PASSWORD", env.cluster.passwords["mda_service"])
        rc = U.main(list(args)); return rc, capsys.readouterr()
    before = M.bearer(sub, iat=dt.datetime.now(UTC) - dt.timedelta(minutes=5))
    assert api.get("/v1/me", headers=before).status_code == 200
    # revoke-sessions: the same still-valid token stops working at once; another user is untouched; a later login works
    rc, out = cli("revoke-sessions", "--user", str(sub)); assert rc == 0 and "tokens_valid_after" in out.out
    assert api.get("/v1/me", headers=before).status_code == 401
    assert api.get("/v1/me", headers=M.bearer(other)).status_code == 200
    fresh = M.bearer(sub, iat=dt.datetime.now(UTC) + dt.timedelta(seconds=3)); assert api.get("/v1/me", headers=fresh).status_code == 200
    # disable: even a brand-new token is refused, and nothing in the database changes for the other user
    time.sleep(1.5)                                                                        # token issue times have whole-second precision: get clearly past the revoke-sessions watermark
    pre_disable = M.bearer(sub, iat=dt.datetime.now(UTC))                                  # valid right now, issued before the disable, so it must never work again
    assert api.get("/v1/me", headers=pre_disable).status_code == 200
    rc, out = cli("disable", "--user", str(sub)); assert rc == 0
    assert api.get("/v1/me", headers=fresh).status_code == 401
    assert api.get("/v1/me", headers=M.bearer(other)).status_code == 200
    # enable: old tokens do NOT come back (disable raised the watermark); a new login does
    rc, _ = cli("enable", "--user", str(sub)); assert rc == 0
    assert api.get("/v1/me", headers=pre_disable).status_code == 401, "re-enabling must not resurrect tokens from before the disable"
    assert api.get("/v1/me", headers=M.bearer(sub, iat=dt.datetime.now(UTC) + dt.timedelta(seconds=3))).status_code == 200
    # every action is in the audit trail, signed by the system principal (the human operator is not recorded: R29)
    adm = env.admin()
    try:
        adm.autocommit = True; c = adm.cursor()
        c.execute("SELECT count(*) FROM mda.audit_events WHERE entity_id = %s AND actor_id = %s AND action = 'users.update'", (str(sub), str(S.SYSTEM_PRINCIPAL)))
        assert c.fetchone()[0] >= 3
    finally: adm.close()


def test_operator_cli_refuses_bad_targets_and_missing_configuration(env, monkeypatch, capsys):
    monkeypatch.setenv("MDA_DB_HOST", str(env.cluster.sock)); monkeypatch.setenv("MDA_DB_PORT", str(env.cluster.port))
    monkeypatch.setenv("MDA_DB_NAME", env.dbname); monkeypatch.setenv("MDA_SERVICE_PASSWORD", env.cluster.passwords["mda_service"])
    for bad in ("not-a-uuid", str(uuid.uuid4()).upper(), str(S.SYSTEM_PRINCIPAL)):
        assert U.main(["disable", "--user", bad]) == 2, bad
    assert U.main(["disable", "--user", str(uuid.uuid4())]) == 1, "an unknown id is a loud failure, not a silent success"
    assert "no staff user" in capsys.readouterr().err
    monkeypatch.delenv("MDA_SERVICE_PASSWORD")
    assert U.main(["disable", "--user", str(seed.user_id("alder", "reviewer"))]) == 2
    assert "MDA_SERVICE_PASSWORD" in capsys.readouterr().err


def test_unknown_user_with_a_valid_token_is_unauthorized(env):
    r = env.client().get("/v1/me", headers=M.bearer(uuid.uuid4()))
    assert r.status_code == 401


def test_token_cannot_choose_the_tenant(env):
    """Tenant comes only from the URL and is checked against membership; claims, headers and query strings cannot widen access."""
    api = env.client(); h = M.bearer(seed.user_id("alder", "reviewer"), extra={"tenant_id": str(TB), "tid": str(TB), "role": "admin"})
    h["X-Tenant-Id"] = str(TB)
    assert api.get(f"/v1/tenants/{TB}/clients?tenant_id={TB}", headers=h).status_code == 404
    assert api.get(f"/v1/tenants/{TA}/members", headers=h).status_code == 403, "a 'role': 'admin' claim grants nothing"


# ------------------------------------------------------------------------------------------------ configuration
GOOD = {"MDA_DB_HOST": "db.internal", "MDA_DB_NAME": "mda", "MDA_DB_PASSWORD": "p" * 30, "MDA_JWT_ISSUER": M.ISS, "MDA_JWT_AUDIENCE": M.AUD, "MDA_JWKS_URL": "https://idp.example.test/jwks", "MDA_STORE_DIR": "/var/lib/mda", "MDA_QUARANTINE_DIR": "/var/lib/mda-quarantine"}


def test_settings_validate_and_never_print_secrets():
    s = Settings.from_env(GOOD)
    assert s.db_user == "mda_authenticator" and s.db_sslmode == "verify-full"
    assert GOOD["MDA_DB_PASSWORD"] not in repr(s) and GOOD["MDA_DB_PASSWORD"] not in str(s)


@pytest.mark.parametrize("change,msg", [
    ({"MDA_DB_PASSWORD": "short"}, "shorter than 24"), ({"MDA_DB_PASSWORD": ""}, "MDA_DB_PASSWORD is not set"), ({"MDA_DB_HOST": ""}, "MDA_DB_HOST"),
    ({"MDA_DB_SSLMODE": "disable"}, "verify-full"), ({"MDA_DB_SSLMODE": "require"}, "verify-full"), ({"MDA_DB_USER": "postgres"}, "mda_authenticator"),
    ({"MDA_JWKS_URL": "http://idp/jwks"}, "https"), ({"MDA_JWKS_FILE": "/k.json"}, "exactly one"), ({"MDA_JWKS_URL": ""}, "exactly one"),
    ({"MDA_JWT_ISSUER": ""}, "MDA_JWT_ISSUER"), ({"MDA_JWT_AUDIENCE": ""}, "MDA_JWT_AUDIENCE"), ({"MDA_STORE_DIR": ""}, "MDA_STORE_DIR"),
    ({"MDA_QUARANTINE_DIR": ""}, "MDA_QUARANTINE_DIR"), ({"MDA_QUARANTINE_DIR": "/var/lib/mda"}, "separate"), ({"MDA_QUARANTINE_DIR": "/var/lib/mda/q"}, "separate"),
])
def test_bad_settings_fail_at_startup_with_the_variable_name(change, msg):
    with pytest.raises(ConfigError, match=msg): Settings.from_env({**GOOD, **change})
    for v in change.values():
        pass
