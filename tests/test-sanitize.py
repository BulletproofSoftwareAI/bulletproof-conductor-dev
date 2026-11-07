#!/usr/bin/env python3
"""test-sanitize.py — regression tests for scripts/lib/sanitize.py.

The headline case is the repo-only fix 99a8d6c: a quoted secret that contains
spaces must be redacted in full. A bare `\\S+` value match stops at the first
space, so `SECRET_KEY="my secret value"` used to redact only `"my` and print
the rest of the secret in clear text.

All values below are obviously fake fixtures.

Run: python3 tests/test-sanitize.py   (exit 0 = all pass)
"""

import os
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
SANITIZE = os.path.join(HERE, "..", "scripts", "lib", "sanitize.py")
sys.path.insert(0, os.path.dirname(SANITIZE))

from sanitize import sanitize  # noqa: E402

FAILS = 0


def check(name, raw, must_not_contain, must_contain=()):
    """Assert on sanitize(raw). Prints only the case name, never the output."""
    global FAILS
    out = sanitize(raw)
    leaked = sum(1 for s in must_not_contain if s in out)
    missing = sum(1 for s in must_contain if s not in out)
    if leaked or missing:
        FAILS += 1
        print(f"FAIL {name}: {leaked} fragment(s) leaked, {missing} expected marker(s) missing")
    else:
        print(f"PASS {name}")


# 1. Multi-word double-quoted secret: every word must be gone.
check(
    "double-quoted multi-word secret is fully redacted",
    'SECRET_KEY="correct horse battery staple"\n',
    must_not_contain=("correct", "horse", "battery", "staple"),
    must_contain=("SECRET_KEY=[REDACTED]",),
)

# 2. Multi-word single-quoted secret.
check(
    "single-quoted multi-word secret is fully redacted",
    "DB_PASSWORD='open sesame please'\n",
    must_not_contain=("open", "sesame", "please"),
    must_contain=("DB_PASSWORD=[REDACTED]",),
)

# 3. Spaces around '=' and a quoted value with internal spaces.
check(
    "spaced assignment with quoted multi-word value",
    'API_TOKEN = "tok one two"\n',
    must_not_contain=("tok one", "one two", "two"),
    must_contain=("[REDACTED]",),
)

# 4. Text after the closing quote is preserved (the quoted form must not
#    swallow the rest of the line).
check(
    "trailing text after a quoted secret survives",
    'SECRET="a b c" # rotate quarterly\n',
    must_not_contain=('"a b c"', " b c"),
    must_contain=("SECRET=[REDACTED]", "# rotate quarterly"),
)

# 5. Unquoted single-word secrets are still redacted (no regression).
check(
    "bare single-word secret is redacted",
    "GITHUB_TOKEN=fake_examplevalue123\n",
    must_not_contain=("fake_examplevalue123",),
    must_contain=("GITHUB_TOKEN=[REDACTED]",),
)

# 6. Two assignments on separate lines are each redacted; the quoted match
#    never spans a newline.
check(
    "quoted match does not cross lines",
    'PASSWORD="first secret"\nNOTE=keep me\nTOKEN="second secret"\n',
    must_not_contain=("first secret", "second secret"),
    must_contain=("NOTE=keep me",),
)

# 7. Bearer tokens and emails (pre-existing behaviour).
check(
    "bearer token and email are redacted",
    "Authorization: Bearer abc.def-ghi\nmail me at someone@example.com\n",
    must_not_contain=("abc.def-ghi", "someone@example.com"),
)

# 8. Restricted classification short-circuits to the skip sentinel.
check(
    "restricted marker yields __SKIP__",
    "This is T3-Restricted material\n",
    must_not_contain=("material",),
    must_contain=("__SKIP__",),
)

# 9. End to end through the CLI the ingest script actually calls (stdin->stdout).
proc = subprocess.run(
    [sys.executable, SANITIZE],
    input='SECRET_KEY="my secret value"\n',
    capture_output=True,
    text=True,
    check=False,
)
if proc.returncode == 0 and "secret value" not in proc.stdout and "[REDACTED]" in proc.stdout:
    print("PASS CLI redacts a multi-word quoted secret end to end")
else:
    FAILS += 1
    print(f"FAIL CLI: rc={proc.returncode}")

print(f"{'FAIL' if FAILS else 'OK'}: {FAILS} failure(s)")
sys.exit(1 if FAILS else 0)
