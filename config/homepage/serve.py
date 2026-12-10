"""Serve the platform shell and home page with this environment's apps and URLs filled in.

    /, /app/* shell.html: sidebar + the current app in an iframe (/app/X shows /X in it)
    /home/    index.html: the home page (cards linking every app), shown inside the shell
    /home/renewed         where a sign-in started by the shell's session check ends: tells the shell

{{NAME}} placeholders in the pages are replaced with the HTML-escaped value of the environment
variable NAME at startup (or its DEFAULTS value when that is empty). A few names are generated
instead (GENERATED below): the home page cards and the sidebar entries, one per app in apps.json
and then apps.d/*.json (see load_apps). Also serves the optional background image
(HOMEPAGE_BACKGROUND, a path in the Keycloak themes folder mounted at /themes).
Stdlib only so it runs on a stock python image with no build step.
"""

import html
import json
import os
import re
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

HERE = Path(__file__).resolve().parent
THEMES = Path(os.environ.get("HOMEPAGE_THEMES_DIR", "/themes"))
LISTEN_PORT = int(os.environ.get("HOMEPAGE_LISTEN_PORT", "8080"))
# shown when the variable is empty: PLATFORM_VERSION is only set by the deploy workflow
DEFAULTS = {"PLATFORM_VERSION": "development mode"}
PLACEHOLDER = re.compile(r"\{\{([A-Z0-9_]+)\}\}")
# the accent colours apps.json may name (CSS variables of both pages); any other value is used
# as a CSS colour as it is
ACCENTS = {"flame", "ion", "violet", "mint", "rose", "muted"}
TRUE = {"1", "true", "yes", "on"}

# icons an app may name; "icon" can also be the inner markup of a 24x24 stroke SVG of its own
ICONS = {
    "pipelines": '<circle cx="5" cy="6" r="2.2"/><circle cx="19" cy="6" r="2.2"/><circle cx="12" cy="18" r="2.2"/><path d="M7.2 6h9.6M6.2 7.9l4.6 8.2M17.8 7.9l-4.6 8.2"/>',
    "files": '<path d="M3.5 7.2V18a1.5 1.5 0 0 0 1.5 1.5h14a1.5 1.5 0 0 0 1.5-1.5V9.3A1.5 1.5 0 0 0 19 7.8h-7.2l-2-2.3H5a1.5 1.5 0 0 0-1.5 1.7z"/><path d="M8 12.5h8M8 15.8h5"/>',
    "database": '<ellipse cx="12" cy="5.5" rx="7.5" ry="2.8"/><path d="M4.5 5.5v6.5c0 1.6 3.4 2.8 7.5 2.8s7.5-1.2 7.5-2.8V5.5"/><path d="M4.5 12v6.5c0 1.6 3.4 2.8 7.5 2.8s7.5-1.2 7.5-2.8V12"/>',
    "web": '<circle cx="12" cy="12" r="9"/><path d="M3 12h18M12 3c2.5 2.6 3.8 5.6 3.8 9s-1.3 6.4-3.8 9c-2.5-2.6-3.8-5.6-3.8-9S9.5 5.6 12 3z"/>',
    "users": '<circle cx="9" cy="8" r="3.5"/><path d="M2.5 20c.8-3.6 3.4-5.5 6.5-5.5s5.7 1.9 6.5 5.5"/><path d="M16 4.8a3.5 3.5 0 0 1 0 6.4M18 14.8c1.9.8 3.1 2.5 3.5 5.2"/>',
    "chart": '<path d="M4 20V4M4 20h16"/><path d="M8 16l4-5 3 3 5-7"/>',
    "book": '<path d="M4 5.5A2.5 2.5 0 0 1 6.5 3H20v15H6.5A2.5 2.5 0 0 0 4 20.5z"/><path d="M4 20.5A2.5 2.5 0 0 0 6.5 23H20v-5"/>',
    "app": '<rect x="3.5" y="3.5" width="7" height="7" rx="1.5"/><rect x="13.5" y="3.5" width="7" height="7" rx="1.5"/><rect x="3.5" y="13.5" width="7" height="7" rx="1.5"/><rect x="13.5" y="13.5" width="7" height="7" rx="1.5"/>',
}
ARROW = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M5 12h14M13 6l6 6-6 6"/></svg>'
EXTERNAL = '<svg viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="2" stroke-linecap="round" stroke-linejoin="round"><path d="M14 4h6v6M20 4l-9 9"/><path d="M18 14v5a1 1 0 0 1-1 1H5a1 1 0 0 1-1-1V7a1 1 0 0 1 1-1h5"/></svg>'


