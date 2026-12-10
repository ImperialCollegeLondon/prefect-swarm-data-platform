"""test_04: the pre-deploy DB backup (db_backup.sh) really runs when not skipped.

Exercises the SKIP_BACKUP gate both ways against the live platform from test_01:
  * SKIP_BACKUP=1            -> the script skips and writes nothing
  * SKIP_BACKUP removed (=0) -> a real backup .sql.gz is produced

Runs the actual deploy/scripts/db_backup.sh (copied onto the target, since the deploy
excludes it from the app dir) with the env sourced exactly as the install scripts do.
"""

from pathlib import Path

import pytest
from helpers import swarm

pytestmark = pytest.mark.order(4)

REPO_ROOT = Path(__file__).resolve().parents[2]
DB_BACKUP_SH = REPO_ROOT / "deploy" / "scripts" / "db_backup.sh"
REMOTE_SCRIPT = "/opt/db_backup_test.sh"


def _require_platform(target):
    if not swarm.platform_is_deployed(target.target, target.config["project"]):
        pytest.fail("platform stack not present - test_01_platform must run before test_04")


@pytest.mark.timeout(300)
def test_db_backup_runs_when_not_skipped(target):
    _require_platform(target)
    t, cfg = target.target, target.config
    swarm.assert_db_queryable(t, cfg)  # db must be up for a backup to be possible

    app_dir = f"{cfg['raw']['PLATFORM_SHARED_STORAGE_ON_HOST']}/app"
    backup_dir = cfg["raw"]["POSTGRES_BACKUP_FOLDER_ON_HOST"]

    # The deploy excludes db_backup.sh from the app dir, so put the real script on the target.
    t.exec("bash", "-c", f"cat > {REMOTE_SCRIPT} && chmod +x {REMOTE_SCRIPT}",
           stdin=DB_BACKUP_SH.read_text())

    def run_backup(skip):
        # Load the deployed platform settings exactly as the install scripts do, then run it.
        return t.exec(
            "bash", "-c",
            f"cd {app_dir} && source lib/env.sh && load_env . ci platform "
            f"&& SKIP_BACKUP={skip} bash {REMOTE_SCRIPT}",
            timeout=180,
        )

    def backup_count():
        out = t.exec("bash", "-c", f"find {backup_dir} -name '*.sql.gz' 2>/dev/null | wc -l")
        return int((out.stdout or "0").strip() or 0)

    # Clean slate.
    t.exec("bash", "-c", f"rm -rf {backup_dir}/* 2>/dev/null || true")

    # 1. SKIP_BACKUP=1 -> the gate skips and nothing is written.
    skipped = run_backup(1)
    assert "Skipping backup" in (skipped.stdout or "") + (skipped.stderr or ""), \
        "expected db_backup.sh to report skipping when SKIP_BACKUP=1"
    assert backup_count() == 0, "a backup was written even though SKIP_BACKUP=1"

    # 2. SKIP_BACKUP removed (=0) -> a real backup .sql.gz must be produced.
    produced = run_backup(0)
    assert backup_count() > 0, (
        f"no backup .sql.gz produced under {backup_dir} when SKIP_BACKUP=0\n"
        f"--- stdout ---\n{produced.stdout}\n--- stderr ---\n{produced.stderr}"
    )
