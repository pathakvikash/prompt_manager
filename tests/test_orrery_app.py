import base64
import hashlib
import hmac
import json
import secrets
import time

import pytest

from prompt_manager.orrery_app import app

APP_ID = "promptmgr"
BODY = {"jsonrpc": "2.0", "id": 1, "method": "tools/list"}


def b64(b: bytes) -> str:
    return base64.urlsafe_b64encode(b).rstrip(b"=").decode()


def make_token(secret, alg="HS256", **over):
    now = int(time.time())
    claims = {"iss": "orrery", "aud": APP_ID, "sub": "Me@Example.com", "iat": now, "exp": now + 60, "jti": "x"}
    claims.update(over)
    claims = {k: v for k, v in claims.items() if v is not None}
    h, b = b64(json.dumps({"alg": alg, "typ": "JWT"}).encode()), b64(json.dumps(claims).encode())
    sig = b"" if alg == "none" else hmac.new(secret.encode(), f"{h}.{b}".encode(), hashlib.sha256).digest()
    return f"{h}.{b}.{b64(sig)}"


@pytest.fixture
def env(tmp_path, monkeypatch):
    sec = secrets.token_hex(16)
    monkeypatch.setenv("PROMPT_MANAGER_FILE", str(tmp_path / "p.json"))
    monkeypatch.setenv("ORRERY_APP_SECRET", sec)
    monkeypatch.setenv("ALLOWED_EMAILS", "other@example.com, me@example.com")
    monkeypatch.setenv("PUBLIC_BASE_URL", "http://localhost:5055/")
    for k in ("ORRERY_APP_ID", "ORRERY_ISSUER", "ORRERY_AUTH", "PM_API_KEY"):
        monkeypatch.delenv(k, raising=False)
    return sec


def post(token=None, body=BODY, **kw):
    headers = {"Authorization": f"Bearer {token}"} if token else {}
    return app.test_client().post("/mcp", json=body, headers=headers, **kw)


def test_manifest(env):
    r = app.test_client().get("/.well-known/orrery-app.json")
    m = r.get_json()
    assert m["manifestVersion"] == 1 and m["id"] == APP_ID and m["auth"] == "orrery-jwt"
    assert m["baseUrl"] == "http://localhost:5055" and m["mcp"]["url"] == "http://localhost:5055/mcp"
    assert m["permission"] == "read" and m["capabilities"] == ["table"] and m["deepLinks"] == {}


def test_manifest_503_without_base(env, monkeypatch):
    monkeypatch.delenv("PUBLIC_BASE_URL")
    assert app.test_client().get("/.well-known/orrery-app.json").status_code == 503


def test_token_accepted(env):
    r = post(make_token(env))
    assert r.status_code == 200 and r.get_json()["result"]["tools"]
    assert post(make_token(env, aud=[APP_ID, "z"])).status_code == 200


def test_notification_202(env):
    r = post(make_token(env), body={"jsonrpc": "2.0", "method": "notifications/initialized"})
    assert r.status_code == 202 and r.data == b""


def test_custom_app_id_and_issuer(env, monkeypatch):
    monkeypatch.setenv("ORRERY_APP_ID", "pm2")
    monkeypatch.setenv("ORRERY_ISSUER", "me")
    assert post(make_token(env, aud="pm2", iss="me")).status_code == 200
    assert post(make_token(env)).status_code == 401


@pytest.mark.parametrize("label,kw", [
    ("wrong aud", dict(aud="other")),
    ("wrong iss", dict(iss="evil")),
    ("expired", dict(iat=int(time.time()) - 200, exp=int(time.time()) - 100)),
    ("future iat", dict(iat=int(time.time()) + 200, exp=int(time.time()) + 300)),
    ("purpose claim", dict(purpose="sso")),
    ("no sub", dict(sub=None)),
])
def test_token_rejected_claims(env, label, kw):
    assert post(make_token(env, **kw)).status_code == 401, label


def test_token_rejected_signature_and_alg(env):
    assert post(make_token("wrong-secret")).status_code == 401
    assert post(make_token(env, alg="none")).status_code == 401
    assert post(make_token(env, alg="HS512")).status_code == 401
    assert post("garbage").status_code == 401
    assert post().status_code == 401


def test_email_not_allowed(env):
    assert post(make_token(env, sub="stranger@example.com")).status_code == 403


def test_allowed_emails_unset_denies(env, monkeypatch, capsys):
    monkeypatch.delenv("ALLOWED_EMAILS")
    assert post(make_token(env)).status_code == 403
    assert env not in capsys.readouterr().err


def test_secret_unset_503(env, monkeypatch):
    monkeypatch.delenv("ORRERY_APP_SECRET")
    assert post(make_token(env)).status_code == 503


def test_body_rules(env):
    t = make_token(env)
    c = app.test_client()
    h = {"Authorization": f"Bearer {t}"}
    assert c.post("/mcp", data="x", headers=h, content_type="text/plain").status_code == 415
    assert c.post("/mcp", data="{bad", headers=h, content_type="application/json").status_code == 400
    assert c.post("/mcp", data=b"{" + b" " * (300 * 1024), headers=h, content_type="application/json").status_code == 413


def test_apikey_mode(env, monkeypatch):
    monkeypatch.setenv("ORRERY_AUTH", "apikey")
    assert post("anything").status_code == 503  # key unset
    monkeypatch.setenv("PM_API_KEY", "short")
    assert post("short").status_code == 503
    key = secrets.token_hex(16)
    monkeypatch.setenv("PM_API_KEY", key)
    assert post(key).status_code == 200
    assert post(key + "x").status_code == 401
    assert post().status_code == 401
    assert post(make_token(env)).status_code == 401  # JWTs are not accepted in this mode