def _env(name):
    return os.environ.get(name) or DEFAULTS.get(name, "")


def _expand(value):
    """A value from apps.json with its {{VARIABLE}}s filled in (not escaped yet)."""
    return PLACEHOLDER.sub(lambda m: _env(m.group(1)), str(value))


def load_apps(base=HERE):
    """The apps, in order: apps.json, then each apps.d/*.json (in name order), merged by "key".

    Each file holds a list of apps. An entry whose key is already there updates that app (only
    the fields it gives), {"key": ..., "hidden": true} removes it, and a new key is added; "order"
    (a number, default the position) sorts the result. "enabled_if": VARIABLE keeps an app only
    when that variable is true (1/true/yes/on).
    """
    apps = {}
    files = [base / "apps.json", *sorted((base / "apps.d").glob("*.json"))]
    for path in files:
        if not path.is_file():
            continue
        entries = json.loads(path.read_text())
        if not isinstance(entries, list):
            raise TypeError(f"{path}: must be a JSON list of apps")
        for entry in entries:
            key = entry.get("key")
            if not key or not re.fullmatch(r"[a-z0-9][a-z0-9-]*", key):
                raise ValueError(
                    f"{path}: every app needs a key of lower case letters, digits and -"
                )
            if key in apps:
                apps[key].update(entry)
            else:
                apps[key] = {"order": len(apps) * 10, **entry}
    result = []
    for app in sorted(apps.values(), key=lambda a: a["order"]):
        if app.get("hidden"):
            continue
        cond = app.get("enabled_if")
        if cond and _env(cond).lower() not in TRUE:
            continue
        for field in ("label", "url"):
            if not app.get(field):
                raise ValueError(f"app {app['key']}: {field} is required")
        result.append(app)
    return result


def _icon(app, cls=""):
    inner = ICONS.get(app.get("icon") or "app", app.get("icon") or ICONS["app"])
    return (
        f'<svg{cls} viewBox="0 0 24 24" fill="none" stroke="currentColor" stroke-width="1.8" '
        f'stroke-linecap="round" stroke-linejoin="round">{inner}</svg>'
    )


def _accent(app):
    accent = app.get("accent") or "ion"
    value = f"var(--{accent})" if accent in ACCENTS else accent
    return html.escape(f"--accent: {value}")


def _attrs(app):
    """The attributes the cards and the sidebar share: href, role and the shell behaviour."""
    e = html.escape
    out = f'href="{e(_expand(app["url"]))}" data-app="{e(app["key"])}"'
    role = _expand(app.get("role", ""))
    if role:
        out += f' data-role="{e(role)}"'
    return out


def _needs(role):
    return f"needs {'an' if role.endswith('*') else 'the'} {role} role"


def render_cards(apps):
    e = html.escape
    out = []
    for app in apps:
        role = _expand(app.get("role", ""))
        lock = f' <span class="lock">· {e(_needs(role))}</span>' if role else ""
        tool = (
            f'\n        <span class="tool">{e(_expand(app["tool"]))}</span>'
            if app.get("tool")
            else ""
        )
        desc = (
            f"\n      <p>{e(_expand(app['description']))}</p>"
            if app.get("description")
            else ""
        )
        card = (
            f'    <a class="app" style="{_accent(app)}" {_attrs(app)}>\n'
            f'      <span class="icon">{_icon(app)}</span>\n'
            f"      <div>\n        <h2>{e(_expand(app['label']))}</h2>{tool}\n      </div>{desc}\n"
            f'      <span class="go">Open {ARROW}{lock}</span>\n'
            "    </a>\n"
        )
        alt = app.get("alt")
        if alt:
            alt_role = f' data-role="{e(role)}"' if role else ""
            title = f' title="{e(_expand(alt["title"]))}"' if alt.get("title") else ""
            card = (
                '    <div class="app-wrap">\n'
                + card
                + f'    <a class="alt" href="{e(_expand(alt["url"]))}" target="_blank" rel="noopener"{alt_role}{title}>'
                + f"{e(_expand(alt.get('label', 'Open')))}\n      {EXTERNAL}</a>\n"
                + "    </div>\n"
            )
        out.append(card)
    return "\n".join(out)


