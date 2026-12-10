"""test_06: HTTPS + Keycloak single sign-on in front of prefect, against the live platform.

Covers both ways in to prefect, with identities that all come from Keycloak:
  * browsers: redirect to the Keycloak login page, session cookie, UI + its API calls
  * programmatic: API key (service-account client id/secret as Basic auth, what
    PREFECT_API_AUTH_STRING sends) and Keycloak bearer access tokens (PREFECT_API_KEY)
plus role based access, the identity headers apps receive (and that clients cannot spoof),
the traefik dashboard, pgAdmin (keycloak is its only sign in), Files (heliopuddle, its own
Keycloak sign in and hp-* roles), the homepage, the platform admin user, the themed login page,
and keycloak keeping its data in postgres.

A traefik/whoami service stands in for "any app deployed on the platform": it uses the shared
`auth-headers-strip` + `sso` / `apikey` middlewares and echoes the headers it receives.
"""

import json
import re
import time
from urllib.parse import unquote

import pytest
from helpers import auth, swarm

pytestmark = pytest.mark.order(6)

WHOAMI_SERVICE = "sso-whoami"
WHOAMI_IMAGE = "traefik/whoami:v1.11.0"
API_CLIENT = "ci-prefect-api"
NOROLE_API_CLIENT = "ci-norole-api"
NOROLE_USER = "norole"
NOROLE_PASSWORD = "norole-password"


@pytest.fixture(scope="module")
def sso(target):
    t, cfg = target.target, target.config
    if not swarm.platform_is_deployed(t, cfg["project"]):
        pytest.fail("platform stack not present - test_01_platform must run before test_06")
    swarm.wait_services_healthy(t, namespace=cfg["project"], timeout=600)
    hosts = auth.Hosts(cfg)
    assert hosts.extra, "deploy/envs/ci/platform.env must set SSO_EXTRA_HOSTS for the whoami app"
    whoami_host = hosts.extra[0]

    # an app reusing the platform's auth middlewares, as any new microservice would
    t.exec("docker", "service", "rm", WHOAMI_SERVICE, check=False)
    labels = {
        "traefik.enable": "true",
        "traefik.swarm.network": cfg["network"],
        "traefik.http.services.whoami.loadbalancer.server.port": "80",
        "traefik.http.routers.whoami.rule": f"Host(`{whoami_host}`)",
        "traefik.http.routers.whoami.entrypoints": "websecure",
        "traefik.http.routers.whoami.middlewares": "auth-headers-strip,sso",
        "traefik.http.routers.whoami-apikey.rule": f"Host(`{whoami_host}`) && HeaderRegexp(`Authorization`, `^[Bb]asic `)",
        "traefik.http.routers.whoami-apikey.entrypoints": "websecure",
        "traefik.http.routers.whoami-apikey.middlewares": "auth-headers-strip,apikey,drop-authorization",
    }
    label_args = [a for k, v in labels.items() for a in ("--label", f"{k}={v}")]
    t.exec("docker", "service", "create", "--detach", "--name", WHOAMI_SERVICE,
           "--network", cfg["network"], *label_args, WHOAMI_IMAGE, timeout=300)

    # API keys through the operator tool, one with the prefect role and one without
    secret = auth.keycloak_cli(t, cfg, "create-api-client", API_CLIENT, cfg["raw"]["PREFECT_REQUIRED_ROLE"])
    norole_secret = auth.keycloak_cli(t, cfg, "create-api-client", NOROLE_API_CLIENT)
    assert secret and norole_secret

    # a realm user without any platform role
    r = auth.run_probe(t, cfg, [
        auth.admin_step(cfg, "POST", "/users", {
            "username": NOROLE_USER, "enabled": True, "email": f"{NOROLE_USER}@example.org",
            "emailVerified": True, "firstName": "No", "lastName": "Role",
            "credentials": [{"type": "password", "value": NOROLE_PASSWORD, "temporary": False}],
        }),
    ])
    assert r[0].get("status") in (201, 409), r

    swarm.wait_services_healthy(t, namespace=cfg["project"], timeout=300)
    yield {
        "hosts": hosts,
        "whoami": f"https://{whoami_host}",
        "prefect": hosts.prefect,
        "secret": secret,
        "norole_secret": norole_secret,
        "ca": auth.self_signed_cert_path(cfg),
    }
    t.exec("docker", "service", "rm", WHOAMI_SERVICE, check=False)


def probe(target, sso, steps):
    return auth.run_probe(target.target, target.config, steps, ca_file=sso["ca"])


def _login(sso, url, user="test", password="test", session="browser"):
    return {"kind": "login", "session": session, "url": url, "username": user, "password": password}


@pytest.mark.timeout(300)
def test_http_is_redirected_to_https(target, sso):
    hosts = sso["hosts"]
    steps = [{"kind": "request", "url": f"http://{h}/some/path?x=1"} for h in hosts.all]
    for host, r in zip(hosts.all, probe(target, sso, steps)):
        assert r["status"] in (301, 308), (host, r)
        assert r["location"] == f"https://{host}/some/path?x=1", (host, r)


