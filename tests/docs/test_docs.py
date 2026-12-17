"""The docs keep up with the code: every setting is in the configuration reference, and every
hook point the scripts run is documented. Fast, no docker: `uv run --group test pytest tests/docs`."""

import re
from pathlib import Path

import pytest

ROOT = Path(__file__).resolve().parents[2]
DOCS = ROOT / "docs"
SETTINGS_FILES = [
    "env/shared.env",
    "env/shared.variables.env",
    "env/platform.env",
    "env/platform.variables.env",
    "apps/hello/app.env",
    "apps/hello/app.variables.env",
]
SETTING = re.compile(r"^\s*(?:export\s+)?([A-Za-z_][A-Za-z0-9_]*)=", re.MULTILINE)


def _settings(path):
    return sorted(set(SETTING.findall((ROOT / path).read_text())))


@pytest.mark.parametrize("path", SETTINGS_FILES)
def test_every_setting_is_in_the_configuration_reference(path):
    reference = (DOCS / "configuration.md").read_text()
    missing = [name for name in _settings(path) if f"`{name}`" not in reference]
    assert not missing, f"{path}: add these to docs/configuration.md: {missing}"


def test_every_hook_point_is_documented():
    customising = (DOCS / "customising.md").read_text()
    points = set()
    for script in [*ROOT.glob("*.sh"), *(ROOT / "deploy" / "scripts").glob("*.sh")]:
        for name in re.findall(r'run_hook "\$[A-Z_]+" "?([a-z$-][^"\s]*)"?', script.read_text()):
            points.add(name.replace("$APP", "<app>"))
    assert {"pre-start", "post-start", "post-install-platform", "app-<app>-stage1"} <= points, points
    points.add("keycloak")  # sourced by config/keycloak/kc-admin.sh
    missing = [p for p in sorted(points) if f"`{p}`" not in customising]
    assert not missing, f"add these hooks to docs/customising.md: {missing}"


def test_docs_pages_are_all_in_the_nav():
    nav = (ROOT / "mkdocs.yml").read_text()
    missing = [p.name for p in DOCS.glob("*.md") if p.name not in nav]
    assert not missing, missing


def test_deploy_tests_never_put_a_password_on_a_command_line():
    """`-e PGPASSWORD=...` puts the secret in every process listing: use run_container(env=...)."""
    pattern = re.compile(r"""["']-e["']\s*,\s*f?["'][A-Za-z_]*(PASSWORD|SECRET|TOKEN|KEY|AUTH)[A-Za-z_]*=""")
    offenders = [
        str(path.relative_to(ROOT))
        for path in (ROOT / "tests" / "deploy").rglob("*.py")
        if pattern.search(path.read_text())
    ]
    assert not offenders, f"secret passed as -e NAME=value (use run_container env=): {offenders}"
