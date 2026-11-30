"""Standalone Flask app exposing the prompt store to Orrery over MCP (read-only).

Deliberately separate from web_ui.py, which has an unauthenticated API.
Config is read from the environment on every request.
"""
import base64
import hashlib
import hmac
import json
import logging
import os
import sys
import time

from flask import Flask, Response, jsonify, request

from .mcp_core import dispatch
from .prompts import PromptManager

logger = logging.getLogger(__name__)

SKEW = 30
MAX_BODY = 256 * 1024

app = Flask(__name__)
app.config["MAX_CONTENT_LENGTH"] = MAX_BODY

_warned_allowlist = False


def _seg(s: str) -> bytes:
    return base64.urlsafe_b64decode(s + "=" * (-len(s) % 4))


def verify_token(token: str, secret: str, app_id: str, issuer: str):
    """Return the claims of a valid Orrery service token, else None. HS256 only."""
    try:
        h, b, s = token.split(".")
        if json.loads(_seg(h)).get("alg") != "HS256":
            return None
        good = hmac.new(secret.encode(), f"{h}.{b}".encode(), hashlib.sha256).digest()
        if not hmac.compare_digest(good, _seg(s)):
            return None
        c, now = json.loads(_seg(b)), time.time()
        aud = c["aud"] if isinstance(c["aud"], list) else [c["aud"]]
        num = lambda v: isinstance(v, (int, float)) and not isinstance(v, bool)
        if c["iss"] != issuer or app_id not in aud or "purpose" in c:
            return None
        if not (num(c["exp"]) and num(c["iat"])) or c["exp"] + SKEW < now or c["iat"] - SKEW > now:
            return None
        if not isinstance(c["sub"], str) or not c["sub"]:
            return None
        return c
    except Exception:
        return None


def _fail(status: int, message: str):
    return jsonify({"error": message}), status


def _bearer() -> str:
    h = request.headers.get("Authorization", "")
    return h[7:] if h.startswith("Bearer ") else ""


def _app_id() -> str:
    return os.environ.get("ORRERY_APP_ID", "promptmgr")


@app.get("/.well-known/orrery-app.json")
def manifest():
    base = os.environ.get("PUBLIC_BASE_URL", "").rstrip("/")
    if not base:
        return _fail(503, "PUBLIC_BASE_URL is not set")
    return jsonify({
        "manifestVersion": 1,
        "id": _app_id(),
        "name": "Prompt Manager",
        "baseUrl": base,
        "description": "The owner's saved prompt templates.",
        "goodFor": "Search and render the owner's saved prompt templates",
        "mcp": {"url": base + "/mcp"},
        "auth": "orrery-jwt",
        "capabilities": ["table"],
        "deepLinks": {},
        "permission": "read",
    })


def _authorize():
    """Return an error response, or None when the caller may proceed."""
    global _warned_allowlist
    token = _bearer()
    if os.environ.get("ORRERY_AUTH") == "apikey":
        key = os.environ.get("PM_API_KEY", "")
        if len(key) < 24:
            return _fail(503, "PM_API_KEY is not set or too short")
        if not hmac.compare_digest(token.encode(), key.encode()):
            return _fail(401, "Unauthorized")
        return None
    secret = os.environ.get("ORRERY_APP_SECRET", "")
    if not secret:
        return _fail(503, "ORRERY_APP_SECRET is not set")
    claims = verify_token(token, secret, _app_id(), os.environ.get("ORRERY_ISSUER", "orrery"))
    if claims is None:
        return _fail(401, "Unauthorized")
    allowed = {e.strip().lower() for e in os.environ.get("ALLOWED_EMAILS", "").split(",") if e.strip()}
    if not allowed:
        if not _warned_allowlist:
            _warned_allowlist = True
            print("orrery_app: ALLOWED_EMAILS is not set; denying everyone. Set it to a comma list of emails.",
                  file=sys.stderr)
        return _fail(403, "Forbidden")
    if claims["sub"].lower() not in allowed:
        return _fail(403, "Forbidden")
    return None


@app.post("/mcp")
def mcp():
    denied = _authorize()
    if denied:
        return denied
    if not request.is_json:
        return _fail(415, "JSON only")
    try:
        msg = json.loads(request.get_data())
    except ValueError:
        return jsonify({"jsonrpc": "2.0", "id": None, "error": {"code": -32700, "message": "Parse error"}}), 400
    out = dispatch(msg, PromptManager())  # fresh load: CLI edits show up without a restart
    if out is None:
        return Response(status=202)
    return jsonify(out)