@pytest.mark.timeout(300)
def test_self_signed_certificate_covers_every_host(target, sso):
    hosts = sso["hosts"]
    results = probe(target, sso, [{"kind": "cert", "host": h} for h in hosts.all])
    for host, r in zip(hosts.all, results):
        assert "self-signed" in r["subject"], r
        assert host in r["dns_names"], (host, r)
    # and it verifies against the generated certificate file (the probe trusts only that)
    r = probe(target, sso, [{"kind": "request", "url": f"{hosts.keycloak}/realms/{hosts.realm}"}])[0]
    assert r.get("status") == 200, r


@pytest.mark.timeout(300)
def test_prefect_requires_authentication(target, sso):
    p = sso["prefect"]
    ui, health, flows = probe(target, sso, [
        {"kind": "request", "url": f"{p}/"},
        {"kind": "request", "url": f"{p}/api/health"},
        {"kind": "request", "method": "POST", "url": f"{p}/api/flows/filter", "json": {}},
    ])
    # browsers are sent to keycloak, API clients get a plain 401
    assert ui["status"] == 302 and ui["location"].startswith(sso["hosts"].login_url_prefix), ui
    assert health["status"] == 401, health
    assert flows["status"] == 401, flows


@pytest.mark.timeout(300)
def test_browser_login_gives_cookie_session_for_ui_and_api(target, sso):
    p = sso["prefect"]
    login, health, flows, pools = probe(target, sso, [
        _login(sso, f"{p}/"),
        {"kind": "request", "session": "browser", "url": f"{p}/api/health"},
        {"kind": "request", "session": "browser", "method": "POST", "url": f"{p}/api/flows/filter", "json": {}},
        {"kind": "request", "session": "browser", "method": "POST", "url": f"{p}/api/work_pools/filter", "json": {}},
    ])
    assert login.get("ok"), login
    assert login["final"]["status"] == 200, login
    assert "prefect" in login["final"]["body"].lower(), login["final"]["body"][:500]
    # with the platform session cookie set
    assert login["hops"][-1] == f"{p}/", login["hops"]
    assert target.config["raw"]["SSO_COOKIE_NAME"] in login["cookies"], login["cookies"]
    assert health["status"] == 200 and health.get("json") is True, health
    assert flows["status"] == 200 and isinstance(flows.get("json"), list), flows
    assert pools["status"] == 200, pools
    assert target.config["raw"]["PREFECT_DEFAULT_WORK_POOL"] in [wp["name"] for wp in pools["json"]], pools["json"]


@pytest.mark.timeout(300)
def test_identity_headers_reach_apps_and_cannot_be_spoofed(target, sso):
    w = sso["whoami"]
    spoof = {"X-Auth-Request-User": "evil", "X-Auth-Request-Preferred-Username": "evil",
             "X-Auth-Request-Groups": "role:platform-admin", "X-Auth-Request-Email": "evil@example.org"}
    unauth, login, spoofed = probe(target, sso, [
        {"kind": "request", "url": f"{w}/", "headers": spoof},
        _login(sso, f"{w}/some/page?q=1"),
        {"kind": "request", "session": "browser", "url": f"{w}/", "headers": spoof},
    ])
    assert unauth["status"] == 302, unauth
    assert login.get("ok") and login["final"]["status"] == 200, login
    # back on the page originally asked for after signing in
    assert login["hops"][-1] == f"{w}/some/page?q=1", login["hops"]
    headers = auth.forwarded_headers(spoofed["body"])
    assert headers["X-Auth-Request-Preferred-Username"] == "test", headers
    assert headers["X-Auth-Request-Email"] == "test@example.org", headers
    assert headers["X-Auth-Request-User"] not in ("", "evil"), headers
    assert "role:prefect-user" in headers["X-Auth-Request-Groups"].split(","), headers
    assert "evil" not in spoofed["body"], spoofed["body"]


@pytest.mark.timeout(300)
def test_user_without_role_is_forbidden_from_prefect(target, sso):
    prefect_login, app_login = probe(target, sso, [
        _login(sso, f"{sso['prefect']}/", NOROLE_USER, NOROLE_PASSWORD, "p"),
        _login(sso, f"{sso['whoami']}/", NOROLE_USER, NOROLE_PASSWORD, "w"),
    ])
    # signed in fine, but lacks PREFECT_REQUIRED_ROLE...
    assert prefect_login.get("ok") and prefect_login["final"]["status"] == 403, prefect_login
    # ...while an app that accepts any realm user lets them in
    assert app_login.get("ok") and app_login["final"]["status"] == 200, app_login


