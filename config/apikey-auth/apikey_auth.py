"""Traefik forwardAuth service: Keycloak client credentials as an API key.

Programmatic clients authenticate with the client id and secret of a Keycloak confidential
client that has a service account, sent as HTTP Basic auth (this is exactly what Prefect sends
when PREFECT_API_AUTH_STRING="client_id:client_secret" is set). The credentials are exchanged
with Keycloak using the client_credentials grant, so Keycloak stays the single source of
identities: disabling the client or rotating its secret revokes the key (after at most
CACHE_SECONDS).

On success it answers 200 with the same identity headers oauth2-proxy returns for browser
sessions, which Traefik copies onto the request it forwards to the app:

    X-Auth-Request-User                 user id (Keycloak `sub`)
    X-Auth-Request-Preferred-Username   e.g. service-account-my-ci-client
    X-Auth-Request-Email                (empty for service accounts)
    X-Auth-Request-Groups               e.g. role:prefect-user,role:default-roles-platform

Authorization: the forwardAuth address may carry `?allowed_roles=a,b` - the caller must hold
at least one of them (realm roles, or `client:role` for client roles) or gets a 403.

This service is optional: start.sh only deploys it (docker-compose.apikey.yml) when
APIKEY_AUTH_ENABLED is true, so with API keys off it is not running at all.

Stdlib only so it runs on a stock python image with no build step.
"""

import base64
import binascii
import hashlib
import json
import logging
import os
import threading
import time
import urllib.error
import urllib.parse
import urllib.request
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer

KEYCLOAK_URL = os.environ.get("KEYCLOAK_INTERNAL_URL", "http://keycloak:8080").rstrip("/")
REALM = os.environ["KEYCLOAK_REALM"]
TOKEN_URL = f"{KEYCLOAK_URL}/realms/{urllib.parse.quote(REALM)}/protocol/openid-connect/token"
CACHE_SECONDS = int(os.environ.get("APIKEY_CACHE_SECONDS", "60"))
NEGATIVE_CACHE_SECONDS = int(os.environ.get("APIKEY_NEGATIVE_CACHE_SECONDS", "10"))
LISTEN_PORT = int(os.environ.get("APIKEY_LISTEN_PORT", "8080"))

log = logging.getLogger("apikey-auth")

# sha256(Authorization header) -> (expires_at, status, identity-or-None)
_cache = {}
_cache_lock = threading.Lock()
# entries kept at most, so many distinct (wrong) credentials cannot use up the memory
CACHE_MAX_ENTRIES = 10000


def _store(cache_key, entry, now):
    """Cache an entry (under _cache_lock): drop expired ones first, then the oldest when full."""
    for k in [k for k, v in _cache.items() if v[0] <= now]:
        del _cache[k]
    if len(_cache) >= CACHE_MAX_ENTRIES:
        # failures first (oldest first), so many wrong credentials cannot push out valid ones
        for k in [k for k, v in _cache.items() if v[2] is None]:
            if len(_cache) < CACHE_MAX_ENTRIES:
                break
            del _cache[k]
    while len(_cache) >= CACHE_MAX_ENTRIES:
        del _cache[next(iter(_cache))]
    _cache[cache_key] = entry


class AuthFailed(Exception):
    def __init__(self, status, reason):
        super().__init__(reason)
        self.status = status
        self.reason = reason


def _jwt_claims(token):
    """Decode the JWT payload. No signature check is needed: the token came straight back from
    Keycloak's token endpoint over the internal network in exchange for the client secret."""
    payload = token.split(".")[1]
    payload += "=" * (-len(payload) % 4)
    return json.loads(base64.urlsafe_b64decode(payload))


def _roles(claims):
    roles = list(claims.get("realm_access", {}).get("roles", []))
    for client, access in claims.get("resource_access", {}).items():
        roles += [f"{client}:{r}" for r in access.get("roles", [])]
    return roles


