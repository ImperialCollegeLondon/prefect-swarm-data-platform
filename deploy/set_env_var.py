#!/usr/bin/env python3
"""Set KEY=VALUE in a settings file, for deploy workflows that write an environment's settings.

    python3 deploy/set_env_var.py FILE KEY            # the value of the environment variable KEY
    python3 deploy/set_env_var.py FILE KEY VALUE
    POSTGRES_PASSWORD=... python3 deploy/set_env_var.py deploy/envs/production/platform POSTGRES_PASSWORD

FILE gets .env appended unless it ends with it, and is created (with its folder, readable by its
owner only) if missing. An existing KEY=... line is replaced, otherwise the line is appended. An
empty value (an unset GitHub variable) changes nothing, so the file's default stays.

The files are sourced by bash (lib/env.sh), so the value is written so bash reads it back exactly:
plain values (letters, digits and -_.:/,+@%=) as they are, anything else in single quotes, with
any ' inside escaped. Nothing in a value is ever expanded or run when the file is sourced. A
value already wrapped in a pair of quotes ("..." or '...') has them taken off first, as bash
would have done.
Pass secrets through the workflow's env: and leave VALUE out, so the secret is read from the
environment and is never on a command line (where other users of the machine could see it in
ps); never ${{ secrets.X }} inline in the script. The value is never printed. Python 3.6+.
"""

import os
import re
import sys
from pathlib import Path

KEY = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
PLAIN = re.compile(r"[-A-Za-z0-9_.:/,+@%=]+")


def quote(value: str) -> str:
    """The value as bash reads it back, literally."""
    if len(value) >= 2 and value[0] == value[-1] and value[0] in "'\"":
        value = value[1:-1]
    if PLAIN.fullmatch(value):
        return value
    return "'" + value.replace("'", "'\\''") + "'"


def set_env_var(filename: str, key: str, value: str) -> str:
    """Set key in the file; returns what happened ("set", "updated" or "skipped")."""
    if not filename:
        raise ValueError("a file name is required")
    if not KEY.fullmatch(key):
        raise ValueError(f"{key!r} is not a valid variable name")
    if not value:
        return "skipped"
    if "\n" in value or "\r" in value:
        raise ValueError(f"the value of {key} has a line break, which the settings files cannot hold")

    path = Path(filename if filename.endswith(".env") else f"{filename}.env")
    path.parent.mkdir(parents=True, exist_ok=True)
    line = f"{key}={quote(value)}\n"

    lines = path.read_text().splitlines(keepends=True) if path.exists() else []
    found = False
    for i, existing in enumerate(lines):
        if re.match(rf"\s*(export\s+)?{key}=", existing):
            lines[i] = line
            found = True
    if not found:
        if lines and not lines[-1].endswith("\n"):
            lines[-1] += "\n"
        lines.append(line)
    fd = os.open(str(path), os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o600)
    with os.fdopen(fd, "w") as f:
        f.write("".join(lines))
    path.chmod(0o600)
    return "updated" if found else "set"


def main(argv):
    # no VALUE: the environment variable of the same name
    if len(argv) == 3:
        argv = list(argv) + [os.environ.get(argv[2], "")]
    if len(argv) != 4:
        print(__doc__.strip().splitlines()[0])
        print("usage: set_env_var.py FILE KEY [VALUE]")
        return 2
    _, filename, key, value = argv
    try:
        result = set_env_var(filename, key, value)
    except ValueError as e:
        print(f"ERROR: {e}", file=sys.stderr)
        return 1
    if result == "skipped":
        print(f"{key} has no value, left as it is in {filename}")
    else:
        print(f"{result.capitalize()} {key} in {filename}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv))