@pytest.mark.timeout(300)
def test_api_key_basic_auth(target, sso):
    p, w = sso["prefect"], sso["whoami"]
    key = [API_CLIENT, sso["secret"]]
    ok, flows, wrong, unknown, norole, echoed = probe(target, sso, [
        {"kind": "request", "url": f"{p}/api/health", "auth": key},
        {"kind": "request", "method": "POST", "url": f"{p}/api/flows/filter", "json": {}, "auth": key},
        {"kind": "request", "url": f"{p}/api/health", "auth": [API_CLIENT, "wrong-secret"]},
        {"kind": "request", "url": f"{p}/api/health", "auth": ["no-such-client", "x"]},
        {"kind": "request", "url": f"{p}/api/health", "auth": [NOROLE_API_CLIENT, sso["norole_secret"]]},
        {"kind": "request", "url": f"{w}/", "auth": key, "headers": {"X-Auth-Request-User": "evil"}},
    ])
    assert ok["status"] == 200 and ok.get("json") is True, ok
    assert flows["status"] == 200, flows
    assert wrong["status"] == 401, wrong
    assert unknown["status"] == 401, unknown
    assert norole["status"] == 403, norole
    headers = auth.forwarded_headers(echoed["body"])
    assert headers["X-Auth-Request-Preferred-Username"] == f"service-account-{API_CLIENT}", headers
    assert headers["X-Auth-Request-User"] not in ("", "evil"), headers
    assert "Authorization" not in headers, "the API key secret must not be passed on to apps"


@pytest.mark.timeout(600)
def test_api_keys_are_refused_unless_enabled(target, sso):
    """APIKEY_AUTH_ENABLED defaults to false (ci.env turns it on). Switched off, start.sh leaves
    docker-compose.apikey.yml out of the stack, so the apikey-auth service and the prefect-apikey
    router do not exist: a valid API key then falls through to oauth2-proxy and gets a 401, while
    bearer tokens keep working. Simulated here by removing the service (what --prune does), then
    restored by deploying just that compose file into the stack."""
    t, cfg = target.target, target.config
    assert cfg["raw"].get("APIKEY_AUTH_ENABLED") == "true", "ci.env must enable API keys"
    service = f"{cfg['project']}_apikey-auth"
    p, hosts = sso["prefect"], sso["hosts"]

    key = {"kind": "request", "url": f"{p}/api/health", "auth": [API_CLIENT, sso["secret"]]}

    def wait_for(want_status):
        # traefik picks up swarm changes on its next poll; give it time
        deadline = time.time() + 90
        while True:
            r = probe(target, sso, [key])[0]
            if r["status"] == want_status or time.time() > deadline:
                return r
            time.sleep(3)

    def service_exists():
        return t.exec("docker", "service", "inspect", service, check=False).returncode == 0

    try:
        t.exec("docker", "service", "rm", service, timeout=120)
        assert not service_exists()
        off = wait_for(401)
        assert off["status"] == 401, off
        tok = probe(target, sso, [{"kind": "token", "url": hosts.token_url, "client_id": API_CLIENT,
                                   "client_secret": sso["secret"]}])[0]
        bearer = probe(target, sso, [{"kind": "request", "url": f"{p}/api/health",
                                      "bearer": tok["access_token"]}])[0]
        assert bearer["status"] == 200, bearer
    finally:
        # without --prune this only adds/updates the services in docker-compose.apikey.yml
        t.exec(
            "bash", "-c",
            f"cd {auth.app_dir(cfg)} && set -a && . ./defaults.env && . ./ci.env && . ./variables.env "
            f"&& set +a && docker stack deploy --compose-file docker-compose.apikey.yml {cfg['project']}",
            timeout=300,
        )
        swarm.wait_services_healthy(t, namespace=cfg["project"], timeout=300)
        on = wait_for(200)
    assert on["status"] == 200, on


@pytest.mark.timeout(300)
def test_keycloak_bearer_token(target, sso):
    p = sso["prefect"]
    hosts = sso["hosts"]
    tok, notok = probe(target, sso, [
        {"kind": "token", "url": hosts.token_url, "client_id": API_CLIENT, "client_secret": sso["secret"]},
        {"kind": "token", "url": hosts.token_url, "client_id": NOROLE_API_CLIENT, "client_secret": sso["norole_secret"]},
    ])
    assert tok.get("access_token"), tok
    ok, norole, garbage = probe(target, sso, [
        {"kind": "request", "url": f"{p}/api/health", "bearer": tok["access_token"]},
        {"kind": "request", "url": f"{p}/api/health", "bearer": notok["access_token"]},
        {"kind": "request", "url": f"{p}/api/health", "bearer": "not.a.jwt"},
    ])
    assert ok["status"] == 200, ok
    assert norole["status"] == 403, norole
    assert garbage["status"] == 401, garbage