def _parse_basic(header):
    scheme, _, value = (header or "").partition(" ")
    if scheme.lower() != "basic" or not value:
        raise AuthFailed(401, "missing Basic credentials")
    try:
        decoded = base64.b64decode(value.strip(), validate=True).decode("utf-8")
    except (binascii.Error, UnicodeDecodeError):
        raise AuthFailed(401, "malformed Basic credentials")
    client_id, sep, secret = decoded.partition(":")
    if not sep or not client_id or not secret:
        raise AuthFailed(401, "malformed Basic credentials")
    return client_id, secret


def _exchange(client_id, secret):
    body = urllib.parse.urlencode(
        {"grant_type": "client_credentials", "client_id": client_id, "client_secret": secret}
    ).encode()
    req = urllib.request.Request(TOKEN_URL, data=body, method="POST")
    try:
        with urllib.request.urlopen(req, timeout=10) as resp:
            token = json.load(resp)
    except urllib.error.HTTPError as e:
        if e.code in (400, 401):
            raise AuthFailed(401, f"keycloak rejected client {client_id!r}")
        raise
    claims = _jwt_claims(token["access_token"])
    return {
        "user": claims.get("sub", ""),
        "preferred_username": claims.get("preferred_username", ""),
        "email": claims.get("email", ""),
        "roles": _roles(claims),
        "expires_at": min(claims.get("exp", 0), time.time() + CACHE_SECONDS),
    }


def authenticate(header):
    """Return the identity for an Authorization header, consulting the cache first."""
    cache_key = hashlib.sha256(header.encode()).hexdigest()
    now = time.time()
    with _cache_lock:
        cached = _cache.get(cache_key)
        if cached and cached[0] > now:
            if cached[2] is None:
                raise AuthFailed(cached[1], "cached failure")
            return cached[2]

    client_id, secret = _parse_basic(header)
    try:
        identity = _exchange(client_id, secret)
    except AuthFailed as e:
        with _cache_lock:
            _store(cache_key, (now + NEGATIVE_CACHE_SECONDS, e.status, None), now)
        raise
    with _cache_lock:
        _store(cache_key, (identity["expires_at"], 200, identity), now)
    return identity


class Handler(BaseHTTPRequestHandler):
    server_version = "apikey-auth"

    def _respond(self, status, headers=None):
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        if status == 401:
            self.send_header("WWW-Authenticate", 'Basic realm="api"')
        self.send_header("Content-Length", "0")
        self.end_headers()

    def do_GET(self):
        if self.path == "/health":
            return self._respond(200)
        query = urllib.parse.parse_qs(urllib.parse.urlparse(self.path).query)
        allowed = {r for v in query.get("allowed_roles", []) for r in v.split(",") if r}
        try:
            identity = authenticate(self.headers.get("Authorization", ""))
        except AuthFailed as e:
            log.info("denied %s %s: %s", self.headers.get("X-Forwarded-Host"), self.headers.get("X-Forwarded-Uri"), e.reason)
            assert e.status >= 300 and e.status < 600
            return self._respond(e.status)
        except Exception:
            log.exception("error talking to keycloak")
            return self._respond(503)

        if allowed and not allowed.intersection(identity["roles"]):
            log.info("forbidden %s: lacks roles %s", identity["preferred_username"], sorted(allowed))
            return self._respond(403)

        self._respond(
            200,
            {
                "X-Auth-Request-User": identity["user"],
                "X-Auth-Request-Preferred-Username": identity["preferred_username"],
                "X-Auth-Request-Email": identity["email"],
                "X-Auth-Request-Groups": ",".join(f"role:{r}" for r in identity["roles"]),
            },
        )

    # forwardAuth always uses GET, but answer HEAD for manual curl -I checks
    do_HEAD = do_GET

    def log_message(self, format, *args):  # noqa: A002 - name must match the base class
        log.debug(format, *args)


if __name__ == "__main__":
    logging.basicConfig(level=os.environ.get("LOG_LEVEL", "INFO"), format="%(asctime)s %(levelname)s %(message)s")
    log.info("apikey-auth listening on :%d, keycloak token endpoint %s", LISTEN_PORT, TOKEN_URL)
    ThreadingHTTPServer(("0.0.0.0", LISTEN_PORT), Handler).serve_forever()