def render_nav(apps):
    e = html.escape
    out = []
    for app in apps:
        label = e(_expand(app["label"]))
        extra = ""
        if app.get("also"):
            extra += f' data-also="{e(_expand(app["also"]))}"'
        # an app with a session of its own (pgAdmin): the shell never reloads it or watches its calls
        if app.get("own_session"):
            extra += " data-own-session"
        # the app opened as a page redirects into the shell anyway (Prefect): pop out the shell
        if app.get("shell_popout"):
            extra += " data-shell-popout"
        out.append(
            '    <div class="row">\n'
            f'      <a class="item" style="{_accent(app)}" {_attrs(app)}{extra} title="{label}">\n'
            f"        {_icon(app)}\n"
            f'        <span class="label">{label}</span>\n'
            "      </a>\n"
            f'      <button class="pop" type="button" title="Open {label} in its own tab" '
            f'aria-label="Open {label} in its own tab">{EXTERNAL}</button>\n'
            "    </div>"
        )
    return "\n".join(out)


def background_path():
    """The homepage background (HOMEPAGE_BACKGROUND) if it is a file inside the themes folder."""
    name = os.environ.get("HOMEPAGE_BACKGROUND", "")
    if not name:
        return None
    path = (THEMES / name).resolve()
    if THEMES.resolve() not in path.parents or not path.is_file():
        return None
    return path


def _render(name, generated):
    def fill(m):
        if m.group(1) in generated:
            return generated[m.group(1)]
        return html.escape(_env(m.group(1)))

    return PLACEHOLDER.sub(fill, (HERE / name).read_text()).encode()


# The shell signs in again through /oauth2/start?rd=/home/renewed, in a hidden frame (still signed
# in to Keycloak) or a popup (the sign-in page). This page tells the shell it worked.
RENEWED = b"""<!doctype html>
<html lang="en"><head><meta charset="utf-8"><title>Signed in</title></head>
<body style="background:#03050d;color:#e9edf7;font-family:system-ui,sans-serif;padding:24px">
<p>You are signed in. <a href="/" style="color:#7cc4ff">Back to the platform</a></p>
<script>
(function () {
  var shell = window.opener || (window.parent !== window ? window.parent : null);
  if (!shell) return;
  shell.postMessage("platform-session-renewed", location.origin);
  if (window.opener) window.close();
})();
</script>
</body></html>
"""

APPS = load_apps()
BACKGROUND = background_path()
GENERATED = {
    "APP_CARDS": render_cards(APPS),
    "SHELL_NAV": render_nav(APPS),
    "BACKGROUND_LAYER": '<div class="launch" aria-hidden="true"></div>'
    if BACKGROUND
    else "",
}
PAGES = {
    "/": _render("shell.html", GENERATED),
    "/home/": _render("index.html", GENERATED),
    "/home/renewed": RENEWED,
}
FAVICON = (HERE / "favicon.svg").read_bytes()
# the apps may be framed by the shell (same origin), nothing else may frame these pages
HTML_HEADERS = {"Content-Security-Policy": "frame-ancestors 'self'"}


class Handler(BaseHTTPRequestHandler):
    server_version = "homepage"

    def _send(
        self,
        status,
        body=b"",
        content_type="text/plain",
        cache="no-cache",
        headers=None,
    ):
        self.send_response(status)
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.send_header("Content-Type", content_type)
        self.send_header("Content-Length", str(len(body)))
        self.send_header("Cache-Control", cache)
        self.send_header("X-Content-Type-Options", "nosniff")
        self.end_headers()
        if self.command != "HEAD":
            self.wfile.write(body)

    def do_GET(self):
        path = self.path.split("?", 1)[0]
        if path in PAGES:
            return self._send(
                200, PAGES[path], "text/html; charset=utf-8", headers=HTML_HEADERS
            )
        if path.startswith("/app/"):
            return self._send(
                200, PAGES["/"], "text/html; charset=utf-8", headers=HTML_HEADERS
            )
        if path in ("/home", "/index.html"):
            return self._send(301, headers={"Location": "/home/"})
        if path == "/background.jpg" and BACKGROUND:
            return self._send(
                200, BACKGROUND.read_bytes(), "image/jpeg", "public, max-age=86400"
            )
        if path in ("/favicon.svg", "/favicon.ico"):
            return self._send(200, FAVICON, "image/svg+xml", "public, max-age=86400")
        if path == "/health":
            return self._send(200, b"ok")
        return self._send(404, b"not found")

    do_HEAD = do_GET

    def log_message(self, format, *args):  # name must match the base class
        pass


if __name__ == "__main__":
    ThreadingHTTPServer(("0.0.0.0", LISTEN_PORT), Handler).serve_forever()