@pytest.mark.timeout(400)
def test_prefect_client_library_with_api_key_and_token(target, sso):
    """The real prefect CLI/client over HTTPS, trusting the self-signed certificate."""
    t, cfg = target.target, target.config
    hosts = sso["hosts"]
    ip = t.eth0_ip()
    base = ["--network", "host",
            "--add-host", f"{hosts.platform}:{ip}",
            "-v", f"{sso['ca']}:/ca.crt:ro",
            "-e", f"PREFECT_API_URL={sso['prefect']}/api",
            "-e", "PREFECT_API_SSL_CERT_FILE=/ca.crt"]

    pool = cfg["raw"]["PREFECT_DEFAULT_WORK_POOL"]
    proc = t.run_container(*base, "-e", f"PREFECT_API_AUTH_STRING={API_CLIENT}:{sso['secret']}",
                  cfg["prefect_image"], "prefect", "work-pool", "inspect", pool, check=False, timeout=300)
    assert proc.returncode == 0 and pool in proc.stdout, proc.stdout + proc.stderr

    tok = probe(target, sso, [{"kind": "token", "url": hosts.token_url, "client_id": API_CLIENT,
                               "client_secret": sso["secret"]}])[0]["access_token"]
    proc = t.run_container(*base, "-e", f"PREFECT_API_KEY={tok}",
                  cfg["prefect_image"], "prefect", "work-pool", "inspect", pool, check=False, timeout=300)
    assert proc.returncode == 0 and pool in proc.stdout, proc.stdout + proc.stderr

    proc = t.run_container(*base, "-e", f"PREFECT_API_AUTH_STRING={API_CLIENT}:wrong",
                  cfg["prefect_image"], "prefect", "work-pool", "inspect", pool, check=False, timeout=300)
    assert proc.returncode != 0, proc.stdout


@pytest.mark.timeout(300)
def test_traefik_dashboard_requires_platform_admin(target, sso):
    d = sso["hosts"].proxy
    unauth, admin, norole = probe(target, sso, [
        {"kind": "request", "url": f"{d}/dashboard/"},
        _login(sso, f"{d}/dashboard/", session="a"),
        _login(sso, f"{d}/dashboard/", NOROLE_USER, NOROLE_PASSWORD, "n"),
    ])
    assert unauth["status"] == 302, unauth
    assert admin.get("ok") and admin["final"]["status"] == 200, admin
    assert "traefik" in admin["final"]["body"].lower()
    assert norole.get("ok") and norole["final"]["status"] == 403, norole


@pytest.mark.timeout(300)
def test_keycloak_stores_its_data_in_postgres(target, sso):
    t, cfg = target.target, target.config
    raw = cfg["raw"]
    proc = t.run_container(
        "--network", cfg["network"],
        "-e", f"PGPASSWORD={raw['KEYCLOAK_DATABASE_PASSWORD']}", cfg["postgres_image"],
        "psql", "--host=db", f"--username={raw['KEYCLOAK_DATABASE_USER']}",
        f"--dbname={raw['KEYCLOAK_DATABASE_NAME']}", "-tAc",
        f"SELECT count(*) FROM user_entity u JOIN realm r ON u.realm_id = r.id "
        f"WHERE r.name = '{raw['KEYCLOAK_REALM']}' AND u.username IN ('test', '{NOROLE_USER}')",
        timeout=120,
    )
    assert proc.stdout.strip() == "2", proc.stdout + proc.stderr


@pytest.mark.timeout(600)
def test_keycloak_configure_is_idempotent(target, sso):
    """start.sh runs `keycloak.sh configure` on every deploy - re-running must not break SSO."""
    t, cfg = target.target, target.config
    auth.keycloak_cli(t, cfg, "configure")
    login, = probe(target, sso, [_login(sso, f"{sso['prefect']}/")])
    assert login.get("ok") and login["final"]["status"] == 200, json.dumps(login)[:2000]


def _admin_creds(target):
    raw = target.config["raw"]
    return raw["PLATFORM_ADMIN_USER"], raw["PLATFORM_ADMIN_PASSWORD"]


def _pgadmin_setup(target, *args):
    t, cfg = target.target, target.config
    container = t.exec("docker", "ps", "-q", "--filter",
                       f"label=com.docker.swarm.service.name={cfg['project']}_pgadmin_service").stdout.split()[0]
    return t.exec("docker", "exec", container, "/venv/bin/python3", "/pgadmin4/setup.py", *args, timeout=120)


@pytest.mark.timeout(300)
def test_login_page_uses_platform_theme(target, sso):
    unauth, = probe(target, sso, [{"kind": "request", "url": f"{sso['prefect']}/"}])
    login_page, = probe(target, sso, [{"kind": "request", "url": unauth["location"]}])
    assert login_page["status"] == 200, login_page
    theme = target.config["raw"]["KEYCLOAK_LOGIN_THEME"]
    # the theme's own stylesheet (theme.properties lists it after keycloak's styles.css)
    sheets = re.findall(rf'href="([^"]*/login/{re.escape(theme)}/css/[^"]+\.css)"', login_page["body"])
    own = [h for h in sheets if not h.endswith("/styles.css")]
    assert own, login_page["body"][:3000]
    base = f"https://{sso['hosts'].platform}"  # the href is an absolute path
    css, = probe(target, sso, [{"kind": "request", "url": base + own[0]}])
    assert css["status"] == 200 and "#kc-header" in css["body"], css
    assert target.config["raw"]["KEYCLOAK_REALM_DISPLAY_NAME"] in login_page["body"]


