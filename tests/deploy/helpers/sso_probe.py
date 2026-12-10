"""HTTP client probe for the TLS + Keycloak SSO tests.

Not imported by pytest: helpers/auth.py copies this file (and the steps) onto the DinD target
and runs it in a throwaway prefect container (which ships httpx and cryptography), attached to
the host network with --add-host entries pointing every public host name at the published 80/443
ports. That container plays the part of a browser / API client. It takes the path of a JSON
document of steps on argv[1] (the steps hold passwords, so never the document itself) and prints
one JSON document of results, so the assertions live host-side in pytest.

Step kinds:
  {"kind": "request", "method": "GET", "url": ..., "headers": {}, "auth": [user, pw],
   "bearer": token, "json": body, "data": form, "session": "name"}
      one request, redirects NOT followed. With "session" it reuses (and updates) the cookie
      jar of a previous login step.
  {"kind": "login", "session": "name", "url": ..., "username": ..., "password": ...}
      browser login: follow redirects from url to the Keycloak login form, submit it, follow
      the redirects back through /oauth2/callback; keeps the cookie jar under "session".
  {"kind": "token", "url": token_endpoint, "client_id": ..., "client_secret": ...}
      client_credentials grant, returns the access token.
  {"kind": "admin", "base": keycloak_url, "user": ..., "password": ..., "realm": ...,
   "method": ..., "path": ..., "json": body}
      Keycloak admin REST call authenticated as the master realm admin.
  {"kind": "cert", "host": name, "port": 443}
      the leaf certificate served for that SNI name: sha256, subject, issuer, SANs.
"""

import hashlib
import html
import json
import re
import socket
import ssl
import sys

import httpx
from cryptography import x509

VERIFY = False  # set from config; a CA file path or False


def _client(cookies=None):
    return httpx.Client(verify=VERIFY, follow_redirects=False, timeout=30, cookies=cookies)


def _summarise(resp):
    body = resp.text
    out = {
        "status": resp.status_code,
        "location": resp.headers.get("location"),
        "headers": dict(resp.headers),
        "body": body[:40000],
    }
    try:
        out["json"] = resp.json()
    except ValueError:
        pass
    return out


def do_request(step, sessions):
    jar = sessions.get(step.get("session"))
    with _client(cookies=jar) as c:
        headers = dict(step.get("headers") or {})
        if step.get("bearer"):
            headers["Authorization"] = f"Bearer {step['bearer']}"
        auth = tuple(step["auth"]) if step.get("auth") else None
        resp = c.request(step.get("method", "GET"), step["url"], headers=headers, auth=auth,
                         json=step.get("json"), data=step.get("data"))
        if step.get("session"):
            sessions[step["session"]] = c.cookies
        return _summarise(resp)


def do_login(step, sessions):
    hops = []
    with _client() as c:
        resp = c.get(step["url"])
        # follow redirects to the Keycloak login form
        while resp.is_redirect:
            hops.append(str(resp.url))
            resp = c.get(resp.url.join(resp.headers["location"]))
        hops.append(str(resp.url))
        m = re.search(r'<form[^>]*id="kc-form-login"[^>]*action="([^"]+)"', resp.text)
        if not m:
            return {"ok": False, "error": "no keycloak login form", "hops": hops,
                    "final": _summarise(resp)}
        action = html.unescape(m.group(1))
        resp = c.post(resp.url.join(action), data={"username": step["username"], "password": step["password"],
                                    "credentialId": ""})
        # follow redirects back through /oauth2/callback to the app
        while resp.is_redirect:
            hops.append(str(resp.url))
            resp = c.get(resp.url.join(resp.headers["location"]))
        hops.append(str(resp.url))
        sessions[step["session"]] = c.cookies
        return {"ok": True, "hops": hops, "cookies": sorted(c.cookies.keys()),
                "final": _summarise(resp)}


def do_token(step, sessions):
    with _client() as c:
        resp = c.post(step["url"], data={"grant_type": "client_credentials",
                                         "client_id": step["client_id"],
                                         "client_secret": step["client_secret"]})
        out = _summarise(resp)
        out["access_token"] = out.get("json", {}).get("access_token")
        return out


def do_admin(step, sessions):
    with _client() as c:
        tok = c.post(f"{step['base']}/realms/master/protocol/openid-connect/token",
                     data={"grant_type": "password", "client_id": "admin-cli",
                           "username": step["user"], "password": step["password"]})
        tok.raise_for_status()
        headers = {"Authorization": f"Bearer {tok.json()['access_token']}"}
        resp = c.request(step.get("method", "GET"),
                         f"{step['base']}/admin/realms/{step['realm']}{step['path']}",
                         headers=headers, json=step.get("json"))
        return _summarise(resp)


def do_cert(step, sessions):
    ctx = ssl.create_default_context()
    ctx.check_hostname = False
    ctx.verify_mode = ssl.CERT_NONE
    with socket.create_connection((step["host"], step.get("port", 443)), timeout=15) as sock:
        with ctx.wrap_socket(sock, server_hostname=step["host"]) as tls:
            der = tls.getpeercert(binary_form=True)
    cert = x509.load_der_x509_certificate(der)
    try:
        sans = cert.extensions.get_extension_for_class(x509.SubjectAlternativeName).value
        dns = sans.get_values_for_type(x509.DNSName)
    except x509.ExtensionNotFound:
        dns = []
    return {"sha256": hashlib.sha256(der).hexdigest(), "subject": cert.subject.rfc4514_string(),
            "issuer": cert.issuer.rfc4514_string(), "dns_names": dns}


KINDS = {"request": do_request, "login": do_login, "token": do_token, "admin": do_admin,
         "cert": do_cert}


def main():
    global VERIFY
    with open(sys.argv[1]) as fh:
        config = json.load(fh)
    VERIFY = config.get("verify", False)
    sessions, results = {}, []
    for step in config["steps"]:
        try:
            results.append(KINDS[step["kind"]](step, sessions))
        except Exception as e:  # report, don't abort: later steps may still be informative
            results.append({"error": f"{type(e).__name__}: {e}"})
    print("SSO_PROBE_RESULT=" + json.dumps(results))


if __name__ == "__main__":
    main()