APP_LINKS = [("Data pipelines", "prefect", "/"), ("Files", "files", "/"), ("Database admin", "pgadmin", ""),
             ("Web admin", "proxy", "/dashboard/"), ("User admin", "keycloak", "/admin/{realm}/console/")]


def _enabled(raw, name):
    return raw.get(name, "").lower() in ("1", "true", "yes", "on")


def _app_links(raw):
    """The built-in apps the homepage and shell link (Files only when it is enabled)."""
    return [a for a in APP_LINKS if a[0] != "Files" or _enabled(raw, "FILES_ENABLED")]


@pytest.mark.timeout(300)
def test_shell_and_homepage_link_every_app_behind_sso(target, sso):
    """/ is the shell (sidebar + a kept-alive iframe per app), /home/ the home page with the app cards. Both link
    every app and must only be framed by the platform itself."""
    hosts = sso["hosts"]
    home = hosts.homepage
    raw = target.config["raw"]
    unauth, deep, login, cards, deep_after, userinfo, img, icon = probe(target, sso, [
        {"kind": "request", "url": f"{home}/"},
        {"kind": "request", "url": f"{home}/app/pipelines/runs?x=1"},
        _login(sso, f"{home}/", session="h"),
        {"kind": "request", "session": "h", "url": f"{home}/home/"},
        {"kind": "request", "session": "h", "url": f"{home}/app/pipelines/runs?x=1"},
        {"kind": "request", "session": "h", "url": f"{home}/oauth2/userinfo"},
        {"kind": "request", "session": "h", "url": f"{home}/background.jpg"},
        {"kind": "request", "session": "h", "url": f"{home}/favicon.svg"},
    ])
    assert unauth["status"] == 302 and unauth["location"].startswith(hosts.login_url_prefix), unauth
    # a shell deep link survives the sign in redirect (it is a path, not a #fragment)
    # (oauth2-proxy may percent-encode the target once or twice in the state, so decode before comparing)
    assert deep["status"] == 302 and "/app/pipelines/runs?x=1" in unquote(unquote(deep["location"])), deep
    assert login.get("ok") and login["final"]["status"] == 200, login
    shell, home_page = login["final"]["body"], cards["body"]
    assert 'id="frames"' in shell and "platformShellOpen" in shell, shell[:2000]
    assert cards["status"] == 200 and raw["HOMEPAGE_HEADING"] in home_page, cards
    for page in (shell, home_page):
        for name, attr, suffix in _app_links(raw):
            url = getattr(hosts, attr) + suffix.format(realm=hosts.realm)
            assert name in page, name
            assert f'href="{url}"' in page, url
        assert "{{" not in page, "unfilled placeholder"
        # branding comes from config, User admin is only for keycloak admins
        assert f"<title>{raw['PLATFORM_TITLE']}</title>" in page
        assert f'data-role="{raw["KEYCLOAK_ADMIN_REQUIRED_ROLE"]}"' in page
    assert raw["PLATFORM_NAME"] in shell and raw["HOMEPAGE_HEADING_HIGHLIGHT"] in home_page
    # the version is only set by the deploy workflow, so this deploy shows the default
    assert '<span class="version" title="Platform version">development mode</span>' in home_page
    # the User admin card also links Keycloak's master realm console, in a new tab
    assert f'href="{hosts.keycloak}/admin/master/console/" target="_blank"' in home_page
    assert deep_after["status"] == 200 and deep_after["body"] == shell, deep_after["status"]
    for r in (login["final"], cards):
        assert r["headers"].get("content-security-policy") == "frame-ancestors 'self'", r["headers"]
    assert userinfo["status"] == 200 and userinfo["json"]["preferredUsername"] == "test", userinfo
    # the background photo, when the site configured one (HOMEPAGE_BACKGROUND)
    if raw.get("HOMEPAGE_BACKGROUND"):
        assert img["status"] == 200 and img["headers"]["content-type"] == "image/jpeg", img
        assert 'class="launch"' in home_page
    else:
        assert img["status"] == 404, img
        assert 'class="launch"' not in home_page
    assert icon["status"] == 200 and icon["headers"]["content-type"] == "image/svg+xml", icon


@pytest.mark.timeout(400)
def test_apps_can_be_shown_in_the_shell(target, sso):
    """The shell frames every app, so none may forbid framing by the platform's own origin."""
    hosts = sso["hosts"]
    pages = [f"{hosts.prefect}/", f"{hosts.files}/", f"{hosts.pgadmin}/browser/", f"{hosts.proxy}/dashboard/",
             f"{hosts.keycloak}/admin/{hosts.realm}/console/", f"{hosts.keycloak}/realms/{hosts.realm}/account/"]
    if not _enabled(target.config["raw"], "FILES_ENABLED"):
        pages.remove(f"{hosts.files}/")
    user, password = _admin_creds(target)
    results = probe(target, sso, [_login(sso, pages[0], user, password, "f")]
                    + [{"kind": "request", "session": "f", "url": u} for u in pages[1:]])
    login, rest = results[0], results[1:]
    assert login.get("ok"), login
    # pgAdmin and keycloak need their own sign in first; follow it with the login step
    for url, r in zip(pages, [login["final"]] + rest):
        if r["status"] in (301, 302, 303):
            r, = probe(target, sso, [_login(sso, url, user, password, "g")])
            r = r["final"]
        assert r["status"] == 200, (url, r["status"])
        headers = {k.lower(): v for k, v in r["headers"].items()}
        assert headers.get("x-frame-options", "SAMEORIGIN").upper() == "SAMEORIGIN", (url, headers)
        assert "frame-ancestors 'none'" not in headers.get("content-security-policy", ""), (url, headers)


@pytest.mark.timeout(400)
def test_pgadmin_signs_in_only_with_keycloak(target, sso):
    t, cfg = target.target, target.config
    pga = sso["hosts"].pgadmin
    raw = cfg["raw"]
    login, deep, browser, norole, internal = probe(target, sso, [
        _login(sso, f"{pga}/", session="p"),
        # straight to a pgAdmin page while signed out: still goes straight on to keycloak
        _login(sso, f"{pga}/browser/", session="pd"),
        {"kind": "request", "session": "p", "url": f"{pga}/browser/"},
        _login(sso, f"{pga}/", NOROLE_USER, NOROLE_PASSWORD, "pn"),
        # pgAdmin's own bootstrap account must not be able to sign in
        {"kind": "request", "method": "POST", "url": f"{pga}/authenticate/login",
         "data": {"email": f"{raw['POSTGRES_USER']}@pgadmin.local", "password": raw["POSTGRES_PASSWORD"]}},
    ])
    assert login.get("ok"), login
    assert login["hops"][0].startswith(pga) and any(h.startswith(sso["hosts"].login_url_prefix) for h in login["hops"]), login["hops"]
    assert login["final"]["status"] == 200, login
    assert "pga4_session" in login["cookies"], login["cookies"]
    assert deep.get("ok") and deep["final"]["status"] == 200, deep
    assert browser["status"] == 200 and "pgadmin" in browser["body"].lower(), browser
    # signed in with keycloak, but without the pgadmin role: not let in
    assert norole.get("ok"), norole
    nr_browser, = probe(target, sso, [{"kind": "request", "session": "pn", "url": f"{pga}/browser/"}])
    assert nr_browser["status"] in (302, 401), nr_browser
    assert internal["status"] != 200 or "/browser" not in (internal.get("location") or ""), internal
    users = json.loads(_pgadmin_setup(target, "get-users", "--auth-source", "oauth2", "--json").stdout)
    test_user = [u for u in users if u["username"] == "test@example.org"]
    assert test_user and test_user[0]["role"] == "User", users
    assert not [u for u in users if u["username"].startswith(NOROLE_USER)], users
    # pgAdmin is not published on a host port any more, only through traefik
    ports = t.exec("docker", "service", "inspect", f"{cfg['project']}_pgadmin_service",
                   "--format", "{{json .Endpoint.Ports}}").stdout.strip()
    assert ports in ("null", "[]", ""), ports


@pytest.mark.timeout(400)
def test_platform_admin_can_use_every_app_and_manage_users(target, sso):
    hosts = sso["hosts"]
    user, password = _admin_creds(target)
    raw = target.config["raw"]
    kc = hosts.keycloak
    prefect, dashboard, pgadmin, home, token = probe(target, sso, [
        _login(sso, f"{sso['prefect']}/", user, password, "a1"),
        _login(sso, f"{hosts.proxy}/dashboard/", user, password, "a2"),
        _login(sso, f"{hosts.pgadmin}/", user, password, "a3"),
        _login(sso, f"{hosts.homepage}/", user, password, "a4"),
        {"kind": "request", "method": "POST", "url": hosts.token_url,
         "data": {"grant_type": "password", "client_id": "admin-cli", "username": user, "password": password}},
    ])
    for name, r in [("prefect", prefect), ("dashboard", dashboard), ("pgadmin", pgadmin), ("home", home)]:
        assert r.get("ok") and r["final"]["status"] == 200, (name, r)
    assert token["status"] == 200, token
    # realm-admin: can manage the realm's users in the admin console / API
    users, = probe(target, sso, [{"kind": "request", "url": f"{kc}/admin/realms/{hosts.realm}/users",
                                  "bearer": token["json"]["access_token"]}])
    assert users["status"] == 200 and any(u["username"] == "test" for u in users["json"]), users
    # ...which an ordinary user cannot
    t_token, = probe(target, sso, [{"kind": "request", "method": "POST", "url": hosts.token_url,
                                    "data": {"grant_type": "password", "client_id": "admin-cli",
                                             "username": "test", "password": "test"}}])
    t_users, = probe(target, sso, [{"kind": "request", "url": f"{kc}/admin/realms/{hosts.realm}/users",
                                    "bearer": t_token["json"]["access_token"]}])
    assert t_users["status"] == 403, t_users
    # and is a pgAdmin Administrator, with the platform database registered
    users = json.loads(_pgadmin_setup(target, "get-users", "--username", raw["PLATFORM_ADMIN_EMAIL"],
                                      "--auth-source", "oauth2", "--json").stdout)
    assert users and users[0]["role"] == "Administrator", users
    dump = _pgadmin_setup(target, "dump-servers", "/dev/stdout", "--user", raw["PLATFORM_ADMIN_EMAIL"],
                          "--auth-source", "oauth2").stdout
    assert raw["PGADMIN_SERVER_NAME"] in dump, dump


def _files_projects(body):
    """Project names listed in a Files (heliopuddle) page."""
    return set(re.findall(r'/files/projects/([a-z0-9._-]+)', body))


def _require_files(target):
    if not _enabled(target.config["raw"], "FILES_ENABLED"):
        pytest.skip("Files is not enabled in this environment (FILES_ENABLED)")


@pytest.mark.timeout(400)
def test_files_order_and_role_gate_in_the_shell(target, sso):
    """Files is the second app, after Data pipelines, and any hp-* role unlocks it."""
    _require_files(target)
    hosts, raw = sso["hosts"], target.config["raw"]
    login, cards = probe(target, sso, [
        _login(sso, f"{hosts.homepage}/", session="o"),
        {"kind": "request", "session": "o", "url": f"{hosts.homepage}/home/"},
    ])
    for page in (login["final"]["body"], cards["body"]):
        assert page.index(f'href="{hosts.prefect}/"') < page.index(f'href="{hosts.files}/"') \
            < page.index(f'href="{hosts.pgadmin}"'), "Files must come right after Data pipelines"
        assert f'data-role="{raw["FILES_REQUIRED_ROLE"]}"' in page
        assert "function hasRole" in page


@pytest.mark.timeout(600)
def test_files_signs_in_with_keycloak_and_checks_hp_roles(target, sso):
    """heliopuddle does its own Keycloak sign in (like pgAdmin) and authorises by the hp-* realm
    roles: the platform admin (hp-admin) sees the projects, a user without an hp role sees none,
    and the API needs a Keycloak bearer token."""
    _require_files(target)
    hosts = sso["hosts"]
    user, password = _admin_creds(target)
    files = hosts.files
    unauth, api_unauth, config, admin, norole = probe(target, sso, [
        {"kind": "request", "url": f"{files}/"},
        {"kind": "request", "url": f"{files}/api/v1/projects"},
        {"kind": "request", "url": f"{files}/api/v1/auth/config"},
        _login(sso, f"{files}/", user, password, "fa"),
        _login(sso, f"{files}/", NOROLE_USER, NOROLE_PASSWORD, "fn"),
    ])
    # a browser is sent to heliopuddle's login, which goes on to the platform's Keycloak
    assert unauth["status"] in (302, 303, 307) and "/files/login" in unauth["location"], unauth
    assert api_unauth["status"] == 401, api_unauth
    # clients on the platform network are told the internal token endpoint (AUTH-21)
    assert config["status"] == 200 and config["json"]["mode"] == "oidc", config
    assert config["json"]["token_url"].startswith("http://keycloak:8080/"), config
    assert admin.get("ok") and admin["final"]["status"] == 200, admin
    assert any(h.startswith(hosts.login_url_prefix) for h in admin["hops"]), admin["hops"]
    assert _files_projects(admin["final"]["body"]), admin["final"]["body"][:3000]
    # framed by the platform shell only
    headers = {k.lower(): v for k, v in admin["final"]["headers"].items()}
    assert headers["content-security-policy"] == "frame-ancestors 'self'", headers
    assert headers["x-frame-options"] == "SAMEORIGIN", headers
    # signed in, but no hp role: no project is visible
    assert norole.get("ok") and norole["final"]["status"] == 200, norole
    assert not _files_projects(norole["final"]["body"]), norole["final"]["body"][:3000]


def _seconds(duration):
    """oauth2-proxy durations like 168h / 30m / 45s in seconds."""
    m = re.fullmatch(r"(\d+)([hms])", duration)
    assert m, duration
    return int(m.group(1)) * {"h": 3600, "m": 60, "s": 1}[m.group(2)]


@pytest.mark.timeout(300)
def test_realm_keeps_users_signed_in_for_the_configured_time(target, sso):
    raw = target.config["raw"]
    realm, = probe(target, sso, [auth.admin_step(target.config, "GET", "")])
    assert realm["status"] == 200, realm
    settings = realm["json"]
    assert settings["ssoSessionMaxLifespan"] == int(raw["KEYCLOAK_SSO_SESSION_MAX"]), settings
    assert settings["ssoSessionIdleTimeout"] == int(raw["KEYCLOAK_SSO_SESSION_IDLE"]), settings
    # client sessions inherit the SSO session, access tokens stay short
    assert settings["clientSessionMaxLifespan"] == 0 and settings["clientSessionIdleTimeout"] == 0, settings
    assert settings["accessTokenLifespan"] == 300, settings
    # the session cookie must not run out before the Keycloak session
    assert _seconds(raw["SSO_COOKIE_EXPIRE"]) >= int(raw["KEYCLOAK_SSO_SESSION_MAX"])


@pytest.mark.timeout(300)
def test_shell_can_check_and_renew_the_sign_in(target, sso):
    """The shell checks /oauth2/auth and, once signed out, signs in again through
    /oauth2/start?rd=/home/renewed, which tells the shell it worked."""
    hosts = sso["hosts"]
    home = hosts.homepage
    out_check, out_renewed, login, check, renewed, start = probe(target, sso, [
        {"kind": "request", "url": f"{home}/oauth2/auth"},
        {"kind": "request", "url": f"{home}/home/renewed"},
        _login(sso, f"{home}/", session="r"),
        {"kind": "request", "session": "r", "url": f"{home}/oauth2/auth"},
        {"kind": "request", "session": "r", "url": f"{home}/home/renewed"},
        {"kind": "request", "session": "r", "url": f"{home}/oauth2/start?rd=%2Fhome%2Frenewed"},
    ])
    assert out_check["status"] == 401, out_check
    assert out_renewed["status"] == 302 and out_renewed["location"].startswith(hosts.login_url_prefix), out_renewed
    assert login.get("ok"), login
    shell = login["final"]["body"]
    assert 'id="expired"' in shell and "/oauth2/auth" in shell and "/home/renewed" in shell, shell[:2000]
    assert check["status"] == 202, check
    assert renewed["status"] == 200 and "platform-session-renewed" in renewed["body"], renewed
    assert renewed["headers"].get("content-security-policy") == "frame-ancestors 'self'", renewed["headers"]
    # still signed in to keycloak: /oauth2/start goes there, which comes straight back without a form
    assert start["status"] == 302 and start["location"].startswith(hosts.login_url_prefix), start


@pytest.mark.timeout(300)
def test_prefect_pages_and_old_run_links_open_in_the_shell(target, sso):
    """Prefect opened as a page goes into the shell (which handles the sign-in ending); the shell's
    own frames, the API and the CLI are not redirected. Old /runs/... links (from before Prefect
    moved under PREFECT_PATH) open the run in the shell, when PREFECT_LEGACY_RUN_LINKS is on."""
    if not _enabled(target.config["raw"], "PREFECT_LEGACY_RUN_LINKS"):
        pytest.skip("PREFECT_LEGACY_RUN_LINKS is off in this environment")
    hosts = sso["hosts"]
    prefect_path = target.config["raw"]["PREFECT_PATH"]
    shell_prefect = f"{hosts.homepage}/app{prefect_path}"
    page, frame, no_header, api, old_link, old_http = probe(target, sso, [
        {"kind": "request", "url": f"{hosts.prefect}/runs?x=1", "headers": {"Sec-Fetch-Dest": "document"}},
        {"kind": "request", "url": f"{hosts.prefect}/runs?x=1", "headers": {"Sec-Fetch-Dest": "iframe"}},
        {"kind": "request", "url": f"{hosts.prefect}/runs?x=1"},
        {"kind": "request", "url": f"{hosts.prefect}/api/health", "headers": {"Sec-Fetch-Dest": "document"}},
        {"kind": "request", "url": f"{hosts.homepage}/runs/flow-run/abc-123"},
        {"kind": "request", "url": f"http://{hosts.platform}/runs/flow-run/abc-123"},
    ])
    assert page["status"] in (302, 307) and page["location"] == f"{shell_prefect}/runs?x=1", page
    # not redirected: the usual sign in (frames, other clients) and a plain 401 for the API
    for r in (frame, no_header):
        assert r["status"] == 302 and r["location"].startswith(hosts.login_url_prefix), r
    assert api["status"] == 401, api
    assert old_link["status"] in (302, 307) and old_link["location"] == f"{shell_prefect}/runs/flow-run/abc-123", old_link
    # the http links in old messages go to https first, then to the shell
    assert old_http["status"] in (301, 308) and old_http["location"] == f"{hosts.homepage}/runs/flow-run/abc-123", old_http
