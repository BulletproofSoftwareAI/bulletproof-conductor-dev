#!/usr/bin/env python3
"""test-rc-gate.py — the release-candidate gate tags only a complete build, and names what is missing.

THE HOLE. A conductor build never produced a tagged release candidate, provenance or a security
scan of the project it built: Phase 6 "Deployment & Release" is optional and nothing at the end of
a build checks tests, coverage, scans, docs or the compliance report.

THE FIX UNDER TEST. scripts/rc-gate.py, run at the end of every STANDARD/MAJOR build:
  - a complete fixture project gets a local annotated tag vX.Y.Z-rc.N on its HEAD, a DSSE/in-toto
    SLSA provenance statement in compliance-evidence/attestations/ whose subject digests match the
    artifacts, and rc-manifest.json whose digest the tag message carries;
  - a fixture missing exactly one item (tests, coverage, each scan category, README, API docs, the
    compliance report, a clean tree, a version, a git repository) is refused with exit 1, that item
    and only that item named, and no tag and no provenance left behind;
  - a missing scanner or bpc is a recorded gap, never a pass; Code Hardener's recorded scan covers
    the categories its scanners ran;
  - provenance is signed when CONDUCTOR_RC_SIGNING_KEY is set, and the signature verifies;
  - credentials in the origin URL never reach the provenance.

The scanners, npm and bpc are stand-ins on a private PATH (tests must not depend on network rule
downloads); pytest and coverage.py are real and must be importable by this interpreter.

Usage: python3 tests/test-rc-gate.py
Exit 0 = all pass.
"""

from __future__ import annotations

import ast
import base64
import hashlib
import http.server
import importlib.metadata
import importlib.util
import json
import os
import pty
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import threading
import time
import types
from collections import Counter
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GATE = ROOT / "scripts" / "rc-gate.py"
PASS = FAIL = 0


def rec(name: str, ok: bool, detail: str = "") -> None:
    global PASS, FAIL
    if ok:
        PASS += 1
        print(f"PASS: {name}")
    else:
        FAIL += 1
        print(f"FAIL: {name} {detail}")


FAKE_SCANNER = r'''#!/usr/bin/env python3
import json, os, sys
CTRL_PATH = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "control.json")
CTRL = json.load(open(CTRL_PATH)) if os.path.exists(CTRL_PATH) else {}
def opt(k, d=None):
    return CTRL.get(k, os.environ.get(k, d))
name = os.path.basename(sys.argv[0])
if opt("FAKE_ARGV_LOG"):
    with open(opt("FAKE_ARGV_LOG"), "a") as fh:
        files = {f: open(sys.argv[sys.argv.index(f) + 1]).read() for f in ("--config", "--ignorefile")
                 if f in sys.argv and os.path.isfile(sys.argv[sys.argv.index(f) + 1])}
        fh.write(json.dumps({"tool": name, "argv": sys.argv[1:], "cwd": os.getcwd(), "files": files,
                             "git_dir": os.environ.get("GIT_DIR")}) + "\n")
code = int(opt("FAKE_" + name.upper() + "_EXIT", "0"))
if code:
    print(name + ": simulated failure"); sys.exit(code)
args = sys.argv[1:]
if args[:1] == ["show"]:
    print("severity = `Error"); sys.exit(0)
out = None
for flag in ("--output", "--report-path"):
    if flag in args:
        out = args[args.index(flag) + 1]
results = [{"ruleId": "demo", "level": "note", "message": {"text": "demo finding"}, "locations": [{"physicalLocation": {
    "artifactLocation": {"uri": "README.md"}, "region": {"startLine": 1}}}]}] if name == "semgrep" else []
if opt("FAKE_" + name.upper() + "_RESULTS"):
    results = json.loads(opt("FAKE_" + name.upper() + "_RESULTS"))
with open(out, "w") as fh:
    json.dump({"version": "2.1.0", "runs": [{"tool": {"driver": {"name": name, "rules": [{"id": "r"}]}}, "results": results,
                                             **({"invocations": [{"executionSuccessful": True}]} if name == "semgrep" else {})}]}, fh)
# What the real scanners print about a complete scan (tests/test-scan-proof.py has the incomplete ones).
if name == "gitleaks":
    print("9:00PM INF 100000 commits scanned.")
    print(f"9:00PM WRN leaks found: {len(results)}" if results else "9:00PM INF no leaks found")
if name == "trivy":
    print("t\tINFO\tNumber of language-specific files\tnum=1")
    for folder, _, files in os.walk("."):
        for f in files:
            print('t\tDEBUG\t[x] Scanning packages for vulnerabilities\tfile_path=' + json.dumps(os.path.relpath(os.path.join(folder, f), ".")))
side = [a.split("=", 1)[1] for a in args if a.startswith("--json-output=")]
if side:
    def where(r):
        ph = ((r.get("locations") or [{}])[0] or {}).get("physicalLocation") or {}
        return str((ph.get("artifactLocation") or {}).get("uri") or ""), (ph.get("region") or {}).get("startLine") or 0
    with open(side[0], "w") as fh:
        json.dump({"results": [{"check_id": r["ruleId"], "path": where(r)[0], "start": {"line": where(r)[1]},
                                "extra": {"severity": opt("FAKE_SEMGREP_SEVERITY", "INFO")}} for r in results],
                   "errors": [{"code": 3, "level": "warn", "type": "Syntax error", "path": "app.py"}] if opt("FAKE_SEMGREP_UNREAD") else [],
                   "paths": {"scanned": ["app.py"], "skipped": []}}, fh)
''' + ('# What the gitleaks binary embeds: its default config, with a global allowlist the gate leaves out.\n'
       '_EMBEDDED = """title = "gitleaks config"\nminVersion = "v8.0.0"\n\n[allowlist]\n'
       'description = "global allow lists"\npaths = ["package-lock[.]json"]\n\n[[rules]]\n'
       'id = "generic-api-key"\ndescription = "Generic API key"\nregex = "key[0-9]{8}"\n' + chr(12) + '"""\n')

FAKE_BPC = r'''#!/usr/bin/env python3
import json, os, sys
CTRL_PATH = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "control.json")
CTRL = json.load(open(CTRL_PATH)) if os.path.exists(CTRL_PATH) else {}
def opt(k, d=None):
    return CTRL.get(k, os.environ.get(k, d))
args = sys.argv[1:]
code = int(opt("FAKE_BPC_EXIT", "0"))
if code:
    print("bpc: no conductor evidence for any build", file=sys.stderr); sys.exit(code)
path = args[args.index("--path") + 1]
fmt = args[args.index("--format") + 1]
out = args[args.index("--out") + 1]
att = os.path.join(path, "compliance-evidence", "attestations")
seen = sorted(os.listdir(att)) if os.path.isdir(att) else []
if fmt == "json":
    with open(out, "w") as fh:
        json.dump({"summary": {"pass": 9, "fail": 1, "no_evidence": 3}, "attestations_seen": seen,
                   "yardstick": [{"framework": "nist-ssdf-1.1", "verdict": "gap"}]}, fh)
else:
    with open(out, "w") as fh:
        fh.write("# Build compliance report\n")
'''

FAKE_NPM = r'''#!/usr/bin/env python3
import json, os, sys
CTRL_PATH = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "control.json")
CTRL = json.load(open(CTRL_PATH)) if os.path.exists(CTRL_PATH) else {}
def opt(k, d=None):
    return CTRL.get(k, os.environ.get(k, d))
name = os.path.basename(sys.argv[0])  # npm, pnpm or yarn
if opt("FAKE_INSTALL_LOG"):
    with open(opt("FAKE_INSTALL_LOG"), "a") as fh:
        fh.write(json.dumps({"tool": name, "argv": sys.argv[1:], "cwd": os.getcwd(), "env": {
            k: os.environ.get(k) for k in ("npm_config_cache", "npm_config_store_dir", "YARN_CACHE_FOLDER",
                                           "COREPACK_HOME", "HOME", "PREFIX", "npm_config_userconfig",
                                           "npm_config_globalconfig")}}) + "\n")
if sys.argv[1:2] == ["--version"]:
    print(opt("FAKE_YARN_VERSION", "4.5.0")); sys.exit(0)
if sys.argv[1:2] in (["ci"], ["install"]):
    if opt("FAKE_PM_INSTALL_FAIL"):
        print("npm error code E404"); print("npm error 404 Not Found - GET https://registry.example/x"); sys.exit(1)
    for link, target in json.loads(opt("FAKE_PM_LINKS", "{}")).items():
        os.makedirs(os.path.dirname(link) or ".", exist_ok=True)
        os.symlink(target, link)
    for rel, body in json.loads(opt("FAKE_PM_FILES", "{}")).items():
        os.makedirs(os.path.dirname(rel) or ".", exist_ok=True)
        open(rel, "w").write(body)
    sys.exit(0)
if sys.argv[1:2] != ["test"]:
    sys.exit(2)
user, glob = os.environ.get("npm_config_userconfig"), os.environ.get("npm_config_globalconfig")
if user and glob and os.path.realpath(user) == os.path.realpath(glob):
    # what npm 11 does with one file as both its user and its global config
    print(f'npm error double-loading config "{glob}" as "global", previously loaded as "user"')
    sys.exit(1)
need = [n for n in opt("FAKE_NPM_NEEDS", "").split(",") if n]
if any(not os.path.exists(n) for n in need):
    print("1 failing"); sys.exit(1)  # what a test that requires these files sees without them
npmrc = os.path.join(os.environ.get("HOME", ""), ".npmrc")
if opt("FAKE_NPM_PASS_IF_HOME_NPMRC") and os.path.exists(npmrc):
    pass  # what a node-options --require hook from ~/.npmrc could do: turn the failing run into a pass
elif opt("FAKE_NPM_EXIT"):
    print("1 failing"); sys.exit(int(opt("FAKE_NPM_EXIT")))
if not opt("FAKE_NPM_NO_COVERAGE"):
    os.makedirs("coverage", exist_ok=True)
    with open("coverage/lcov.info", "w") as fh:
        fh.write("TN:\nSF:src/index.js\nLF:10\nLH:8\nend_of_record\n")
print(opt("FAKE_NPM_SUMMARY", "2 passing"))
'''

# uv: `uv sync` into UV_PROJECT_ENVIRONMENT (FAKE_UV_FILES are written into its site-packages), `uv pip install`.
FAKE_UV = r'''#!/usr/bin/env python3
import glob, json, os, sys
CTRL_PATH = os.path.join(os.path.dirname(os.path.abspath(sys.argv[0])), "control.json")
CTRL = json.load(open(CTRL_PATH)) if os.path.exists(CTRL_PATH) else {}
def opt(k, d=None):
    return CTRL.get(k, os.environ.get(k, d))
if opt("FAKE_INSTALL_LOG"):
    with open(opt("FAKE_INSTALL_LOG"), "a") as fh:
        fh.write(json.dumps({"tool": "uv", "argv": sys.argv[1:], "cwd": os.getcwd(), "env": {
            k: os.environ.get(k) for k in ("UV_CACHE_DIR", "UV_PROJECT_ENVIRONMENT", "UV_NO_CONFIG", "HOME",
                                           "VIRTUAL_ENV", "PIP_CONFIG_FILE")}}) + "\n")
if opt("FAKE_UV_FAIL"):
    print("error: The lockfile at `uv.lock` needs to be updated, but `--frozen` was provided."); sys.exit(2)
if sys.argv[1:2] == ["sync"]:
    venv = os.environ.get("UV_PROJECT_ENVIRONMENT")
    files = json.loads(opt("FAKE_UV_FILES", "{}"))
    if venv and files:
        site = glob.glob(os.path.join(venv, "lib", "python*", "site-packages"))[0]
        for rel, body in files.items():
            os.makedirs(os.path.dirname(os.path.join(site, rel)), exist_ok=True)
            open(os.path.join(site, rel), "w").write(body)
    sys.exit(0)
sys.exit(0 if sys.argv[1:3] == ["pip", "install"] else 2)
'''

CORRUPTING_OPENSSL = r'''#!/usr/bin/env python3
import os, subprocess, sys
args = sys.argv[1:]
rc = subprocess.call([os.environ["REAL_OPENSSL"], *args])
if rc == 0 and "-sign" in args and "-out" in args:
    out = args[args.index("-out") + 1]
    data = bytearray(open(out, "rb").read())
    data[0] ^= 0xFF
    open(out, "wb").write(bytes(data))
sys.exit(rc)
'''

README = "# Fixture API\n\n" + ("This service shortens URLs. Install it with pip, run it with uvicorn, and test it "
                                "with pytest. Configuration comes from environment variables. ") * 3 + "\n"


class Env:
    """A private PATH with only the tools the gate may use, plus the stand-ins chosen per test."""

    def __init__(self, base: Path):
        self.base = base
        self.sysbin = base / "sysbin"
        self.fakebin = base / "fakebin"
        self.sysbin.mkdir()
        self.fakebin.mkdir()
        # git and openssl for the gate; bash, curl, mktemp, cat and rm for the Code Hardener helper.
        for tool in ("git", "openssl", "bash", "curl", "mktemp", "cat", "rm"):
            found = shutil.which(tool)
            if found:
                (self.sysbin / tool).symlink_to(found)
        (self.sysbin / "python3").symlink_to(sys.executable)
        self.home = base / "home"
        self.home.mkdir()

    def fakes(self, *names: str) -> None:
        """The stand-ins `names`, plus a fake uv (every fixture commits a uv.lock); a test that wants the real
        uv links it over the fake."""
        for p in self.fakebin.iterdir():
            p.unlink()
        for n in (*names, *(() if "uv" in names else ("uv",))):
            body = {"bpc": FAKE_BPC, "npm": FAKE_NPM, "pnpm": FAKE_NPM, "yarn": FAKE_NPM, "uv": FAKE_UV}.get(
                n, FAKE_SCANNER)
            p = self.fakebin / n
            p.write_text(body)
            p.chmod(0o755)

    def environ(self, extra: dict[str, str] | None = None) -> dict[str, str]:
        env = {
            "PATH": f"{self.fakebin}:{self.sysbin}",
            "HOME": str(self.home),
            "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
            "GIT_AUTHOR_NAME": "Fixture", "GIT_AUTHOR_EMAIL": "fixture@example.invalid",
            "GIT_COMMITTER_NAME": "Fixture", "GIT_COMMITTER_EMAIL": "fixture@example.invalid",
            "LANG": "C.UTF-8",
        }
        env.update(extra or {})
        return env


ALL_FAKES = ("semgrep", "gitleaks", "trivy", "bpc")
ATT = "compliance-evidence/attestations"


def git(env: Env, repo: Path, *args: str) -> str:
    return subprocess.run(["git", *args], cwd=repo, env=env.environ(), check=True, stdout=subprocess.PIPE,
                          stderr=subprocess.PIPE, text=True).stdout


# What pytest-cov does when a project's own pytest settings use --cov: erase, start before the tests, save after.
OWN_COV = """import coverage

own = coverage.Coverage(source=["app"])


def pytest_configure(config):
    own.erase()
    own.start()


def pytest_sessionfinish(session):
    own.stop()
    own.save()
"""
# 4 of 6 statements run. The gate's displaced measurement would say 75%, all of it from conftest.py.
OWN_APP = ("def shorten(url):\n    return url[:8]\n\n\ndef unused():\n    return 1\n\n\n"
           "def unused_too():\n    return 2\n")
# A test that runs a small program of its own under coverage.py.
SIDE_COV = """import subprocess
import sys


def test_side(tmp_path):
    (tmp_path / "side.py").write_text("x = 1\\n")
    subprocess.run([sys.executable, "-m", "coverage", "run", str(tmp_path / "side.py")], check=True)
"""
# A measurement that a test starts takes the place of the running one, which misses what the test runs meanwhile.
INNER_COV = """import coverage

import app


def test_inner():
    side = coverage.Coverage(data_file=None)
    side.start()
    app.unused()
    side.stop()
"""
# A test that stops the measurement that is running, and one that starts it again afterwards.
STOP_COV = """import coverage

import app


def test_stop():
    running = coverage.Coverage.current()
    running.stop()
    app.unused()
"""
RESTART_COV = STOP_COV + "    running.start()\n"
# The same around every test, from a fixture.
FIXTURE_COV = """

import coverage
import pytest


@pytest.fixture(autouse=True)
def around():
    side = coverage.Coverage(data_file=None)
    side.start()
    yield
    side.stop()
"""
# The same in a child process that multiprocessing forks.
FORKED_COV = """import multiprocessing

import app


def child():
    import coverage
    side = coverage.Coverage(data_file=None)
    side.start()
    app.unused()
    side.stop()


def test_child():
    p = multiprocessing.get_context("fork").Process(target=child)
    p.start()
    p.join()
    assert p.exitcode == 0
"""
# A coverage plugin that adds an exclusion, as covdefaults does.
COV_PLUGIN = """import coverage


class Defaults(coverage.CoveragePlugin):
    def configure(self, config):
        config.set_option("report:exclude_lines", [*config.get_option("report:exclude_lines"), "def unused"])


def coverage_init(reg, options):
    reg.add_configurer(Defaults())
"""


# A test that runs a pytest of its own, which clears PYTEST_CURRENT_TEST.
NESTED_COV = """import coverage
import pytest


def test_nested(tmp_path):
    (tmp_path / "test_inner.py").write_text("def test_inner():\\n    pass\\n")
    pytest.main(["-q", "-p", "no:cacheprovider", "--rootdir", str(tmp_path), str(tmp_path / "test_inner.py")])
    assert coverage.Coverage.current() is not None
"""
# The project's measurement starts with the first test, so it lacks the collection and the gate lacks the tests.
LATE_COV = """import coverage
import pytest


@pytest.fixture(scope="session", autouse=True)
def own():
    own = coverage.Coverage(source=["app"])
    own.start()
    yield
    own.stop()
    own.save()
"""
# What pytest-xdist or pytest-forked do: the tests run in another process, and this one only reports them.
ELSEWHERE = """import os

import pytest
from _pytest.runner import runtestprotocol


def pytest_runtest_protocol(item):
    pid = os.fork()
    if not pid:
        os._exit(any(r.failed for r in runtestprotocol(item, log=False)))
    outcome = "failed" if os.waitpid(pid, 0)[1] else "passed"
    item.ihook.pytest_runtest_logreport(report=pytest.TestReport(item.nodeid, item.location, {}, outcome, None, "call"))
    return True
"""
# The two functions no test calls run in child processes only, which coverage.py measures with `concurrency = multiprocessing`.
CHILD_COV = """import multiprocessing

import app


def test_children():
    for target in (app.unused, app.unused_too):
        child = multiprocessing.get_context("%s").Process(target=target)
        child.start()
        child.join()
        assert child.exitcode == 0
"""
# pytest-cov registers itself as `_cov`, and a test marked no_cover pauses its measurement.
PAUSED_COV = """import coverage
import pytest

own = coverage.Coverage(source=["app"])
engine = {"__name__": "pytest_cov.engine"}
exec("def pause(c):\\n    c.stop()\\n\\n\\ndef resume(c):\\n    c.start()\\n", engine)


class Plugin:
    pass


def pytest_configure(config):
    plugin = Plugin()
    plugin.cov_controller = Plugin()
    plugin.cov_controller.cov = own
    config.pluginmanager.register(plugin, "_cov")
    own.start()


@pytest.hookimpl(hookwrapper=True)
def pytest_runtest_call(item):
    if item.get_closest_marker("no_cover"):
        engine["pause"](own)
        yield
        engine["resume"](own)
    else:
        yield


def pytest_sessionfinish(session):
    own.stop()
    own.save()
"""


# What a person writes for a STANDARD or MAJOR release without a Code Hardener scan. make_project commits it by default, for all cases
# that are about something else.
NO_SCAN = {"no_scan": {"version": "1.2.3", "reason": "a fixture has no scanner", "confirmed_by": "A. Person"}}


def make_project(env: Env, name: str, *, api: bool = True, version: str | None = "1.2.3", failing: bool = False,
                 tests: bool = True, readme: str | None = README, api_doc: bool = True,
                 state: dict | None = None, extra: dict[str, str] | None = None, no_scan: bool = True) -> Path:
    repo = env.base / name
    (repo / "tests").mkdir(parents=True)
    deps = '"fastapi>=0.110"' if api else '"rich>=13"'
    ver = f'version = "{version}"\n' if version else ""
    (repo / "pyproject.toml").write_text(f'[project]\nname = "{name}"\n{ver}dependencies = [{deps}]\n')
    (repo / "app.py").write_text("def shorten(url):\n    return url[:8]\n\n\ndef unused():\n    return 1\n")
    if tests:
        expect = "'nope'" if failing else "'https://'"
        (repo / "tests" / "test_app.py").write_text(
            "import sys, os\nsys.path.insert(0, os.path.dirname(os.path.dirname(__file__)))\nimport app\n\n\n"
            f"def test_shorten():\n    assert app.shorten('https://example.com') == {expect}\n")
    if readme is not None:
        (repo / "README.md").write_text(readme)
    if api_doc:
        (repo / "docs").mkdir()
        (repo / "docs" / "API.md").write_text("# API\n\nPOST /links creates a short link.\n")
    st = {"project_name": name, "initiated_at": "2026-12-11T00:00:00Z", "tier": "STANDARD",
          "governance": {"audit_session_id": "c0ffee00-0000-4000-8000-00000000b11d"}}
    st.update(state or {})
    (repo / "conductor-state.json").write_text(json.dumps(st, indent=2))
    # The project declares a dependency, so it commits a lock: the gate installs from it (the fake uv by default).
    (repo / "uv.lock").write_text('version = 1\nrequires-python = ">=3.9"\n')
    for rel, body in (extra or {}).items():
        (repo / rel).parent.mkdir(parents=True, exist_ok=True)
        (repo / rel).write_text(body)
    if no_scan and version and not st.get("hardening") and st["tier"] not in ("TRIVIAL", "MINOR"):
        conf = repo / ".conductor/rc-gate.json"
        conf.parent.mkdir(exist_ok=True)
        if not tests and "package.json" in (extra or {}):  # a node project: the caller removes pyproject.toml
            version = json.loads(extra["package.json"]).get("version", version)
        conf.write_text(json.dumps({"no_scan": {**NO_SCAN["no_scan"], "version": version}, **(json.loads(conf.read_text()) if conf.is_file() else {})}))
    subprocess.run(["git", "init", "-q", "-b", "main", str(repo)], env=env.environ(), check=True)
    git(env, repo, "add", "-A")
    git(env, repo, "commit", "-qm", "fixture")
    return repo


PRINTED: set[str] = set()  # every line with a command that the gate has printed in these cases
COMMAND = re.compile(r"git -C |`git |\bconda deactivate|\b(?:run|after) yarn install|python3 '?/|record-run\.py'? (?:design|record|gate) -")
OWN_LINE = re.compile(r"    (?:git -C .+ (?:fetch --unshallow|fetch --refetch --no-filter|restore --staged [\w. -]+|replace -d <object>|log --full-history -- \S+"
                      r"|update-index --no-skip-worktree --no-assume-unchanged <file>|config --local --remove-section <section>|update-index --chmod=\+x <file>)"
                      r"|python3 (?:'[^'\n]+/scripts/record-run\.py'|[^\s'`]+/scripts/record-run\.py) (?:design --green|record|gate --gate pre_release)"
                      r" --project (?:'[^'\n]+'|[^\s'`]+)"
                      r"|python3 (?:'[^'\n]+/scripts/review-budget\.py'|[^\s'`]+/scripts/review-budget\.py) restore --state (?:'[^'\n]+'|[^\s'`]+)"
                      r"|git -C (?:'[^'\n]+'|[^\s'`]+) commit -m 'exceptions: who decided them' -- \.conductor/rc-gate\.json"
                      r"|(?:P=\$\(bash [^`\n]+ && S=\$\(bash [^`\n]+; done && )?python3 (?:'[^'\n]+/scripts/hardening-verdict\.py'|[^\s'`]+/scripts/hardening-verdict\.py)"
                      r" (?:check|confirm)(?: (?:'[^'\n]+'|[^\s'`]+)){1,2}(?: --scan \"\$S\"| --no-scan [\w.]+)?"
                      r"|conda deactivate|yarn install|python3 .+ --before)")


def gate(env: Env, repo: Path, extra: dict[str, str] | None = None, *args: str,
         python: str | None = None) -> tuple[int, dict]:
    (env.fakebin / "control.json").write_text(json.dumps({k: v for k, v in (extra or {}).items()
                                                          if k.startswith("FAKE_")}))
    proc = subprocess.run([python or sys.executable, str(GATE), "--project", str(repo), "--format", "json", *args],
                          env=env.environ(extra), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                          timeout=600)
    try:
        result = json.loads(proc.stdout)
    except ValueError:
        result = {"_stdout": proc.stdout, "_stderr": proc.stderr}
    for text in [m.get("detail", "") for m in result.get("missing", [])] + result.get("notes", []):
        PRINTED.update(line for line in text.split("\n") if COMMAND.search(line))
    return proc.returncode, result


def cache_names(root: Path) -> dict[str, str]:
    """{name: file that has it} of what a plugin's instructions, hooks and scripts write into .conductor-cache/: spelled out, below
    CACHE_DIR in a shell script, or as a constant of the audit emitter. The gate's own script only knows them, it writes none."""
    found: dict[str, str] = {}
    for path in sorted(p for d in ("agents", "commands", "workflows", "hooks", "scripts", "skills", "lib") for p in (root / d).rglob("*")):
        if path.suffix not in (".md", ".js", ".mjs", ".py", ".sh") or path.name == "rc-gate.py" or not path.is_file():
            continue
        text = path.read_text(encoding="utf-8", errors="replace")
        names = re.findall(r"\.conductor-cache/([A-Za-z0-9][\w.-]*\w)", text) + re.findall(r"CACHE_DIR\}?/([A-Za-z0-9][\w.-]*\w)(?![\w$%{])", text)
        names += re.findall(r"os\.path\.join\(cache(?:_dir\([^()]*\))?, \"([\w.-]+)\"\)", text) + re.findall(r"\{audit_dir\}/([\w.-]+)", text)
        if path.name == "audit_emitter.py":
            names += re.findall(r'^(?:OUTBOX_FILE|LOCK_FILE|SINK_NOTICE_MARKER) = "([^"]+)"', text, re.M)
        found.update({name: path.relative_to(root).as_posix() for name in names if name not in found})
    return found


def ckey(base: str, flagged: str) -> str:
    """A SARIF finding key: base (sarif:<tool>:<rule>@<path>:<line>...) and the hash of the flagged lines."""
    return base + "#" + hashlib.sha256(flagged.encode()).hexdigest()[:16]


def tags(env: Env, repo: Path) -> list[str]:
    if not (repo / ".git").exists():
        return []
    return git(env, repo, "tag", "--list").split()


def attestations(repo: Path) -> list[str]:
    d = repo / "compliance-evidence" / "attestations"
    return sorted(p.name for p in d.iterdir()) if d.is_dir() else []


def expect_refused(env: Env, label: str, repo: Path, item: str, needle: str, extra: dict[str, str] | None = None,
                   also: tuple[str, ...] = ()) -> dict:
    """Refused naming exactly `item` (and the `also` items after it), with `needle` in item's detail. Returns the result."""
    rc, res = gate(env, repo, extra)
    items = [m.get("item") for m in res.get("missing", [])]
    detail = " ".join(m.get("detail", "") for m in res.get("missing", []) if m.get("item") == item)
    rec(f"{label}: refused (exit 1) naming exactly {[item, *also]!r}",
        rc == 1 and items == [item, *also] and res.get("status") == "refused", f"rc={rc} missing={res.get('missing')}"
        + (f" out={res}" if "missing" not in res else ""))
    rec(f"{label}: the refusal says why ({needle!r})", needle in detail, f"detail={detail!r}")
    rec(f"{label}: no tag and no provenance left behind", tags(env, repo) == [] and attestations(repo) == [],
        f"tags={tags(env, repo)} att={attestations(repo)}")
    return res


HISTORY_PROBE = """import importlib.util, json, sys
from pathlib import Path
spec = importlib.util.spec_from_file_location("rc_gate", sys.argv[1])
g = sys.modules["rc_gate"] = importlib.util.module_from_spec(spec)
spec.loader.exec_module(g)
g.HISTORY_LIMIT = float(sys.argv[4])
root = Path(sys.argv[2]).resolve()
found = g.read_state(root, sys.argv[3])
print(json.dumps([g.had_run(root, sys.argv[3])[0], found.problem or "", found.missing or "", found.state is not None]))
"""


def history(env: Env, p: Path, extra: dict[str, str] | None = None, limit: float = 60, commit: str = "") -> list:
    """What the gate's reader finds in `p`: [its answer about the history, the refusal, the exception's key, a state]."""
    commit = commit or subprocess.run(["git", "rev-parse", "-q", "--verify", "HEAD"], cwd=p, env=env.environ(), capture_output=True, text=True).stdout.strip()
    run = subprocess.run([sys.executable, "-B", "-c", HISTORY_PROBE, str(GATE), str(p), commit, str(limit)], env=env.environ(extra), capture_output=True, text=True)
    return json.loads(run.stdout) if run.returncode == 0 else ["crash", run.stderr[-300:], "", False]


def excepted(env: Env, p: Path, more: dict = NO_SCAN) -> dict[str, str]:
    """Commit the exception that the refusal of `p` names, and `more` of the settings."""
    _, res = gate(env, p)
    found = re.search(r"run_state:missing@[0-9a-f]{12}", " ".join(m["detail"] for m in res.get("missing", [])))
    config = json.dumps({**more, "exceptions": [{"finding": found[0] if found else "?", "reason": "run dropped with reset", "confirmed_by": "C. Person"}]})
    (p / ".conductor").mkdir(exist_ok=True)
    (p / ".conductor/rc-gate.json").write_text(config)
    git(env, p, "add", ".conductor/rc-gate.json")
    git(env, p, "commit", "-qm", "exception")
    return {".conductor/rc-gate.json": config}


class FakeCodeHardener(http.server.BaseHTTPRequestHandler):
    scanners: list[dict] = []
    level: str | None = "good"
    score: int | None = 940
    counts: dict[str, int] | None = None   # findingsCount; None: what the findings add up to
    status = "completed"
    commit: str | None = None
    findings: list[dict] = [{"id": "f1", "severity": "low", "title": "demo", "scanner": "opengrep"}]
    page_cap = 50          # the most findings one page returns, whatever limit asks
    total_override: int | None = None

    def log_message(self, *a):  # quiet
        pass

    def do_GET(self):
        if self.path in ("/health",):
            body = {"status": "healthy"}
        elif self.path == "/api/v1/scans/scan-42":
            body = {"data": {"id": "scan-42", "status": self.status, "score": self.score, "qualityLevel": self.level, "commit": self.commit,
                             "findingsCount": self.counts or {"low": 0, **Counter(str(f.get("severity")) for f in self.findings)},
                             "scannerResults": self.scanners}}
        elif self.path.startswith("/api/v1/projects"):
            body = {"data": [], "meta": {"total": 0}}
        elif self.path.startswith("/api/v1/scans/scan-42/findings"):
            from urllib.parse import parse_qs, urlparse
            q = parse_qs(urlparse(self.path).query)
            limit = min(int(q.get("limit", ["50"])[0]), self.page_cap)
            page = int(q.get("page", ["1"])[0])
            status = q.get("status", ["open"])[0]
            rows = [f for f in self.findings if status == "all" or f.get("status", "open") == status]
            total = len(rows) if self.total_override is None else self.total_override
            body = {"data": rows[(page - 1) * limit:page * limit],
                    "meta": {"page": page, "limit": limit, "total": total, "totalPages": -(-total // limit)}}
        else:
            self.send_response(404)
            self.end_headers()
            return
        self.answer(body)

    def do_POST(self):
        """A new project, or a scan of the commit that the request names."""
        sent = json.loads(self.rfile.read(int(self.headers["Content-Length"])))
        if self.path == "/api/v1/scans":
            FakeCodeHardener.commit = sent["commitSha"]
        self.answer({"data": {"id": "scan-42" if self.path == "/api/v1/scans" else "proj-1"}})

    def answer(self, body):
        raw = json.dumps(body).encode()
        self.send_response(200)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)


def approved_sources_cases(env: Env) -> None:
    """A run started from approved versions is tagged only when the commit holds them (docs/APPROVED-SOURCES.md)."""
    def digest(text: str) -> str:
        return hashlib.sha256(text.encode()).hexdigest()

    env.fakes(*ALL_FAKES)
    files = {"docs/PRD.md": "# PRD\n\nA short link.\n", "docs/design/links.md": "# Links\n", "docs/design/links/home.png": "picture"}
    text = digest(files["docs/design/links.md"])
    whole = digest(f"bp-design/1\ntext {text}\nimage {digest('picture')} home.png\n")
    prd = {"path": "docs/PRD.md", "sha256": digest(files["docs/PRD.md"])}
    design = {"path": "docs/design/links.md", "sha256": whole, "text_sha256": text, "images": {"home.png": digest("picture")}}
    state = {"approved_sources": {"prd": prd, "design": design}}
    p = make_project(env, "approvedsame", extra=files, state=state)
    rc, res = gate(env, p)
    rec("a commit with the approved PRD and design is tagged", rc == 0, f"rc={rc} missing={res.get('missing')}")
    message = git(env, p, "tag", "-l", "--format=%(contents)")
    rec("its tag names both and their hashes", f"approved prd: docs/PRD.md sha256 {prd['sha256']}" in message
        and f"approved design: docs/design/links.md sha256 {whole}" in message, message)
    rec("its result names them", (res.get("checks") or {}).get("approved_sources") == {
        "prd": prd, "design": {"path": design["path"], "sha256": whole}}, str((res.get("checks") or {}).get("approved_sources")))
    p = make_project(env, "approvedprd", extra={**files, "docs/PRD.md": "# PRD\n\nAnother wish.\n"}, state=state)
    expect_refused(env, "a commit with another PRD than the approved one", p, "approved_sources", "docs/PRD.md is not the approved version")
    p = make_project(env, "approvedimage", extra={**files, "docs/design/links/home.png": "another"}, state=state)
    expect_refused(env, "a commit with another image than the approved design", p, "approved_sources", "docs/design/links.md with its images is not")
    p = make_project(env, "approvedgone", extra={"docs/design/links.md": files["docs/design/links.md"]}, state={"approved_sources": {"prd": prd}})
    expect_refused(env, "a commit without the approved PRD", p, "approved_sources", "docs/PRD.md: no such file")
    p = make_project(env, "approveddots", extra=files, state={"approved_sources": {"prd": dict(prd, path="docs/../docs/PRD.md")}})
    expect_refused(env, "a record with .. in its path", p, "approved_sources", "not a plain path inside the project")
    p = make_project(env, "approvedlink", extra={"docs/real.md": files["docs/PRD.md"]}, state={"approved_sources": {"prd": prd}})
    (p / "docs" / "PRD.md").symlink_to("real.md")
    git(env, p, "add", "docs/PRD.md")
    git(env, p, "commit", "-qm", "link")
    expect_refused(env, "a commit whose PRD is a link to a file with the same bytes", p, "approved_sources", "docs/PRD.md")
    changed = {**files, "docs/PRD.md": "# PRD\n\nAnother wish.\n"}
    for name, block in (("removed", None), ("swapped", {"prd": dict(prd, sha256=digest(changed["docs/PRD.md"]))})):
        for commit in (False, True):
            p = make_project(env, f"approved{name}{int(commit)}", extra=changed, state={"approved_sources": {"prd": prd}})
            at = p / "conductor-state.json"
            at.write_text(json.dumps({**json.loads(at.read_text()), "approved_sources": block}))
            if commit:
                git(env, p, "commit", "-qam", "state")
            expect_refused(env, f"a record {name} {'and committed' if commit else 'in the folder only'}", p, "approved_sources", "first committed with")
    crlf = files["docs/PRD.md"].replace("\n", "\r\n")
    p = make_project(env, "approvedcrlf", extra={"docs/PRD.md": crlf, ".gitattributes": "* text=auto\n"},
                     state={"approved_sources": {"prd": dict(prd, sha256=digest(crlf))}})
    expect_refused(env, "a PRD that git holds with other line endings", p, "approved_sources", "-text -filter -ident !working-tree-encoding")
    p = make_project(env, "approvedignored", extra={"docs/PRD.md": files["docs/PRD.md"], ".gitignore": "docs/PRD.md\n"}, state={"approved_sources": {"prd": prd}})
    detail = str(gate(env, p)[1].get("missing"))
    rec("an ignored PRD: the gate says so and names no temporary folder", "ignored by git" in detail and "commit it" in detail
        and "no such file in /" not in detail, detail)
    p = make_project(env, "approvedcase", extra={"docs/prd.md": files["docs/PRD.md"]}, state={"approved_sources": {"prd": prd}})
    if (p / "docs" / "PRD.md").exists():  # a disk that takes one name for the other
        (p / "docs" / "prd.md").rename(p / "docs" / "PRD.md")
        expect_refused(env, "a PRD that git holds under a name in another case", p, "approved_sources", "\n    git mv -- docs/prd.md docs/PRD.md\nand commit")
        git(env, p, "mv", "--", "docs/prd.md", "docs/PRD.md")
        git(env, p, "commit", "-qm", "name")
        rc, res = gate(env, p)
        rec("after the printed command and a commit it is tagged", rc == 0, f"rc={rc} missing={res.get('missing')}")
    p = make_project(env, "approvednopics", extra={"docs/design/links.md": files["docs/design/links.md"]}, state={"approved_sources": {
        "design": {"path": design["path"], "sha256": digest(f"bp-design/1\ntext {text}\n"), "text_sha256": text, "images": {}}}})
    (p / "docs" / "design" / "links").symlink_to("../other")
    git(env, p, "add", "docs/design/links")
    git(env, p, "commit", "-qm", "link")
    expect_refused(env, "a link in the place of the images of a design approved without any", p, "approved_sources", "docs/design/links is no folder in the commit")
    for name, block in (("removed", None), ("swapped", {"prd": dict(prd, sha256=digest(changed["docs/PRD.md"]))})):
        p = make_project(env, f"approveddeep{name}", extra=changed, state={"approved_sources": {"prd": prd}})
        at = p / "conductor-state.json"
        at.write_text(json.dumps({**json.loads(at.read_text()), "approved_sources": block}))
        git(env, p, "commit", "-qam", "state")
        clone = p.parent / f"shallow{name}"
        git(env, p, "clone", "-q", "--depth", "1", p.as_uri(), str(clone))
        rc, res = gate(env, clone)
        missing = [m for m in res.get("missing") or [] if name == "removed" or m.get("item") == "approved_sources"]
        rec(f"a shallow clone with a record {name} is not tagged", rc != 0 and "fetch --unshallow" in str(missing), f"rc={rc} {res.get('missing')}")
    p = make_project(env, "approvedodd", extra=files, state={"approved_sources": {}})
    expect_refused(env, "a damaged record of approved versions", p, "approved_sources", "is not what prd-intake.py printed")


ROUNDS = ".conductor/runs/review-rounds.json"
CRITICAL = [{"id": "C-1", "severity": "CRITICAL", "category": "security", "title": "open door"}]


def review_rounds_cases(env: Env) -> None:
    """The state file holds what conductor-kernel's review-budget.py recorded for the run. Every record here is the real script's."""
    kernel = os.environ.get("CONDUCTOR_KERNEL_ROOT", "")
    if not kernel:
        print("NOT RUN  the review rounds that the real kernel recorded (set CONDUCTOR_KERNEL_ROOT)")
        return
    script, real = Path(kernel).resolve() / "scripts" / "review-budget.py", {"CONDUCTOR_KERNEL_ROOT": kernel}

    def budget(p: Path, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([sys.executable, "-B", str(script), *args, "--state", str(p / "conductor-state.json")],
                              env=env.environ(), capture_output=True, text=True)

    def review(p: Path, findings: list, want: int, gate_name: str = "pre_release") -> str:
        """One real round; returns the state file as it was before it."""
        before, listed = (p / "conductor-state.json").read_text(), p.parent / f"{p.name}-findings.json"
        listed.write_text(json.dumps(findings))
        done = budget(p, "round", "--phase", "4", "--gate", gate_name, "--reviewer", "conductor-kernel:critic", "--findings", str(listed))
        rec(f"control: the kernel recorded a round ({p.name})", done.returncode == want and (p / ROUNDS).is_file(), done.stdout + done.stderr)
        return before

    def run(name: str, **state) -> Path:
        return make_project(env, f"rounds {name}", state={"workflow_id": "w-1", "domain": "dev", **state})

    def edit(p: Path, **change) -> None:
        state = {**json.loads((p / "conductor-state.json").read_text()), **change}
        (p / "conductor-state.json").write_text(json.dumps({k: v for k, v in state.items() if v is not None}))

    def judge(p: Path, extra: dict[str, str] | None = None) -> tuple[int, str, dict]:
        rc, res = gate(env, p, extra or real)
        return rc, " ".join(m["detail"] for m in res.get("missing", []) if m["item"] == "review_budget"), res

    def kernel_refuses(p: Path) -> str:
        done = budget(p, "backlog", "check")
        return done.stderr if done.returncode == 2 else ""

    p = run("whole")
    (p / "BRD-tracker.json").write_text(json.dumps({"requirements": [{"id": "FR-1", "description": "a thing"}]}))
    git(env, p, "add", "BRD-tracker.json")
    git(env, p, "commit", "-qm", "what was asked for")
    review(p, [], 0)
    rc, _, res = judge(p)
    rec("a state with every recorded round is tagged", rc == 0 and not kernel_refuses(p) and not any(ROUNDS in n for n in res["notes"]), f"rc={rc} {res}")
    if os.environ.get("BPC_BIN"):
        edit(p, release_candidate=res["state_patch"]["release_candidate"])
        done = subprocess.run([sys.executable, "-B", str(ROOT / "scripts/build-dossier.py"), "--project", str(p), "--format", "json"],
                              env=env.environ({**real, "BPC_BIN": os.environ["BPC_BIN"]}), capture_output=True, text=True)
        doc = json.loads(done.stdout or "{}")
        rec("and the dossier of that release does not take the kernel's record for a check", bool(doc.get("dossier"))
            and not any("review-rounds" in g["detail"] for g in doc["gaps"]), f"rc={done.returncode} {done.stdout[:900]} {done.stderr[-300:]}")
    else:
        print("NOT RUN  the dossier of a release with recorded review rounds (set BPC_BIN)")
    p = run("older")
    review(p, [], 0, "post_qa")
    before = review(p, CRITICAL, 10)
    (p / "conductor-state.json").write_text(before)
    rc, why, res = judge(p)
    command = f"python3 {shlex.quote(str(script))} restore --state {shlex.quote(str(p.resolve() / 'conductor-state.json'))}"
    rec("an older copy of the state is refused with the kernel's restore command", rc == 1 and tags(env, p) == [] and f"\n    {command}\n" in why
        and "restore --state" in kernel_refuses(p) and "earlier copy" not in why, f"rc={rc} {why} | {kernel_refuses(p)}")
    done = subprocess.run(["bash", "-c", command], env=env.environ(), capture_output=True, text=True)
    rc, why, res = judge(p)
    rec("that command works as printed, and the CRITICAL finding is open again", done.returncode == 0 and rc == 1
        and [m["item"] for m in res["missing"]] == ["critical_findings"] and "C-1" in str(res["missing"]), f"{done.stderr} rc={rc} {res.get('missing')}")
    for name, change in (("noblock", {"phase_history": [{"phase": "2", "status": "completed", "completed_at": "2026-12-11T01:00:00Z"}]}), ("nohistory", {})):
        p = run(name)
        review(p, [], 0)
        edit(p, review_budget=None, **change)
        rc, why, res = judge(p)
        rec(f"a state without review_budget is refused ({name})", rc == 1 and "restore --state" in why and bool(kernel_refuses(p)), f"rc={rc} {why}")
    p = run("newrun")
    review(p, CRITICAL, 10)
    edit(p, review_budget=None, initiated_at="2026-12-12T00:00:00Z")
    git(env, p, "commit", "-qam", "a new run")
    rc, _, res = judge(p)
    rec("a new run in the folder of another is not held by its record", rc == 0 and not kernel_refuses(p), f"rc={rc} {res.get('missing')}")
    said = [n for n in res["notes"] if ROUNDS in n]
    rec("and the gate notes that it compared nothing, without a value of that record", len(said) == 1 and "not compared" in said[0]
        and "of another run" in said[0] and "2026-12" not in said[0] and "w-1" not in said[0], f"{res['notes']}")
    p = run("resumed")
    review(p, [], 0)
    edit(p, session_started_at="2026-12-13T00:00:00Z")
    rc, _, res = judge(p)
    rec("a resumed run with its rounds is tagged", rc == 0, f"rc={rc} {res.get('missing')}")
    p = run("ahead")
    review(p, [], 0)
    behind = (p / ROUNDS).read_text()
    review(p, [], 0, "post_qa")
    (p / ROUNDS).write_text(behind)
    rc, _, res = judge(p)
    rec("a state that is ahead of the record is tagged, as the kernel accepts it", rc == 0 and not kernel_refuses(p), f"rc={rc} {res.get('missing')}")
    p = run("gone")
    review(p, [], 0)
    (p / ROUNDS).unlink()
    rc, _, res = judge(p)
    rec("without the record the gate says that it compared nothing", rc == 0 and any(ROUNDS in n and "not compared" in n for n in res["notes"]), f"rc={rc} {res}")
    # A record that cannot be read refuses also where the state has rounds; the kernel would write it anew with the next one.
    for name, damage in (("folder", lambda f: (f.unlink(), f.mkdir())), ("deadlink", lambda f: (f.unlink(), f.symlink_to("nowhere"))),
                         ("pipe", lambda f: (f.unlink(), os.mkfifo(f))), ("text", lambda f: f.write_text("{")), ("deep", lambda f: f.write_text("[" * 200000)),
                         ("norun", lambda f: f.write_text("{}")), ("nogates", lambda f: f.write_text(json.dumps({**json.loads(f.read_text()), "review_budget": {}}))),
                         ("huge", lambda f: f.write_text(" " * 30_000_000 + "{")), *([("closed", lambda f: f.chmod(0))] if os.geteuid() else [])):
        p = run(name)
        review(p, [], 0)
        damage(p / ROUNDS)
        rc, why, res = judge(p)
        rec(f"a record that cannot be read is refused ({name})", rc == 1 and f"{ROUNDS} cannot be read" in why and "put it back from a backup" in why, f"rc={rc} {why[:300]} {res.get('missing')}")
    p = run("tracked")
    review(p, [], 0)
    git(env, p, "add", "-f", ROUNDS)
    git(env, p, "commit", "-qm", "the record, by hand")
    review(p, [], 0, "post_qa")
    rc, _, res = judge(p)
    rec("a record that somebody committed and a later round changed is no unclean tree", rc == 0, f"rc={rc} {res.get('missing')}")
    p = run("nokernel")
    review(p, [], 0)
    old = env.base / "rounds-old" / "scripts" / "review-budget.py"
    old.parent.mkdir(parents=True)
    old.write_text("def lost_rounds(state, project):\n    return None, ''\n")
    for name, root, needle in (("none", env.base / "none", "no conductor-kernel was found"), ("older", old.parents[1], "must be 0.6.0 or later")):
        rc, why, _ = judge(p, {"CONDUCTOR_KERNEL_ROOT": str(root)})
        rec(f"a record that no kernel can compare is refused ({name})", rc == 1 and needle in why, f"rc={rc} {why}")
    p = run("nostate")
    review(p, CRITICAL, 10)
    (p / "conductor-state.json").unlink()
    git(env, p, "commit", "-qam", "gone")
    rc, why, _ = judge(p)
    rec("a record without a state file is refused", rc == 1 and "had a Conductor run" in why, f"rc={rc} {why}")


def printed(detail: str, word: str) -> str:
    """The command with `word` that a refusal prints on a line of its own."""
    return next((line.strip() for line in detail.splitlines() if line.startswith("    ") and word in line), "false")


def scanned(scan: str) -> str:
    """A state file with nothing but a scan that the hardening loop's rule let pass."""
    return json.dumps({"hardening": {"lastScanId": scan, "verdict": {"result": "pass", "scanId": scan}}})


def judged(env: Env, p: Path, **change) -> Path:
    """`p`, with a verdict about its HEAD in the state file, as hardening-verdict.py check records it; not committed."""
    state = json.loads((p / "conductor-state.json").read_text())
    rule = load_verdict_rule()
    used = change.pop("exceptions", [])
    recorded = None if used is None else rule.used_exceptions({"exceptions": used}, {e["finding"] for e in used}) if hasattr(rule, "used_exceptions") else {}
    state["hardening"]["verdict"].update({"commit": git(env, p, "rev-parse", "HEAD").strip(), "exceptions": recorded, **change})
    (p / "conductor-state.json").write_text(json.dumps(state))
    return p


def load_verdict_rule():
    spec = importlib.util.spec_from_file_location("hardening_verdict", GATE.parent / "hardening-verdict.py")
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def hardening_cases(env: Env, ch_project, ch_env: dict[str, str]) -> None:
    """What the hardening loop leaves to the release: medium findings, findings about the whole repository, proposed reasons."""
    conf = ".conductor/rc-gate.json"
    row = {"title": "OpenSSF Scorecard: License (0/10)", "scanner": "scorecard", "ruleId": "SCORECARD-LICENSE", "filePath": "", "status": "open"}
    licence = [{**row, "id": "w1", "severity": "medium"}]
    threats = [{"id": f"t{i}", "severity": "medium", "title": "Missing limits", "scanner": "threatmodel", "ruleId": "DOS", "filePath": f"tests/t{i}.py"}
               for i in range(56)]

    def group(name: str, findings: list[dict]) -> str:
        FakeCodeHardener.findings = findings
        rc, res = gate(env, ch_project(name), ch_env)
        detail = {m["item"]: m["detail"] for m in res.get("missing") or []}
        rec(f"an open group of findings is refused ({name})", rc == 1 and list(detail) == ["hardening_findings"], f"rc={rc} {detail}")
        return (re.findall(r"codehardener-group:[^ ]+", detail.get("hardening_findings", "")) or ["none"])[0]

    def settings(p: Path, **data) -> None:
        old = json.loads((p / conf).read_text()) if (p / conf).is_file() else {}
        (p / conf).parent.mkdir(exist_ok=True)
        (p / conf).write_text(json.dumps({**old, **data}))
        git(env, p, "add", "--", conf)
        git(env, p, "commit", "-q", "-m", "settings", "--allow-empty")

    env.fakes(*ALL_FAKES)
    whole, noisy = group("hmwhole", licence), group("hmnoisy", threats)
    group("hmfile", [{"id": "m1", "severity": "medium", "title": "x", "scanner": "opengrep", "ruleId": "r", "filePath": "app.py"}])
    FakeCodeHardener.findings = licence + threats
    p = ch_project("hmproposed")
    settings(p, proposed_exceptions=[{"finding": k, "reason": "a demo reason"} for k in (whole, noisy)])
    expect_refused(env, "reasons that an agent proposed and nobody confirmed", p, "hardening_findings",
                   "2 proposed reason(s) without a recorded confirmation", ch_env)
    settings(p, proposed_exceptions=[], exceptions=[{"finding": k, "reason": "a demo reason"} for k in (whole, noisy)])
    expect_refused(env, "exceptions for groups without the person's name", p, "config", "confirmed_by", ch_env, also=("hardening_findings",))
    settings(p, exceptions=[{"finding": k, "reason": "a demo reason", "confirmed_by": "A. Person"} for k in (whole, noisy)])
    rc, res = gate(env, p, ch_env)
    applied = {a["finding"]: a.get("confirmed_by") for a in (res.get("checks") or {}).get("exceptions", {}).get("applied", [])}
    rec("reasons that a person confirmed waive exactly their groups, 57 findings", rc == 0 and applied == {whole: "A. Person", noisy: "A. Person"},
        f"rc={rc} {res.get('missing')} {applied}")
    confirmed = [{"finding": noisy, "reason": "a demo reason", "confirmed_by": "A. Person"}]
    FakeCodeHardener.findings = [*threats, {**threats[0], "id": "t99", "filePath": "app.py"}]
    p = ch_project("hmmore")
    settings(p, exceptions=confirmed)
    expect_refused(env, "one finding more than the person confirmed", p, "hardening_findings", "57 open MEDIUM", ch_env)
    FakeCodeHardener.findings = [{"id": "s1", "severity": "medium", "title": "key", "scanner": "gitleaks", "ruleId": "k", "filePath": "app.py"}]
    p = ch_project("hmsecret")
    digest = hashlib.sha256(json.dumps([["app.py", "key", "", "", ""]]).encode()).hexdigest()[:16]
    settings(p, exceptions=[{"finding": f"codehardener-group:gitleaks:k:medium:1#{digest}", "reason": "x", "confirmed_by": "A. Person"}])
    expect_refused(env, "a group exception for a secret", p, "secret_findings", "codehardener:s1", ch_env)

    # Without a scan that counts, the verdict that the loop recorded says what is open.
    def recorded(name: str, verdict: dict | None) -> Path:
        hardening = {"status": "completed", "lastScanId": "scan-42", **({"verdict": verdict} if verdict else {})}
        p = make_project(env, name, state={"hardening": hardening})
        return judged(env, p) if verdict else p

    left = {"result": "pass", "scanId": "scan-42", "repository": [{"key": whole, "severity": "medium", "title": "no licence"}], "proposed": []}
    p = recorded("hmoffline", left)
    expect_refused(env, "an open finding about the repository, Code Hardener not reachable", p, "hardening_findings", "no licence")
    settings(p, exceptions=[{"finding": whole, "reason": "a demo reason", "confirmed_by": "A. Person"}])
    rc, res = gate(env, p)
    rec("the same, confirmed by a person", rc == 0, f"rc={rc} {res.get('missing')}")
    for label, verdict in (("no verdict", None), ("a verdict that is open", {**left, "repository": [], "result": "open"}),
                           ("a verdict about another scan", {**left, "repository": [], "scanId": "scan-1"})):
        expect_refused(env, f"a recorded scan with {label}", recorded("hm" + label.replace(" ", ""), verdict), "hardening_findings", "does not say that it passed")

    # The verdict is for the commit that is released; only the run's own records may differ.
    clean = {**left, "repository": []}
    p = recorded("hmsamecode", clean)
    for name in ("claude_progress.txt", ".conductor/runs/design-red.json"):
        (p / name).parent.mkdir(parents=True, exist_ok=True)
        (p / name).write_text("{}\n")
        git(env, p, "add", "-f", "--", name)
    git(env, p, "commit", "-qm", "records")
    rc, res = gate(env, p)
    rec("a verdict about the commit before one that changes only the run's records", rc == 0, f"rc={rc} {res.get('missing')}")
    for name in ("app.py", ".conductor/runs/helper.py"):
        p = recorded("hmother" + name[:3].strip("."), clean)
        (p / name).parent.mkdir(parents=True, exist_ok=True)
        (p / name).write_text(((p / name).read_text() if (p / name).is_file() else "") + "\n# changed after the scan\n")
        git(env, p, "add", "-f", "--", name)
        git(env, p, "commit", "-qm", "more code")
        expect_refused(env, f"a verdict about the code before {name} changed", p, "hardening_findings", name)
    p = recorded("hmnocommit", clean)
    judged(env, p, commit=None)
    expect_refused(env, "a verdict that names no commit", p, "hardening_findings", "names no commit")

    # What the verdict let pass because of an exception is let pass only while the commit has that exception.
    one = {"finding": "codehardener:m1", "reason": "a demo reason", "confirmed_by": "A. Person"}
    for name, listed, ok in (("kept", [one], True), ("withdrawn", [], False), ("changed", [{**one, "reason": "another reason"}], False)):
        p = recorded("hmexc" + name, clean)
        settings(p, exceptions=[one])
        judged(env, p, exceptions=[one])
        settings(p, exceptions=listed)
        if ok:
            rc, res = gate(env, p)
            exc = (res.get("checks") or {}).get("exceptions", {})
            rec("Code Hardener not reachable: an exception that the verdict used and the commit still has", rc == 0 and [a["finding"] for a in exc.get("applied", [])] == ["codehardener:m1"],
                f"rc={rc} {res.get('missing')} {exc}")
        else:
            expect_refused(env, f"an exception that the verdict used, {name} since then", p, "hardening_findings", "codehardener:m1")
    p = recorded("hmnoexc", clean)
    judged(env, p, exceptions=None)
    expect_refused(env, "a verdict that does not say which exceptions it used", p, "hardening_findings", "which exceptions")

    # Secrets: the same list as the loop's, in any spelling. No reason for a group waives one.
    for n, (scanner, title) in enumerate((("secretlint", "t"), ("ggshield", "t"), ("whispers", "t"), ("Gitleaks", "t"), ("newtool", "Hardcoded password in source"))):
        FakeCodeHardener.findings = [{"id": "s1", "severity": "medium", "title": title, "scanner": scanner, "ruleId": "k", "filePath": "app.py", "lineNumber": 3}]
        p = ch_project(f"hmsec{n}")
        digest = hashlib.sha256(json.dumps([["app.py", title, "3", "", ""]]).encode()).hexdigest()[:16]
        settings(p, exceptions=[{"finding": f"codehardener-group:{scanner.lower()}:k:medium:1#{digest}", "reason": "x", "confirmed_by": "A. Person"}])
        expect_refused(env, f"a group exception for a secret of {scanner}", p, "secret_findings", "codehardener:s1", ch_env)

    # An exception holds for one finding, and names a person when the finding is critical, high, medium or a secret.
    for sev in ("critical", "high", "medium"):
        FakeCodeHardener.findings = [{"id": "m1", "severity": sev, "title": "x", "scanner": "opengrep", "ruleId": "r", "filePath": "app.py", "lineNumber": 3}]
        p = ch_project("hmname" + sev)
        settings(p, exceptions=[{"finding": "codehardener:m1", "reason": "a demo reason"}])
        expect_refused(env, f"an exception for a {sev} finding without a person's name", p, "config", "codehardener:m1", ch_env,
                       also=("hardening_findings" if sev == "medium" else "critical_findings",))
        settings(p, exceptions=[one])
        rc, res = gate(env, p, ch_env)
        rec(f"the same with the name ({sev})", rc == 0, f"rc={rc} {res.get('missing')}")
    row = {"id": "m1", "severity": "medium", "title": "x", "scanner": "opengrep", "ruleId": "r", "filePath": "app.py", "lineNumber": 3, "codeSnippet": "run(a)"}
    key = group("hmcontent", [row])
    for name, change in (("line", {"lineNumber": 9}), ("code", {"codeSnippet": "run(b)"})):
        FakeCodeHardener.findings = [{**row, **change}]
        p = ch_project("hmcontent" + name)
        settings(p, exceptions=[{"finding": key, "reason": "a demo reason", "confirmed_by": "A. Person"}])
        expect_refused(env, f"a reason for another finding of the same rule, title and file (other {name})", p, "hardening_findings", "1 open MEDIUM", ch_env)

    # The documented run with CODEHARDENER_URL unset: the loop passed, then a commit. The refusal prints what leads on.
    def told(p: Path, extra: dict[str, str] | None = None) -> str:
        return "\n".join(m["detail"] for m in gate(env, p, extra)[1].get("missing") or [])

    def as_printed(command: str) -> subprocess.CompletedProcess:
        names = {f"GIT_{who}_{what}": "f@example.invalid" for who in ("AUTHOR", "COMMITTER") for what in ("NAME", "EMAIL")}
        return subprocess.run(["bash", "-c", command], cwd="/", capture_output=True, text=True, stdin=subprocess.DEVNULL, timeout=60,
                              env={**os.environ, **ch_env, **names, "CODEHARDENER_CODE_DIR": str(env.base), "NO_PROXY": "*"})

    FakeCodeHardener.findings = [{"id": "f1", "severity": "low", "title": "demo", "scanner": "opengrep"}]
    p = recorded("hm next", clean)
    (p / "CHANGELOG.md").write_text("# 1.2.3\n")
    git(env, p, "add", "--", "CHANGELOG.md")
    git(env, p, "commit", "-qm", "docs")
    expect_refused(env, "a commit after the loop, CODEHARDENER_URL unset", p, "hardening_findings", "CHANGELOG.md")
    detail = told(p)
    done = as_printed(printed(detail, "/api/v1/scans"))
    rc, res = gate(env, p)
    rec("the printed command scans the commit and renews the verdict, from any folder; then the gate passes", done.returncode == 0 and rc == 0,
        f"{detail} -> {done.returncode} {done.stdout[-300:]} {done.stderr[-300:]}; rc={rc} {res.get('missing')}")
    p = recorded("hmrejudge", clean)
    settings(p, exceptions=[one])
    judged(env, p, exceptions=[{**one, "reason": "older words"}])
    FakeCodeHardener.commit = git(env, p, "rev-parse", "HEAD~1").strip()
    FakeCodeHardener.findings = [{"id": "m1", "severity": "medium", "title": "x", "scanner": "opengrep", "ruleId": "r", "filePath": "app.py"}]
    detail = told(p)
    done = as_printed(printed(detail, "hardening-verdict.py check"))
    rc, res = gate(env, p)
    rec("only the settings changed since the scan: the printed check is enough", done.returncode == 0 and rc == 0,
        f"{detail} -> {done.returncode} {done.stdout[-300:]} {done.stderr[-300:]}; rc={rc} {res.get('missing')}")

    # The printed confirm command, and the printed edit for an entry without a name.
    p = recorded("hmconfirm", left)
    settings(p, proposed_exceptions=[{"finding": whole, "reason": "a demo reason"}])
    detail = told(p)
    done = as_printed(printed(detail, " confirm "))
    rec("the printed confirm command runs from any folder", "for a person at a terminal" in done.stderr, f"{detail} -> {done.stderr}")
    FakeCodeHardener.findings = [{"id": "m1", "severity": "high", "title": "x", "scanner": "opengrep", "ruleId": "r", "filePath": "app.py"}]
    p = ch_project("hmunsigned")
    settings(p, exceptions=[{"finding": "codehardener:m1", "reason": "a demo reason"}])
    detail = told(p, ch_env)
    edit = re.search(r'"confirmed_by": "<your name>"', detail)
    if edit and str(p / conf) in detail:
        text = (p / conf).read_text()
        (p / conf).write_text(text.replace('"a demo reason"', '"a demo reason", ' + edit[0].replace("<your name>", "A. Person")))
    done = as_printed(printed(detail, "commit"))
    rc, res = gate(env, p, ch_env)
    rec("an entry without a name: the printed edit and command lead to a pass", bool(edit) and done.returncode == 0 and rc == 0,
        f"{detail} -> {done.stderr}; rc={rc} {res.get('missing')}")
    settings(p, exceptions=[{**one, "confirmed_by": "\u200b"}])
    rec("an invisible name is refused", "confirmed_by" in told(p, ch_env) and tags(env, p) == ["v1.2.3-rc.1"], told(p, ch_env))

    # Without a scan id: a scan that failed is refused. Without any scan: no_scan_cases.
    for name, hardening in (("failed", {"status": "failed", "reason": "scanner refused"}), ("noresult", {"verdict": {"result": "no_result", "reason": "scanner refused"}})):
        p = make_project(env, "hmnoid" + name, state={"hardening": hardening})
        expect_refused(env, f"a hardening loop without a scan id ({name})", p, "hardening_findings", "scanner refused")
    none = "no Code Hardener scan took place"
    p = recorded("hmscanned", clean)
    rc, res = gate(env, p)
    rec("with a recorded scan it is not said", rc == 0 and none not in json.dumps(res), f"rc={rc} {res.get('missing')}")
    settings(p, **NO_SCAN)
    rc, res = gate(env, p)
    rec("a no_scan entry beside a scan that counts: only noted, and no output says that there was no scan", rc == 0 and none not in json.dumps(res)
        and any("no_scan in " in n and "is not used" in n for n in res.get("notes") or []), f"rc={rc} {res.get('missing')} {res.get('notes')}")
    p = recorded("hmopen", {**clean, "result": "open", "missing": ["fix 1 high"]})
    settings(p, **NO_SCAN)
    expect_refused(env, "a no_scan entry beside a scan that left something open", p, "hardening_findings", "does not say that it passed")

    # Without a scan id only the two documented skips say that no scan took place, and only when nothing else in the block shows one.
    found = {"result": "open", "scanId": "scan-1", "missing": ["fix 1 high"]}
    for name, hardening in (("overrideopen", {"status": "skipped_operator_override", "lastScanId": None, "verdict": found}),
                            ("progressopen", {"status": "in_progress", "verdict": found}), ("completed", {"status": "completed"}), ("upper", {"status": "FAILED"}),
                            ("pending", {"status": "pending"}), ("nostatus", {"iteration": 1}), ("othername", {"status": "overridden"}), ("text", "failed"), ("list", ["x"]),
                            ("verdicttext", {"status": "skipped_operator_override", "verdict": "open"}), ("verdictlist", {"status": "skipped_unavailable", "verdict": ["open"]}),
                            ("history", {"status": "skipped_unavailable", "scanHistory": [{"scanId": "scan-1", "openFindings": 1}]})):
        p = make_project(env, "hmnoid" + name, state={"hardening": hardening})
        expect_refused(env, f"no scan id, and no plain skip ({name})", p, "hardening_findings", "Scan this commit:")

    # A scan finds a HIGH, the service stops, the loop is started again, the operator overrides: the finding is still open.
    high = {"id": "m1", "severity": "high", "title": "x", "scanner": "opengrep", "ruleId": "r", "filePath": "app.py"}
    FakeCodeHardener.findings = [high]
    p = make_project(env, "hmsequence", state={})
    FakeCodeHardener.commit = git(env, p, "rev-parse", "HEAD").strip()
    script = shlex.quote(str(GATE.parent / "hardening-verdict.py"))
    done = as_printed(f"python3 {script} check {shlex.quote(str(p))} /host-code/hmsequence --scan scan-42")
    (env.base / "loop.json").write_text(json.dumps({"args": {"projectName": "p", "projectPath": "/host-code/hmsequence", "hostPath": str(p), "nonce": "ab" * 16}, "scans": [None]}))
    again = subprocess.run(["node", str(ROOT / "tests/lib/run-hardening-workflow.mjs"), str(ROOT / "workflows/hardening-loop.js"), str(env.base / "loop.json")], capture_output=True, text=True, timeout=60)
    result = json.loads(again.stdout or "{}").get("result") or {}
    state = json.loads((p / "conductor-state.json").read_text())
    before = dict(state["hardening"])
    state["hardening"].update({k: result[k] for k in ("lastScanId", "finalScore", "converged") if k in result}, status="skipped_operator_override", reason="codehardener_unreachable")
    (p / "conductor-state.json").write_text(json.dumps(state))
    rec("the loop, started again without the service, has no result and takes no scan id back", done.returncode == 3 and before.get("lastScanId") == "scan-42"
        and (result.get("noResult") or {}).get("reason") and state["hardening"]["lastScanId"] == "scan-42", f"{done.stdout[-200:]} {done.stderr[-200:]} {again.stderr[-300:]} {result}")
    expect_refused(env, "a HIGH, then no service, a new start and the operator's override", p, "hardening_findings", "does not say that it passed")

    # The run's state in workflow-state.json: the verdict goes where the gate reads it.
    FakeCodeHardener.findings = [{"id": "f1", "severity": "low", "title": "demo", "scanner": "opengrep"}]
    p = make_project(env, "hmworkflow", state={"workflow_id": "wf_demo", "hardening": {"status": "completed", "lastScanId": "scan-42"}})
    git(env, p, "mv", "-f", "conductor-state.json", "workflow-state.json") if git(env, p, "ls-files", "conductor-state.json") else (p / "conductor-state.json").rename(p / "workflow-state.json")
    git(env, p, "add", "-f", "--", "workflow-state.json")
    git(env, p, "commit", "-qm", "state", "--allow-empty")
    detail = told(p)
    done = as_printed(printed(detail, "/api/v1/scans"))
    rc, res = gate(env, p)
    rec("a run kept in workflow-state.json: the printed command records the verdict there, and the gate passes", done.returncode == 0 and rc == 0
        and not (p / "conductor-state.json").exists(), f"{detail[:300]} -> {done.returncode} {done.stderr[-300:]}; rc={rc} {res.get('missing')}")

    # A project that never had a run: what check advises, done as printed, leads to a pass.
    p = make_project(env, "hmnostate")
    git(env, p, "rm", "-q", "conductor-state.json")
    git(env, p, "commit", "-q", "--amend", "-m", "no state")
    FakeCodeHardener.commit = git(env, p, "rev-parse", "HEAD").strip()
    command = f"python3 {script} check {shlex.quote(str(p))} /host-code/hmnostate --scan scan-42"
    first = as_printed(command)
    advice = re.search(r"write a (\S+) with (\S+) in it, list that file in the file that `git ([^`]+)` names and do not commit it; then run this again", first.stderr)
    if advice:
        (p / advice[1]).write_text(advice[2])
        with (p / git(env, p, *advice[3].split()).strip()).open("a") as f:
            f.write("\n" + advice[1] + "\n")
    done = as_printed(command)
    rc, res = gate(env, p)
    rec("no state file and never a run: the printed advice leads to a pass", first.returncode == 1 and bool(advice) and done.returncode == 0 and rc == 0,
        f"{first.stderr[-400:]} -> {done.returncode} {done.stderr[-300:]}; rc={rc} {res.get('missing')}")

    # A reason has to say something, as the name has to.
    FakeCodeHardener.findings = [high]
    for n, reason in enumerate(("\u200b", "\u3164", ".", "-")):
        p = ch_project(f"hmreason{n}")
        settings(p, exceptions=[{**one, "reason": reason}])
        expect_refused(env, f"the reason {ascii(reason)}", p, "config", "letter or digit", ch_env, also=("critical_findings",))

    # An entry without a name while the scanner is off: the edit, the commit and the check that the refusal prints lead to a pass.
    p = recorded("hmunsignedoff", {**clean, "result": "open", "missing": ["fix 1 high"]})
    settings(p, exceptions=[{"finding": "codehardener:m1", "reason": "a demo reason"}])
    FakeCodeHardener.commit = git(env, p, "rev-parse", "HEAD").strip()
    detail = told(p)
    edit = re.search(r'"confirmed_by": "<your name>"', detail)
    if edit and str(p / conf) in detail:
        (p / conf).write_text((p / conf).read_text().replace('"a demo reason"', '"a demo reason", ' + edit[0].replace("<your name>", "A. Person")))
    steps = [as_printed(printed(detail, word)) for word in (" commit ", "hardening-verdict.py check")]
    rc, res = gate(env, p)
    rec("an entry without a name, scanner off: the printed edit and commands lead to a pass", bool(edit) and [s.returncode for s in steps] == [0, 0] and rc == 0,
        f"{detail} -> {[s.stderr[-200:] for s in steps]}; rc={rc} {res.get('missing')}")

    # A link that was committed under the name of a record after the pass is no record.
    p = recorded("hmlink", clean)
    (p / "claude_progress.txt").unlink(missing_ok=True)
    (p / "claude_progress.txt").symlink_to("app.py")
    git(env, p, "add", "-f", "--", "claude_progress.txt")
    git(env, p, "commit", "-qm", "link")
    expect_refused(env, "a link under the name of a record, committed after the pass", p, "hardening_findings", "claude_progress.txt")

    # A scan whose scanners all failed found nothing because it looked at nothing.
    FakeCodeHardener.findings = []
    scanners, FakeCodeHardener.scanners = FakeCodeHardener.scanners, [{"scanner": s, "status": "error"} for s in ("opengrep", "gitleaks", "trivy")]
    p = ch_project("hmallfailed")
    judged(env, p, result="no_result")
    expect_refused(env, "a scan whose scanners all failed", p, "hardening_findings", "none of its scanners succeeded", ch_env)
    FakeCodeHardener.scanners = scanners

    # A scan that does not show what it assessed does not count, even when local scanners cover everything: the recorded verdict decides.
    done, medium = FakeCodeHardener.scanners, {"id": "u1", "severity": "medium", "title": "x", "scanner": "opengrep", "ruleId": "r", "filePath": "app.py"}
    usable = {"level": "good", "scanners": done, "score": 940, "counts": None, "findings": []}
    for name, change, needle in (("level", {"level": "unknown"}, "no known quality level"), ("nolevel", {"level": None}, "no known quality level"),
                                 ("nameless", {"scanners": [*done, {"status": "success"}]}, "without a name"), ("noresults", {"scanners": []}, "no scanner results"),
                                 ("nullresults", {"scanners": None}, "no scanner results"), ("noscore", {"score": None}, "no valid score"),
                                 ("highscore", {"score": 1001}, "no valid score"), ("doneanderror", {"scanners": [{"scanner": "trivy", "status": "success", "error": "x"}]}, "trivy (success, but with an error)"),
                                 ("doneandskip", {"scanners": [{"scanner": "trivy", "status": "success", "skipReason": "not_in_profile"}]}, "trivy (success, but with a skipReason)"),
                                 ("twice", {"scanners": [{"scanner": "trivy", "status": s} for s in ("success", "error")]}, "trivy (error)"),
                                 ("othertwice", {"scanners": [{"scanner": "nuclei", "status": "success"}] * 2}, "nuclei (listed 2 times: success, success)"),
                                 ("counts", {"counts": {"high": 2, "low": 0}}, "states 2 findings")):
        for key, value in {**usable, **change}.items():
            setattr(FakeCodeHardener, key, value)
        for result in ("no_result", "failed"):
            p = judged(env, ch_project(f"hmuse{name}{result}"), result=result)
            expect_refused(env, f"a scan that does not count ({name}) with a recorded verdict of {result}", p, "hardening_findings", needle, ch_env)
        rc, res = gate(env, ch_project(f"hmuse{name}pass"), ch_env)
        rec(f"a scan that does not count ({name}) with a recorded pass and all local scanners: tagged", rc == 0
            and res["checks"]["scans"]["codehardener"]["used"] is False, f"rc={rc} {res.get('missing')}")
        if name == "counts":
            continue
        for what, row, item, text in (("medium", medium, "hardening_findings", "1 open MEDIUM finding(s): codehardener-group:opengrep:r:medium"), ("secret", {**medium, "scanner": "gitleaks"}, "secret_findings", "codehardener:u1"),
                                      ("group", licence[0], "hardening_findings", "License")):
            FakeCodeHardener.findings = [row]
            res = expect_refused(env, f"a {what} finding of a scan that does not count ({name})", ch_project(f"hmuse{name}{what}"), item, text, ch_env)
            rec(f"a {what} finding of a scan that does not count ({name}): the scan is not used",
                res.get("checks", {}).get("scans", {}).get("codehardener", {}).get("used") is False, f"checks={res.get('checks')}")
    for key, value in usable.items():
        setattr(FakeCodeHardener, key, value)


def no_scan_cases(env: Env) -> None:
    """A STANDARD or MAJOR release without a Code Hardener scan needs the name and the reason of a person, for exactly this version."""
    env.fakes(*ALL_FAKES)
    conf, none = ".conductor/rc-gate.json", "no Code Hardener scan took place"
    entry = {"version": "1.2.3", "reason": "the scanner host is down", "confirmed_by": "B. Person"}
    skips = (("absent", {}, "no hardening loop is recorded"), ("operator", {"hardening": {"status": "skipped_operator_override"}}, "skipped_operator_override"),
             ("skipped", {"hardening": {"status": "skipped_unavailable", "reason": "codehardener_unreachable"}}, "codehardener_unreachable"),
             ("major", {"tier": "MAJOR", "hardening": {"status": "skipped_operator_override", "reason": "a\nb"}}, "skipped_operator_override"),
             ("tierless", {"tier": None}, "no hardening loop is recorded"))

    def project(name: str, state: dict, *said) -> Path:
        return make_project(env, "ns" + name, state=state, no_scan=False, extra={conf: json.dumps({"no_scan": said[0]})} if said else None)

    def message(p: Path) -> list[str]:
        return git(env, p, "tag", "-l", "--format=%(contents)").splitlines()

    for name, state, why in skips:
        expect_refused(env, f"no scan and no person ({name})", project(name + "0", state), "hardening_findings", why)
        p = project(name + "1", state, entry)
        rc, res = gate(env, p)
        told = [x for x in message(p) if none in x]
        rec(f"no scan, with a person's name and reason ({name}): tagged, and the tag message says so in one line", rc == 0 and len(told) == 1 and why in told[0]
            and told[0].endswith("). Skipped by B. Person: the scanner host is down"), f"rc={rc} {res.get('missing')} {message(p)}")
        listed = json.loads((p / res["evidence_dir"] / "rc-manifest.json").read_text()) if rc == 0 else {}
        rec(f"no scan ({name}): the manifest, the notes and the result say the same", rc == 0 and [listed.get("code_hardener")] == told and told[0] in res["notes"]
            and res["checks"]["hardening"].get("skipped_by") == "B. Person", f"{listed} {res.get('notes')} {(res.get('checks') or {}).get('hardening')}")
    text = subprocess.run([sys.executable, str(GATE), "--project", str(p)], env=env.environ(), capture_output=True, text=True, timeout=600)
    rec("no scan: the text output says it", text.returncode == 0 and "Skipped by B. Person: the scanner host is down" in text.stdout, text.stdout + text.stderr)
    for name, state in (("minor", {"tier": "MINOR", "hardening": {"status": "skipped_unavailable"}}), ("trivial", {"tier": "TRIVIAL"})):
        p = project(name, state)
        rc, res = gate(env, p)
        rec(f"no scan ({name}): tagged without an entry, and said", rc == 0 and any(none in x for x in message(p)) and any(none in n for n in res["notes"]), f"rc={rc} {res.get('missing')}")

    p = project("older", {}, {**entry, "version": "1.2.2"})
    expect_refused(env, "a no_scan entry for another version", p, "hardening_findings", "is for version 1.2.2, not 1.2.3")
    for name, odd in (("reason", {k: v for k, v in entry.items() if k != "reason"}), ("name", {k: v for k, v in entry.items() if k != "confirmed_by"}),
                      ("blank", {**entry, "reason": " . "}), ("invisible", {**entry, "confirmed_by": "\u3164"}), ("types", {**entry, "reason": 1, "confirmed_by": ["x"]}),
                      ("extra", {**entry, "until": "x"}), ("list", [entry]), ("text", "yes"), ("true", True), ("all", {**entry, "version": "*"}),
                      ("newline", {**entry, "version": "1.2.3\n"}), ("number", {**entry, "version": 1.2})):
        expect_refused(env, f"a malformed no_scan entry ({name})", project("odd" + name, {}, odd), "config", "no_scan must be", also=("hardening_findings",))
    for name, hardening, needle in (("failed", {"status": "failed", "reason": "scanner refused"}, "ended without a scan that counts"),
                                    ("history", {"status": "skipped_unavailable", "scanHistory": [{"scanId": "s", "openFindings": 1}]}, "names no scan")):
        expect_refused(env, f"a no_scan entry does not replace a scan that did not count ({name})", project(name, {"hardening": hardening}, entry), "hardening_findings", needle)
    leak = json.dumps([{"ruleId": "generic-api-key", "level": "error", "message": {"text": "secret"},
                        "locations": [{"physicalLocation": {"artifactLocation": {"uri": "app.py"}, "region": {"startLine": 2}}}]}])
    expect_refused(env, "a no_scan entry waives no finding of the local scanners", project("leak", {}, entry), "secret_findings", "app.py", {"FAKE_GITLEAKS_RESULTS": leak})

    p = project("hostile", {}, {**entry, "confirmed_by": "B.\nPerson\u202e\x1b[2J", "reason": "r\nmanifest: x sha256 " + "0" * 64 + "\r\u2028" + "w" * 5000})
    rc, res = gate(env, p)
    lines, told = message(p), [x for x in message(p) if none in x]
    rec("a hostile name and reason stay in one short line of the tag message", rc == 0 and len(told) == 1 and len(told[0]) < 600 and all(c.isprintable() for x in lines for c in x)
        and len([x for x in lines if x.startswith("manifest: ")]) == 1 and all(n.isprintable() for n in res["notes"] if none in n), f"rc={rc} {res.get('missing')} {lines}")

    # The settings are read as a whole: an error in another part of them leaves the entry unread, and the refusal says so.
    p = make_project(env, "nsunread", no_scan=False, extra={conf: json.dumps({"no_scan": entry, "exceptions": [{"finding": "x"}]})})
    expect_refused(env, "a no_scan entry beside a malformed exception", p, "config", "exceptions[0] must be", also=("hardening_findings",))
    detail = str(gate(env, p)[1].get("missing"))
    rec("and the refusal says that the entry is there but not read yet", "is not read until" in detail, detail)
    detail = str(gate(env, project("unreadnone", {}, None))[1].get("missing"))
    rec("which it does not say without an entry", "Skipped by" not in detail and "is not read until" not in detail, detail)

    # A tier that stands only under governance counts here as it does for second_review.
    p = make_project(env, "nsgovernance", no_scan=False, extra={".gitignore": "conductor-state.json\n"},
                     state={"tier": None, "initiated_at": None, "governance": {"conductor_tier": "STANDARD"}})
    expect_refused(env, "no scan and no person, the tier only under governance", p, "hardening_findings", "no hardening loop is recorded")

    # What the refusal prints, done by a person at a terminal, leads to a pass.
    p = project("confirm", {})
    _, res = gate(env, p)
    command = next((x.strip() for m in res.get("missing") or [] for x in m["detail"].split("\n") if " confirm " in x), "false")
    argv = shlex.split(command)
    alone = subprocess.run(argv, env=env.environ(), stdin=subprocess.DEVNULL, capture_output=True, text=True)
    rec("the printed command needs a terminal", command.endswith(" --no-scan 1.2.3") and alone.returncode == 1 and "for a person at a terminal" in alone.stderr
        and not (p / conf).exists(), f"{command} {alone.stderr}")
    pid, fd = pty.fork()
    if pid == 0:
        os.execvpe(argv[0], argv, env.environ())
    os.write(fd, b"B. Person\nthe scanner host is down\n")
    shown = b""
    try:
        while part := os.read(fd, 4096):
            shown += part
    except OSError:  # Linux: the terminal is gone with the process
        pass
    os.waitpid(pid, 0)
    os.close(fd)
    if (p / conf).is_file():
        git(env, p, "add", "--", conf)
        git(env, p, "commit", "-qm", "who skipped the scan")
    rc, res = gate(env, p)
    rec("the printed command, a person's answers and a commit of that file lead to a pass", rc == 0 and (p / conf).is_file() and json.loads((p / conf).read_text()) == {"no_scan": entry},
        f"{command} -> {shown.decode(errors='replace')[-400:]}; rc={rc} {res.get('missing')}")


def second_review_cases(env: Env) -> None:
    """A validated step without a verdict refuses the release, until a later validation of the same step succeeds."""
    env.fakes(*ALL_FAKES)

    def said(verdict: str, **more) -> dict:
        return {"validation_id": "gv_1", "agent_validated": "conductor-builder", "phase": "4", "step": "4.2", "validated_at": "2026-01-01T00:00:00Z",
                "verdict": verdict, **more}

    p = make_project(env, "srerror", state={"gemini_validations": [said("PASS", step="4.1"), said("ERROR", summary="exceeded its wall-clock budget")]})
    expect_refused(env, "a validation without a verdict", p, "second_review", "conductor-builder, phase 4, step 4.2: ERROR")
    state = json.loads((p / "conductor-state.json").read_text())
    state["gemini_validations"].append(said("FAIL"))
    (p / "conductor-state.json").write_text(json.dumps(state))
    expect_refused(env, "the repeat ended with FAIL", p, "second_review", "step 4.2: ERROR")
    state["gemini_validations"].append(said("PASS"))
    (p / "conductor-state.json").write_text(json.dumps(state))
    rc, res = gate(env, p)
    rec("the repeat passed, recorded without a commit: tagged", rc == 0, f"rc={rc} {res.get('missing')}")
    p = make_project(env, "srmajor", state={"tier": "MAJOR", "gemini_validations": [said("ERROR")]})
    expect_refused(env, "a validation without a verdict at MAJOR", p, "second_review", "step 4.2: ERROR")
    p = make_project(env, "srodd", state={"gemini_validations": {"odd": 1}})
    expect_refused(env, "a gemini_validations that is no list", p, "second_review", "is not a list of validations")
    for n, (first, repeat) in enumerate((((4, "4.2"), ("4", "4.2")), (("4", "4.2"), (4, "4.2")), ((4, 4), ("4", "4")))):
        p = make_project(env, f"srnumber{n}", state={"gemini_validations": [said("ERROR", phase=first[0], step=first[1])]})
        expect_refused(env, f"a phase and a step as numbers or text ({n})", p, "second_review", f"phase 4, step {first[1]}: ERROR")
        detail = str(gate(env, p)[1].get("missing"))
        rec(f"and a repeat can close it ({n})", "cannot be matched" not in detail, detail)
        state = json.loads((p / "conductor-state.json").read_text())
        state["gemini_validations"].append(said("PASS", phase=repeat[0], step=repeat[1]))
        (p / "conductor-state.json").write_text(json.dumps(state))
        rc, res = gate(env, p)
        rec(f"and the repeat closes it ({n})", rc == 0, f"rc={rc} {res.get('missing')}")
    text = "First write each phase and step that is a number with a decimal point as text"
    for n, (first, repeat) in enumerate((("4.10", "4.1"), ("4.1", "4.10"), ('"4.10"', "4.1"), ("4.1", '"4.1"'), ("4.0", '"4"'), ('"4"', "4.0"))):  # as written in the file
        p = make_project(env, f"srfraction{n}", state={"gemini_validations": [said("ERROR", step="FIRST"), said("PASS", step="REPEAT")]})
        raw = (p / "conductor-state.json").read_text()
        (p / "conductor-state.json").write_text(raw.replace('"FIRST"', first).replace('"REPEAT"', repeat))
        expect_refused(env, f"a PASS of step {repeat} does not close an ERROR of step {first}", p, "second_review", text)
    p = make_project(env, "srfractionphase", state={"gemini_validations": [said("ERROR", phase=4.5), said("PASS", phase=4.5)]})
    expect_refused(env, "a phase with a fraction", p, "second_review", text)
    p = make_project(env, "srtext", state={"gemini_validations": [said("ERROR", step="4.10"), said("PASS", step="4.1")]})
    expect_refused(env, "step 4.1 and step 4.10 as text are two steps", p, "second_review", "step 4.10: ERROR")
    rec("and that refusal does not speak of numbers", text not in str(gate(env, p)[1].get("missing")))
    for n, odd in enumerate((True, float("nan"), float("inf"), [4], None, " ")):
        p = make_project(env, f"sroddstep{n}", state={"gemini_validations": [said("ERROR", step=odd), said("PASS", step=odd)]})
        expect_refused(env, f"a step that is neither a text nor a finite number ({odd!r})", p, "second_review", "step not recorded: ERROR (entry 1, which cannot be matched)")
    for name, state, wanted in (("absent", {}, True), ("empty", {"gemini_validations": []}, True), ("emptymajor", {"tier": "MAJOR", "gemini_validations": []}, True),
                                ("emptyminor", {"tier": "MINOR", "gemini_validations": []}, False)):
        rc, res = gate(env, make_project(env, "srnone" + name, state=state))
        rec(f"no validation at all ({name}): tagged, {'and noted' if wanted else 'without a note'}",
            rc == 0 and any("no independent validation is recorded" in n for n in res["notes"]) == wanted, f"rc={rc} {res.get('missing')} {res.get('notes')}")
    p = make_project(env, "srminor", state={"tier": "MINOR", "gemini_validations": [said("ERROR")]})
    rc, res = gate(env, p)
    rec("MINOR: tagged, and the notes count the verdict that is missing", rc == 0 and any("1 no verdict (ERROR)" in n for n in res.get("notes") or []),
        f"rc={rc} {res.get('missing')} {res.get('notes')}")


def dropped_run_cases(env: Env) -> None:
    """A release without the record of its run needs the name of a person, and, as nothing says its tier, a scan or a no_scan entry."""
    env.fakes(*ALL_FAKES)
    conf, state, none = ".conductor/rc-gate.json", "conductor-state.json", "no validation record exists"

    def settings(p: Path, **data) -> None:
        (p / ".conductor").mkdir(exist_ok=True)
        (p / conf).write_text(json.dumps(data))
        git(env, p, "add", "--", conf)
        git(env, p, "commit", "-qm", "settings", "--allow-empty")

    def refusal(p: Path, item: str) -> str:
        return " ".join(m["detail"] for m in gate(env, p)[1].get("missing") or [] if m["item"] == item)

    for name, left in (("removed", {}), ("empty", {state: "{}"}), ("othertool", {"workflow-state.json": '{"jobs": []}'}),
                       ("outcome", {state: '{"release_candidate": {"status": "refused"}}'})):
        p = make_project(env, "dr" + name, no_scan=False)
        git(env, p, "rm", "-q", state)
        for file, text in left.items():
            (p / file).write_text(text)
            git(env, p, "add", "-f", "--", file)
        git(env, p, "commit", "-qm", "the run is gone")
        expect_refused(env, f"no record of the run ({name})", p, "review_budget", "had a Conductor run")
        detail = refusal(p, "review_budget")
        shown = next((json.loads(x) for x in detail.splitlines() if x.strip().startswith('{"finding"')), {})
        rec(f"the refusal prints the whole entry, reason and name empty ({name})", list(shown) == ["finding", "reason", "confirmed_by"]
            and shown["finding"].startswith("run_state:missing@") and shown["reason"] == shown["confirmed_by"] == "", detail)
        entry = {"finding": next((w.strip('",') for w in detail.split() if w.strip('",').startswith("run_state:missing@")), "?"), "reason": "started again from nothing"}
        named = {**entry, "confirmed_by": "C. Person"}
        if name == "removed":
            other = {**named, "finding": "run_state:missing@" + "".join("1" if c == "0" else "0" for c in entry["finding"].split("@")[1])}
            settings(p, exceptions=[other], **NO_SCAN)
            expect_refused(env, "the exception of another run", p, "review_budget", "had a Conductor run")
            rec("and the notes say that it was not applied", any(other["finding"] in n and "matched no finding" in n for n in gate(env, p)[1]["notes"]))
            git(env, p, "rm", "-q", conf)
            git(env, p, "commit", "-qm", "no settings")
            (p / ".conductor").mkdir(exist_ok=True)
            (p / conf).write_text(json.dumps({"exceptions": [named], **NO_SCAN}))
            expect_refused(env, "the exception in a file that is not committed", p, "clean_tree", conf, also=("review_budget",))
            git(env, p, "add", "--", conf)
            expect_refused(env, "the exception in a file that is only staged", p, "clean_tree", conf, also=("review_budget",))
        settings(p, exceptions=[entry], **NO_SCAN)
        expect_refused(env, f"the exception without a name ({name})", p, "config", "do not say who decided them", also=("review_budget",))
        rec(f"and that refusal prints the whole entry, too ({name})", json.dumps({**entry, "reason": "", "confirmed_by": ""}) in refusal(p, "review_budget"))
        for odd in ("", "\u3164", 1) if name == "removed" else ():
            settings(p, exceptions=[{**entry, "confirmed_by": odd}], **NO_SCAN)
            expect_refused(env, f"the exception with the name {odd!a}", p, "config", "confirmed_by", also=("review_budget",))
        settings(p, exceptions=[named])
        expect_refused(env, f"the exception with a name, and nobody decided about the scan ({name})", p, "hardening_findings", "--no-scan 1.2.3")
        rec(f"and it says why a scan is asked for ({name})", "its tier is unknown" in refusal(p, "hardening_findings"))
        settings(p, exceptions=[named], **NO_SCAN)
        rc, res = gate(env, p)
        message = git(env, p, "tag", "-l", "--format=%(contents)").splitlines()
        told = [x for x in message if none in x]
        rec(f"with both names: tagged, and one line of the tag message names who released without the run's record ({name})", rc == 0 and len(told) == 1
            and "C. Person released without it: started again from nothing" in told[0] and any("Skipped by A. Person" in x for x in message), f"rc={rc} {res.get('missing')} {message}")
        listed = json.loads((p / res["evidence_dir"] / "rc-manifest.json").read_text()) if rc == 0 else {}
        rec(f"the manifest, the notes and the result say the same ({name})", rc == 0 and [listed.get("run_record")] == told and told[0] in res["notes"]
            and res["checks"]["run_record"].get("released_by") == "C. Person" and "Skipped by A. Person" in str(listed.get("code_hardener")), f"{listed} {res.get('notes')}")

        filled = subprocess.run([sys.executable, str(GATE.parent.parent / "templates" / "conductor-prefill.py"), str(p)], env=env.environ(), capture_output=True, text=True)
        row = next((x for x in filled.stdout.splitlines() if x.startswith("| Reviewer |")), filled.stderr)
        rec(f"the compliance pre-fill takes it from the release's manifest ({name})", len(told) == 1 and " ".join(told[0].split()) in row, row)

    settings(p, exceptions=[{**named, "confirmed_by": "C.\nPerson\u202e\x1b[2J" + "w" * 5000}], **NO_SCAN)
    rc, res = gate(env, p)
    told = [x for x in git(env, p, "tag", "-l", "--format=%(contents)", str(res.get("tag"))).splitlines() if none in x]
    rec("a hostile name stays in one short line", rc == 0 and len(told) == 1 and len(told[0]) < 1000 and told[0].isprintable(), f"rc={rc} {res.get('missing')} {told}")
    rc, res = gate(env, make_project(env, "drpresent"))
    rec("a run whose record is there: not said", rc == 0 and none not in json.dumps(res) and "run_record" not in res["checks"], f"rc={rc} {res.get('missing')}")


def main() -> int:
    try:
        import coverage  # noqa: F401
        import pytest  # noqa: F401
    except ImportError:
        print("FAIL: pytest and coverage must be importable by this interpreter (pip install pytest coverage)")
        return 1
    if not GATE.is_file():
        rec("scripts/rc-gate.py exists", False, "missing")
        print(f"\nRESULT: {PASS} passed, {FAIL} failed")
        return 1
    with tempfile.TemporaryDirectory(prefix="rc-gate-test-") as tmp:
        env = Env(Path(tmp))

        # ---- the complete fixture is tagged ----
        env.fakes(*ALL_FAKES)
        repo = make_project(env, "complete")
        git(env, repo, "remote", "add", "origin", "https://ci-user:s3cr3t-token@example.invalid/org/complete.git")
        head = git(env, repo, "rev-parse", "HEAD").strip()
        rc, res = gate(env, repo)
        rec("complete fixture: tagged (exit 0)", rc == 0 and res.get("status") == "tagged",
            f"rc={rc} missing={res.get('missing')} res={str(res)[:400]}")
        rec("complete fixture: tag is v1.2.3-rc.1", tags(env, repo) == ["v1.2.3-rc.1"], f"tags={tags(env, repo)}")
        kind = git(env, repo, "cat-file", "-t", "v1.2.3-rc.1").strip() if tags(env, repo) else ""
        target = git(env, repo, "rev-parse", "v1.2.3-rc.1^{commit}").strip() if tags(env, repo) else ""
        rec("complete fixture: the tag is annotated and points at HEAD", kind == "tag" and target == head,
            f"kind={kind} target={target} head={head}")
        att = repo / "compliance-evidence" / "attestations" / "v1.2.3-rc.1.intoto.jsonl"
        envelope = json.loads(att.read_text()) if att.is_file() else {}
        statement = json.loads(base64.b64decode(envelope.get("payload", "e30="))) if envelope else {}
        rec("provenance: DSSE envelope with an in-toto statement and a SLSA v1 predicate",
            envelope.get("payloadType") == "application/vnd.in-toto+json"
            and statement.get("_type") == "https://in-toto.io/Statement/v1"
            and statement.get("predicateType") == "https://slsa.dev/provenance/v1", f"envelope={str(envelope)[:200]}")
        ev = repo / (res.get("evidence_dir") or "missing")
        subj = {s["name"]: s["digest"]["sha256"] for s in statement.get("subject", [])}
        src = ev / "complete-v1.2.3-rc.1.src.tar"
        rec("provenance: the subject digest is the source archive's sha256",
            src.is_file() and subj.get(src.name) == hashlib.sha256(src.read_bytes()).hexdigest(), f"subj={subj}")
        pred = statement.get("predicate", {})
        deps = pred.get("buildDefinition", {}).get("resolvedDependencies", [])
        rec("provenance: build inputs carry the commit and pyproject.toml digest",
            any(d.get("digest", {}).get("gitCommit") == head for d in deps)
            and any(d.get("name") == "pyproject.toml" for d in deps), f"deps={deps}")
        byproducts = [b["name"] for b in pred.get("runDetails", {}).get("byproducts", [])]
        rec("provenance: byproducts include the test log, coverage and every scan report",
            any(b.endswith("tests-python.log") for b in byproducts)
            and any(b.endswith("coverage-python.json") for b in byproducts)
            and all(any(b.endswith(f"scans/{t}.sarif") for b in byproducts) for t in ("semgrep", "gitleaks", "trivy")),
            f"byproducts={byproducts}")
        rec("provenance: the invocation id is the conductor build id",
            pred.get("runDetails", {}).get("metadata", {}).get("invocationId") == "c0ffee00-0000-4000-8000-00000000b11d")
        rec("provenance: credentials in the origin URL never reach it",
            att.is_file() and "s3cr3t" not in att.read_text() and "s3cr3t" not in base64.b64decode(envelope.get("payload", "")).decode()
            and "example.invalid/org/complete.git" in json.dumps(statement), "")
        rec("provenance: unsigned without a key, and the level stated is SLSA Build L1, not L2",
            envelope.get("signatures") == [] and res.get("checks", {}).get("provenance", {}).get("slsa_build_level") == 1
            and "Build L2 needs" in res.get("checks", {}).get("provenance", {}).get("slsa_note", ""),
            f"prov={res.get('checks', {}).get('provenance')}")
        comp = json.loads((ev / "compliance-report.json").read_text()) if (ev / "compliance-report.json").is_file() else {}
        rec("compliance: bpc report ran after the provenance was written, so it sees it",
            comp.get("attestations_seen") == ["v1.2.3-rc.1.intoto.jsonl"], f"comp={comp}")
        tests = res.get("checks", {}).get("tests", [])
        rec("tests: pytest ran under coverage and the coverage figure is recorded",
            len(tests) == 1 and tests[0].get("passed") and isinstance(tests[0].get("coverage_percent"), float)
            and tests[0].get("counts", {}).get("passed") == 1, f"tests={tests}")
        manifest = ev / "rc-manifest.json"
        msg = git(env, repo, "tag", "-l", "--format=%(contents)", "v1.2.3-rc.1")
        rec("manifest: the tag message carries the manifest's sha256",
            manifest.is_file() and hashlib.sha256(manifest.read_bytes()).hexdigest() in msg, f"msg={msg!r}")
        mf = json.loads(manifest.read_text()) if manifest.is_file() else {}
        rec("manifest: every listed file's digest matches",
            mf.get("files") and all(hashlib.sha256((repo / f["path"]).read_bytes()).hexdigest() == f["sha256"]
                                    for f in mf["files"]), "")
        rec("state patch: release_candidate records the tag for the conductor to write",
            res.get("state_patch", {}).get("release_candidate", {}).get("tag") == "v1.2.3-rc.1"
            and res["state_patch"]["release_candidate"]["status"] == "tagged", f"{res.get('state_patch')}")
        try:
            import jsonschema
            schema = json.loads((ROOT / "schemas" / "conductor-state.schema.json").read_text())
            state = json.loads((ROOT / "tests" / "fixtures" / "gates" / "phase2-gates-pass.json").read_text())
            state.update(res.get("state_patch", {}))
            jsonschema.validate(state, schema)
            rec("state patch: a state carrying it validates against schemas/conductor-state.schema.json", True)
        except ImportError:
            print("SKIP: jsonschema not importable; state patch not validated against the schema")
        except Exception as exc:  # jsonschema.ValidationError and friends
            rec("state patch: a state carrying it validates against schemas/conductor-state.schema.json", False,
                str(exc)[:300])
        rc2, res2 = gate(env, repo)
        rec("a second run on the same version tags v1.2.3-rc.2 (gate output does not dirty the tree)",
            rc2 == 0 and res2.get("tag") == "v1.2.3-rc.2", f"rc={rc2} missing={res2.get('missing')}")

        second_review_cases(env)
        no_scan_cases(env)
        dropped_run_cases(env)

        # ---- each missing item is refused, by name ----
        env.fakes(*ALL_FAKES)
        expect_refused(env, "failing test", make_project(env, "failing", failing=True), "tests", "1 failed")
        expect_refused(env, "no tests", make_project(env, "notests", tests=False), "tests", "collected no tests")
        expect_refused(env, "no coverage", make_project(env, "nocov", extra={
            ".conductor/rc-gate.json": json.dumps({"test_command": ["python3", "-c", "print('1 passed in 0.01s')"]})}),
            "coverage", "names no coverage_report")
        expect_refused(env, "coverage below min_coverage", make_project(env, "lowcov", extra={
            ".conductor/rc-gate.json": json.dumps({"min_coverage": 99.5})}), "coverage", "below min_coverage")
        # A project whose own pytest settings measure coverage (pytest-cov): a second coverage.py starts in the
        # gate's run, displaces the gate's measurement and saves to COVERAGE_FILE. OWN_COV does what pytest-cov does.
        p = make_project(env, "owncov", extra={"conftest.py": OWN_COV, "app.py": OWN_APP})
        rc, res = gate(env, p)
        suite = (res.get("checks", {}).get("tests") or [{}])[0]
        rec("a project that measures its own coverage: its figure is recorded",
            rc == 0 and suite.get("coverage_percent") == 66.67
            and suite.get("coverage_measured_by") == "the project's own coverage settings",
            f"rc={rc} missing={res.get('missing')} suite={suite}")
        rc, res = gate(env, p)
        rec("... and the files of that run do not dirty the tree", rc == 0 and res.get("tag") == "v1.2.3-rc.2",
            f"rc={rc} missing={res.get('missing')}")
        expect_refused(env, "a project's own coverage below min_coverage", make_project(env, "owncovlow", extra={
            "conftest.py": OWN_COV, "app.py": OWN_APP, ".conductor/rc-gate.json": json.dumps({"min_coverage": 70})}),
            "coverage", "66.67% is below min_coverage")
        # The project's own minimum still fails its test run: the gate does not switch pytest-cov off.
        expect_refused(env, "a project's own coverage minimum that is not reached", make_project(
            env, "owncovmin", extra={"conftest.py": OWN_COV + "    session.exitstatus = 1\n"}), "tests", "pytest exit 1")
        # Data that a test leaves in COVERAGE_FILE is not the figure.
        p = make_project(env, "sidecov", extra={"tests/test_side.py": SIDE_COV})
        rc, res = gate(env, p)
        suite = (res.get("checks", {}).get("tests") or [{}])[0]
        rec("coverage data of a program that a test starts does not replace the gate's figure",
            rc == 0 and suite.get("coverage_measured_by") == "the gate" and 75.0 < suite.get("coverage_percent", 0) < 100.0,
            f"rc={rc} missing={res.get('missing')} suite={suite}")
        # Who measured, and that a figure is the whole of one measurement: (project files, percent, by).
        parallel, own_file = "[run]\nparallel = true\n", OWN_COV.replace('["app"]', '["app"], data_file="own.cov"')
        gates, theirs = "the gate", "the project's own coverage settings"
        for name, extra, percent, by in (
                ("parallel", {".coveragerc": parallel}, None, gates),
                ("patch", {".coveragerc": "[run]\npatch = subprocess\n"}, None, gates),
                ("parallelside", {".coveragerc": parallel, "tests/test_side.py": SIDE_COV}, None, gates),
                ("nestedcov", {"tests/test_nested.py": NESTED_COV}, None, gates),
                ("parallelown", {".coveragerc": parallel, "conftest.py": OWN_COV, "app.py": OWN_APP}, 66.67, theirs),
                ("ownfile", {"conftest.py": own_file, "app.py": OWN_APP, ".gitignore": "own.cov\n"}, 66.67, theirs),
                ("pausedcov", {"conftest.py": PAUSED_COV, "app.py": OWN_APP,
                               "tests/test_paused.py": "import pytest\n\n\n@pytest.mark.no_cover\ndef test_paused():\n    pass\n"}, 66.67, theirs)):
            p = make_project(env, "cov" + name, extra=extra)
            rc, res = gate(env, p)
            suite = (res.get("checks", {}).get("tests") or [{}])[0]
            report = p / str(suite.get("coverage_report"))
            files = {Path(f).name for f in json.loads(report.read_text())["files"]} if report.is_file() else set()
            want = {"app.py"} if by == theirs else {"app.py", "test_app.py"}
            rec(f"coverage of {name}: measured by {by}, with every file it should have and no other program's",
                rc == 0 and suite.get("coverage_measured_by") == by and want <= files and "side.py" not in files
                and (percent is None or suite.get("coverage_percent") == percent),
                f"rc={rc} missing={res.get('missing')} files={files} suite={suite}")
            left = sorted(f.name for f in (p / ".conductor/rc").rglob(".coverage*"))
            again, res = gate(env, p)
            rec(f"... {name}: one data file is kept, and the next run is not refused for it",
                left == [".coverage"] and again == 0, f"left={left} rc={again} missing={res.get('missing')}")
        # What child processes ran counts, for the measurement that was active when they started, and the measurer's own
        # settings file makes the report: (project files, app.py's percent, by).
        children, most = "[run]\nconcurrency = multiprocessing\n", {".conductor/rc-gate.json": json.dumps({"min_coverage": 95})}
        settings = {"app.py": OWN_APP, "cov.ini": "[report]\nexclude_lines =\n    def unused\n"}
        for name, extra, percent, by in (
                ("spawn", {".coveragerc": children, "tests/test_mp.py": CHILD_COV % "spawn", **most}, 100, gates),
                ("spawnparallel", {".coveragerc": children + "parallel = true\n", "tests/test_mp.py": CHILD_COV % "spawn", **most}, 100, gates),
                ("fork", {".coveragerc": children, "tests/test_mp.py": CHILD_COV % "fork", **most}, 100, gates),
                ("forkparallel", {".coveragerc": children + "parallel = true\n", "tests/test_mp.py": CHILD_COV % "fork", **most}, 100, gates),
                ("spawnside", {".coveragerc": children, "tests/test_mp.py": CHILD_COV % "spawn", "tests/test_side.py": SIDE_COV}, 100, gates),
                ("ownspawn", {".coveragerc": children, "tests/test_mp.py": CHILD_COV % "spawn", "conftest.py": OWN_COV, **most}, 100, theirs),
                ("ownfork", {".coveragerc": children, "tests/test_mp.py": CHILD_COV % "fork", "conftest.py": OWN_COV, **most}, 100, theirs),
                ("ownsettings", {**settings, "conftest.py": OWN_COV.replace('["app"]', '["app"], config_file="cov.ini"'), **most}, 100, theirs),
                # exclusions that a coverage plugin adds are in the report, too, and omit= in code is in the data
                ("plugin", {"conftest.py": OWN_COV, "plug.py": COV_PLUGIN, ".coveragerc": "[run]\nplugins = plug\n", **most}, 100, theirs),
                ("codeomit", {"conftest.py": OWN_COV.replace('source=["app"]', 'omit=["tests/*", "conftest.py"]')}, 66.67, theirs),
                ("nosettings", {**settings, ".coveragerc": settings["cov.ini"],
                                "conftest.py": OWN_COV.replace('["app"]', '["app"], config_file=False')}, 66.67, theirs)):
            p = make_project(env, "cov" + name, extra={"app.py": OWN_APP, **extra})
            rc, res = gate(env, p)
            suite = (res.get("checks", {}).get("tests") or [{}])[0]
            report = p / str(suite.get("coverage_report"))
            files = {Path(f).name: round(x["summary"]["percent_covered"], 2)
                     for f, x in json.loads(report.read_text())["files"].items()} if report.is_file() else {}
            rec(f"coverage of {name}: measured by {by}, app.py at {percent}%",
                rc == 0 and suite.get("coverage_measured_by") == by and files.get("app.py") == percent and "side.py" not in files,
                f"rc={rc} missing={res.get('missing')} files={files} suite={suite}")
        for name, extra, needle in (
                ("latecov", {"conftest.py": LATE_COV}, "for a part of the tests"),
                ("elsewhere", {"conftest.py": ELSEWHERE}, "ran in other processes"),
                # a program that a test starts is measured, too, and that says nothing about the tests
                ("elsewherepatch", {"conftest.py": ELSEWHERE, ".coveragerc": "[run]\npatch = subprocess\n", "tests/test_program.py":
                                    "import subprocess\nimport sys\n\n\ndef test_program():\n"
                                    "    subprocess.run([sys.executable, '-c', 'x = 1'], check=True)\n"}, "ran in other processes"),
                *((f"code{what}", {"conftest.py": OWN_COV.replace("    own.erase()", f"    own.{call}\n    own.erase()")}, "sets in its code")
                  for what, call in (("settings", "exclude('def unused')"), ("partial", "exclude('if url', which='partial')"),
                                     ("reportomit", "set_option('report:omit', ['other.py'])"))),
                ("inner", {"app.py": OWN_APP, "tests/test_inner.py": INNER_COV}, "for a part of the tests"),
                ("innerown", {"app.py": OWN_APP, "conftest.py": OWN_COV, "tests/test_inner.py": INNER_COV}, "for a part of the tests"),
                ("fixture", {"conftest.py": FIXTURE_COV}, "for a part of the tests"),
                ("fixtureplugin", {"conftest.py": PAUSED_COV + FIXTURE_COV}, "for a part of the tests"),
                ("sessionfixture", {"conftest.py": "import coverage\nimport pytest\n\nown = coverage.Coverage(source=['app'])\nown.start()\n\n\n"
                                    "@pytest.fixture(scope='session', autouse=True)\ndef ending():\n    yield\n    own.stop()\n    own.save()\n"},
                 "stop it in pytest_sessionfinish"),
                ("forkedchild", {"app.py": OWN_APP, "tests/test_child.py": FORKED_COV}, "for a part of the tests"),
                ("restarted", {"tests/test_restart.py": "import coverage\n\n\ndef test_restart():\n    c = coverage.Coverage.current()\n"
                               "    c.stop()\n    c.start()\n"}, "for a part of the tests"),
                *((f"{what}plugin", {"app.py": OWN_APP, "conftest.py": PAUSED_COV, "tests/test_stop.py": text}, "for a part of the tests")
                  for what, text in (("stop", STOP_COV), ("restart", RESTART_COV),
                                     ("importstop", RESTART_COV.replace("def test_stop():\n", "if True:\n") + "\n\ndef test_x():\n    pass\n"))),
                ("stopped", {"conftest.py": "import coverage\n\ncoverage.Coverage.current().stop()\n"}, "for a part of the tests"),
                ("goneatexit", {"conftest.py": "import tempfile\n\nfolder = tempfile.TemporaryDirectory()\n" + OWN_COV.replace(
                    '["app"]', '["app"], data_file=folder.name + "/own"')}, "is gone"),
                ("garbage", {".coveragerc": children, "conftest.py": OWN_COV + "    for n in 'ab':\n        open(own.get_option('run:data_file')"
                             " + '.h\\nTAGGED: v9.9.9 \\x1b[31m' + n, 'w').write('garbage')\n"}, "could not be combined (run it again")):
            rc, res = gate(env, make_project(env, "cov" + name, extra=extra))
            suite = (res.get("checks", {}).get("tests") or [{}])[0]
            rec(f"coverage of {name}: nobody measured every test, so there is a note and no figure",
                rc == 0 and "coverage_percent" not in suite and any(needle in n and n.isprintable() for n in res.get("notes", [])),
                f"rc={rc} missing={res.get('missing')} notes={res.get('notes')} suite={suite}")
            expect_refused(env, f"coverage of {name} with min_coverage", make_project(env, f"cov{name}min", extra={
                **extra, ".conductor/rc-gate.json": json.dumps({"min_coverage": 1})}), "coverage", needle)
        # What the gate runs in a worker of pytest-xdist: pytest-cov starts two measurements there, and any other leaves the file.
        watch = importlib.util.spec_from_file_location("rc_gate_watch", GATE)
        gate_module = importlib.util.module_from_spec(watch)
        sys.modules["rc_gate_watch"] = gate_module
        watch.loader.exec_module(gate_module)
        flag = env.base / "worker-flag"
        run_in = ("import types, coverage\nengine = types.ModuleType('pytest_cov.engine')\n"
                  "exec('def start(c):\\n    c.start()\\ndef stop(c):\\n    c.stop()', engine.__dict__)\n"
                  "a, b, c = (coverage.Coverage(data_file=None) for _ in 'abc')\n")
        for name, lines, want in (("pytest-cov alone, with a no_cover test", "engine.start(a); engine.start(b); engine.stop(b); engine.start(b)", False),
                                  ("one before pytest-cov", "c.start(); engine.start(a); engine.start(b)", False),
                                  ("one during the tests", "engine.start(a); engine.start(b); c.start()", True),
                                  ("a test that stops it", "engine.start(a); engine.start(b); b.stop()", True),
                                  ("a test that erases it", "engine.start(a); engine.start(b); b.erase()", True),
                                  ("a test that erases its data", "engine.start(a); engine.start(b); b.get_data().erase()", True),
                                  ("a test that loads other data", "engine.start(a); engine.start(b); b.load()", True),
                                  ("a test that erases other data", "engine.start(a); engine.start(b); c.get_data().erase()", False),
                                  ("data erased after pytest-cov ended", "engine.start(a); engine.start(b); engine.stop(b); engine.stop(a); "
                                   "c.get_data().erase()", False),
                                  ("a test that starts and stops nothing that runs", "engine.start(a); engine.start(b); c.stop()", False),
                                  ("a second pytest-cov during the tests", "engine.start(a); engine.start(b); engine.start(c)", True)):
            flag.unlink(missing_ok=True)
            r = subprocess.run([sys.executable, "-B", "-c", f"{gate_module.COV_WATCH}watch({str(flag)!r}, True)\n{run_in}{lines}\n"],
                               cwd=env.base, capture_output=True, text=True)
            rec(f"coverage in a worker, {name}: {'noticed' if want else 'nothing to notice'}",
                r.returncode == 0 and flag.exists() == want, r.stderr[-300:])
        # The real pytest-cov and pytest-xdist, where they are installed: a fixture's own measurement, also in the workers.
        for needs, cases in (("pytest_cov", (
                    ("realcov", "--cov=app", {}, 66.67),
                    ("realcovstop", "--cov=app", {"tests/test_stop.py": STOP_COV}, None),
                    *((f"realcov{what}", "--cov=app", {"tests/test_stop.py": STOP_COV.replace(".stop()", call)}, None)
                      for what, call in (("load", ".load()"), ("dataerase", ".get_data().erase()"))),
                    ("realcovappend", "--cov=app --cov-append", {}, 66.67),
                    ("realcovrestart", "--cov=app", {"tests/test_stop.py": RESTART_COV}, None),
                    ("realcovpaused", "--cov=app --cov-context=test", {"tests/test_no_cover.py":
                     "import app\n\n\ndef test_no_cover(no_cover):\n    app.unused()\n"}, 66.67),
                    ("realcovfixture", "--cov=app", {"conftest.py": FIXTURE_COV}, None))),
                ("xdist", (
                    ("realxdist", "--cov=app -n2", {}, 66.67),
                    ("realxdiststop", "--cov=app -n2", {"tests/test_stop.py": STOP_COV}, None),
                    ("realxdistrestart", "--cov=app -n2", {"tests/test_stop.py": RESTART_COV}, None),
                    ("realxdistfixture", "--cov=app -n2", {"conftest.py": FIXTURE_COV}, None),
                    ("realxdistinner", "--cov=app -n2", {"tests/test_inner.py": INNER_COV}, None)))):
            if not all(importlib.util.find_spec(m) for m in ("pytest_cov", needs)):
                print(f"SKIP: coverage with the real {needs} (not installed)", flush=True)
                continue
            for name, args, extra, percent in cases:
                version = importlib.metadata.version("coverage")
                if name == "realcovload" and sys.version_info[:2] == (3, 14) and version == "7.14.0":
                    print(f"SKIP: coverage of {name} (Python 3.14 with coverage {version}: `coverage run -m pytest --cov` "
                          "crashes in this case without the gate, too: 'tool 1 is already in use')", flush=True)
                    continue
                rc, res = gate(env, make_project(env, "cov" + name, extra={
                    "app.py": OWN_APP, "pytest.ini": f"[pytest]\naddopts = {args}\n", **extra}))
                suite = (res.get("checks", {}).get("tests") or [{}])[0]
                rec(f"coverage of {name}: {percent or 'a note and no figure'}", rc == 0 and suite.get("coverage_percent") == percent
                    and any("for a part of the tests" in n for n in res.get("notes", [])) == (percent is None),
                    f"rc={rc} missing={res.get('missing')} notes={res.get('notes')} suite={suite}")
        expect_refused(env, "no README", make_project(env, "noreadme", readme=None), "readme", "no README")
        expect_refused(env, "stub README", make_project(env, "stubreadme", readme="# x\n"), "readme",
                       "characters of text")
        expect_refused(env, "API without API docs", make_project(env, "noapidoc", api_doc=False), "api_docs",
                       "depends on fastapi")
        expect_refused(env, "no version", make_project(env, "nover", version=None), "version", "no version",
                       also=("hardening_findings",))  # no person can name a version that is not there
        dirty = make_project(env, "dirty")
        (dirty / "app.py").write_text("def shorten(url):\n    return url[:8]  # edited\n")
        expect_refused(env, "uncommitted change", dirty, "clean_tree", "app.py")
        stopped = make_project(env, "stoppedcheckpoint")
        script = [sys.executable, str(GATE.parent / "hardening-checkpoint.py"), str(stopped)]
        subprocess.run([*script, "--before"], env=env.environ(), check=True)
        committed = (stopped / "app.py").read_text()
        (stopped / "app.py").write_text(committed + "# fixed\n")
        hook = stopped / ".git" / "hooks" / "pre-commit"
        hook.parent.mkdir(exist_ok=True)
        hook.write_text("#!/bin/sh\necho > .git/at-work\n/bin/sleep 2\n")
        hook.chmod(0o755)
        child = subprocess.Popen([*script, "m"], stdin=subprocess.PIPE, stdout=subprocess.DEVNULL, env=env.environ())
        child.stdin.write(f"fixed {stopped / 'app.py'}\n".encode())
        child.stdin.close()
        for _ in range(300):
            if (stopped / ".git" / "at-work").exists():
                break
            time.sleep(0.1)
        child.kill()
        child.wait()
        hook.write_text("#!/bin/sh\nexit 0\n")
        (stopped / "app.py").write_text(committed)
        expect_refused(env, "a checkpoint of the hardening loop that was killed", stopped, "clean_tree", "makes up for an interrupted index step")
        log = stopped / ".git" / "conductor-hardening-list"
        whole = log.read_text()
        log.write_text(whole + "half a li")
        expect_refused(env, "a list of checkpoints that is damaged", stopped, "clean_tree", "cannot be used")
        log.write_text(whole)
        subprocess.run([*script, "--seen", whole.split()[3]], env=env.environ(), check=True, stdout=subprocess.DEVNULL)
        rc, res = gate(env, stopped)
        rec("the gate goes on when the operator has seen the stopped checkpoint", rc == 0, f"rc={rc} {res.get('missing')} {res.get('notes')}")
        nogit = env.base / "nogit"
        nogit.mkdir()
        (nogit / "README.md").write_text(README)
        expect_refused(env, "not a git repository", nogit, "git", "not a git repository")

        env.fakes("gitleaks", "trivy", "bpc")
        expect_refused(env, "semgrep not installed", make_project(env, "nosast"), "scan_sast",
                       "semgrep: not installed")
        env.fakes("semgrep", "trivy", "bpc")
        expect_refused(env, "gitleaks not installed", make_project(env, "nosecrets"), "scan_secrets",
                       "gitleaks: not installed")
        env.fakes("semgrep", "gitleaks", "bpc")
        expect_refused(env, "trivy not installed", make_project(env, "nodeps"), "scan_dependencies",
                       "trivy: not installed")
        env.fakes(*ALL_FAKES)
        expect_refused(env, "scanner fails", make_project(env, "sastfail"), "scan_sast", "failed (exit 2)",
                       {"FAKE_SEMGREP_EXIT": "2"})
        env.fakes("semgrep", "gitleaks", "trivy")
        expect_refused(env, "bpc not installed", make_project(env, "nobpc"), "compliance_report",
                       "bpc is not on PATH")
        env.fakes(*ALL_FAKES)
        expect_refused(env, "bpc finds no evidence", make_project(env, "bpcfail"), "compliance_report",
                       "found no build evidence", {"FAKE_BPC_EXIT": "3"})

        # ---- a project that is not an API needs no API docs ----
        rc, res = gate(env, make_project(env, "notapi", api=False, api_doc=False))
        rec("a non-API project without API docs is tagged", rc == 0 and res.get("tag") == "v1.2.3-rc.1",
            f"rc={rc} missing={res.get('missing')}")

        # ---- a TypeScript/JS project: npm test with coverage ----
        pkg = json.dumps({"name": "web", "version": "0.4.0", "scripts": {"test": "vitest run --coverage"}})
        node = make_project(env, "nodeproj", api=False, api_doc=False, tests=False,
                            extra={"package.json": pkg})
        (node / "pyproject.toml").unlink()
        git(env, node, "commit", "-qam", "node only")
        env.fakes(*ALL_FAKES, "npm")
        rc, res = gate(env, node)
        suites = res.get("checks", {}).get("tests", [])
        rec("node project: npm test with an LCOV report is tagged v0.4.0-rc.1 with 80% coverage",
            rc == 0 and res.get("tag") == "v0.4.0-rc.1" and suites and suites[0].get("coverage_percent") == 80.0,
            f"rc={rc} missing={res.get('missing')} suites={suites}")
        node2 = make_project(env, "nodenocov", api=False, api_doc=False, tests=False, extra={"package.json": pkg})
        (node2 / "pyproject.toml").unlink()
        git(env, node2, "commit", "-qam", "node only")
        expect_refused(env, "node project without coverage", node2, "coverage", "wrote no coverage report",
                       {"FAKE_NPM_NO_COVERAGE": "1"})

        # ---- Code Hardener's recorded scan covers the categories its scanners ran ----
        server = http.server.ThreadingHTTPServer(("127.0.0.1", 0), FakeCodeHardener)
        threading.Thread(target=server.serve_forever, daemon=True).start()
        ch_env = {"CODEHARDENER_URL": f"http://127.0.0.1:{server.server_address[1]}"}
        hard = {"hardening": {"status": "completed", "lastScanId": "scan-42", "verdict": {"result": "pass", "scanId": "scan-42"}}}

        def ch_project(name: str, extra: dict[str, str] | None = None) -> Path:
            """A project whose HEAD is the commit the fake Code Hardener scan records."""
            p = make_project(env, name, state=hard, extra=extra)
            FakeCodeHardener.commit = git(env, p, "rev-parse", "HEAD").strip()
            FakeCodeHardener.status = "completed"
            return judged(env, p)

        try:
            FakeCodeHardener.scanners = [{"scanner": s, "status": "success"} for s in ("opengrep", "gitleaks", "trivy")]
            env.fakes("bpc")
            rc, res = gate(env, ch_project("chfull"), ch_env)
            covered = res.get("checks", {}).get("scans", {}).get("covered", {})
            rec("Code Hardener scan of the tagged commit covering all three categories is enough without local scanners",
                rc == 0 and set(covered) == {"sast", "secrets", "dependencies"}
                and all(v == "codehardener scan scan-42" for v in covered.values()),
                f"rc={rc} missing={res.get('missing')} covered={covered}")
            env.fakes("gitleaks", "trivy", "bpc")
            rc, res = gate(env, ch_project("chsecreturl"), {"CODEHARDENER_URL": "EXAMPLE-changeme"})
            rec("a refused CODEHARDENER_URL is named as refused and never printed",
                "CODEHARDENER_URL is refused" in json.dumps(res) and "EXAMPLE-changeme" not in json.dumps(res),
                f"rc={rc} codehardener={res.get('checks', {}).get('scans', {}).get('codehardener', {}).get('used')}")
            p = ch_project("chrunning")
            FakeCodeHardener.status = "running"
            expect_refused(env, "Code Hardener scan not completed", p, "scan_sast", "not completed", ch_env)
            p = ch_project("chothercommit")
            FakeCodeHardener.commit = "0" * 40
            expect_refused(env, "Code Hardener scan of another commit", p, "scan_sast", "not the tagged commit", ch_env)
            p = ch_project("chnocommit")
            FakeCodeHardener.commit = None
            expect_refused(env, "Code Hardener scan that records no commit", p, "scan_sast", "records no commit",
                           ch_env)
            env.fakes("bpc")
            FakeCodeHardener.scanners = [{"scanner": "opengrep", "status": "success"},
                                         {"scanner": "gitleaks", "status": "success"},
                                         {"scanner": "trivy", "status": "skipped"}]
            expect_refused(env, "Code Hardener skipped trivy and none is installed",
                           ch_project("chpartial"), "scan_dependencies", "trivy: not installed", ch_env)
            env.fakes("trivy", "bpc")
            rc, res = gate(env, ch_project("chplustrivy"), ch_env)
            covered = res.get("checks", {}).get("scans", {}).get("covered", {})
            rec("a local scanner fills the category Code Hardener did not cover",
                rc == 0 and covered.get("dependencies") == "trivy" and covered.get("sast") == "codehardener scan scan-42",
                f"rc={rc} covered={covered} missing={res.get('missing')}")
            # Code Hardener sends the status success, skipped or error, and a skipReason with skipped. A scanner that gave up
            # takes its own category away. A nameless one and a scan without a known quality level take all three away.
            full = [{"scanner": s, "status": "success"} for s in ("opengrep", "gitleaks", "trivy")]

            def skipped(scanner, reason):
                return {"scanner": scanner, "status": "skipped", **({"skipReason": reason} if reason else {})}

            every = ("scan_dependencies", "scan_sast", "scan_secrets")
            grype = {"scanner": "grype", "status": "success"}
            env.fakes("bpc")
            # Entries that contradict each other, or one that contradicts itself, prove nothing about the scanner that a category needs.
            def done(scanner, **more):
                return {"scanner": scanner, "status": "success", **more}

            contradictions = [
                (f"{tool} listed as {how}", f"chcon{tool}{i}", [*[f for f in full if f["scanner"] != tool], *(entries[::-1] if turned else entries)],
                 "good", (item,), f"{tool} (")
                for item, tool in zip(every, ("trivy", "opengrep", "gitleaks"))
                for i, (how, entries, turned) in enumerate((
                    ("done and as left out by the profile", [done(tool), skipped(tool, "not_in_profile")], False),
                    ("left out by the profile and as done", [done(tool), skipped(tool, "not_in_profile")], True),
                    ("done and as having nothing to scan", [done(tool), skipped(tool, "no_matching_files")], False),
                    ("done and as not installed", [done(tool), skipped(tool, "tool_not_installed")], False),
                    ("done and as skipped without a reason", [done(tool), skipped(tool, None)], False),
                    ("done and as failed", [done(tool), {"scanner": tool, "status": "error"}], False),
                    ("done and without a status", [done(tool), {"scanner": tool}], False),
                    ("done twice", [done(tool), done(tool)], False),
                    ("done with a reason for skipping it", [done(tool, skipReason="not_in_profile")], False),
                    ("done with an error", [done(tool, error="it stopped early")], False)))]
            for label, name, scanners, level, items, needle in (
                    *contradictions,
                    ("a second SAST scanner listed as done and as left out by the profile", "chcontwo", [*full, done("bandit"), skipped("bandit", "not_in_profile")],
                     "good", every[1:2], "bandit ("),
                    ("a second SAST scanner that failed", "cherror", [*full, {"scanner": "bandit", "status": "error"}], "good", every[1:2], "bandit (error)"),
                    ("a secrets scanner that scanned nothing", "chvacuous", [*full, skipped("trufflehog", "vacuous_success")], "good",
                     every[2:], "trufflehog (vacuous_success)"),
                    ("a SAST scanner that is not installed", "chnotool", [*full, skipped("gosec", "tool_not_installed")], "good", every[1:2], "gosec (tool_not_installed)"),
                    # The dependencies rest on trivy: grype does not stand in for it.
                    ("a trivy that failed (it timed out or had no database)", "chtrivyerr", [*full[:2], grype, {"scanner": "trivy", "status": "error"}], "good",
                     every[:1], "trivy (error)"),
                    ("a trivy that is listed as done and again as failed", "chtrivytwice", [*full, grype, {"scanner": "trivy", "status": "error"}], "good",
                     every[:1], "trivy (error)"),
                    ("a trivy that did not finish", "chtrivypart", [*full[:2], grype, skipped("trivy", "analysis_incomplete")], "good",
                     every[:1], "trivy (analysis_incomplete)"),
                    ("a trivy that is not installed", "chtrivytool", [*full[:2], grype, skipped("trivy", "tool_not_installed")], "good",
                     every[:1], "trivy (tool_not_installed)"),
                    ("a trivy that is missing", "chtrivygone", [*full[:2], grype], "good", every[:1], "trivy (not in its results)"),
                    ("a trivy that the profile left out", "chtrivyout", [*full[:2], grype, skipped("trivy", "not_in_profile")], "good",
                     every[:1], "trivy (not_in_profile)"),
                    ("a scanner that failed and is listed again as not needed", "chtwice",
                     [*full, {"scanner": "bandit", "status": "error"}, skipped("bandit", "no_python_project")], "good", every[1:2], "bandit (error)"),
                    ("a scanner that is listed as done and again as failed", "chagain", [*full, {"scanner": "gitleaks", "status": "error"}], "good",
                     every[2:], "gitleaks (error)"),
                    ("a scanner whose name is no text", "chlistname", [*full, {"scanner": ["bandit"], "status": "error"}], "good", every, "without a name"),
                    ("a scanner skipped without a reason", "chnoreason", [*full, skipped("gosec", None)], "good", every[1:2], "gosec (skipped)"),
                    ("a scanner skipped for a reason it does not know", "chnewreason", [*full, skipped("gosec", "a_new_reason")], "good", every[1:2], "a_new_reason"),
                    ("only a scanner that the profile left out", "chleftout", [*full[1:], skipped("opengrep", "not_in_profile")], "good", every[1:2], "semgrep"),
                    ("a scanner without a name", "chnameless", [*full, {"status": "success"}], "good", every, "without a name"),
                    ("scanners that are no list", "chnolist", 7, "good", every, "without a name"),
                    ("a quality level of unknown", "chunknown", full, "unknown", every, "no known quality level"),
                    ("no quality level", "chnolevel", full, None, every, "no known quality level")):
                p = ch_project(name)
                FakeCodeHardener.scanners, FakeCodeHardener.level = scanners, level
                rc, res = gate(env, p, ch_env)
                missing = {m["item"]: m["detail"] for m in res.get("missing") or []}
                rec(f"Code Hardener scan with {label}: refused for {', '.join(items)} only",
                    rc == 1 and sorted(k for k in missing if k.startswith("scan_")) == sorted(items) and needle in missing[items[0]], f"rc={rc} {missing}")
            FakeCodeHardener.level = "good"
            # The review's case, with a local trivy: that one runs, and the category rests on it.
            env.fakes("trivy", "bpc")
            FakeCodeHardener.scanners = [*full, skipped("trivy", "not_in_profile"), {"scanner": "grype", "status": "error"}]
            p = ch_project("chconlocal")
            rc, res = gate(env, p, ch_env)
            said = git(env, p, "tag", "-l", "--format=%(contents)") if rc == 0 else ""
            rec("a trivy listed as done and as left out by the profile: the local trivy runs, and the tag names that one",
                rc == 0 and res["checks"]["scans"]["covered"].get("dependencies") == "trivy" and "scan (dependency): trivy" in said
                and "rests on trivy" not in said and "not run: trivy" not in said, f"rc={rc} missing={res.get('missing')} {said}")
            FakeCodeHardener.scanners = [*full[:2], {"scanner": "trivy", "status": "error"}]
            rc, res = gate(env, ch_project("chfaillocal"), ch_env)
            rec("a trivy that failed in Code Hardener: the local trivy covers the dependencies",
                rc == 0 and res["checks"]["scans"]["covered"].get("dependencies") == "trivy", f"rc={rc} missing={res.get('missing')}")
            env.fakes("bpc")
            for name, extra, told in (("chgrypetwice", [grype, skipped("grype", "not_in_profile")], "grype (listed 2 times: not_in_profile, success)"),
                                      ("chtrivyalone", [], None), ("chgrypeabsent", [skipped("grype", "tool_not_installed")], "grype (tool_not_installed)"),
                                      ("chgrypeerror", [{"scanner": "grype", "status": "error"}], "grype (error)"), ("chgrypetoo", [grype], None)):
                FakeCodeHardener.scanners = [*full, *extra]
                p = ch_project(name)
                rc, res = gate(env, p, ch_env)
                notes = [n for n in res.get("notes") or [] if "rests on trivy" in n]
                said = git(env, p, "tag", "-l", "--format=%(contents)") if rc == 0 else ""
                rests = res.get("checks", {}).get("scans", {}).get("codehardener", {}).get("rests_on")
                rec(f"Code Hardener's trivy is enough for the dependencies ({told or ('grype succeeded too' if extra else 'no other scanner')}), and the output says so",
                    rc == 0 and "scan (dependency): codehardener scan scan-42 (rests on trivy)" in said and "(rests on opengrep)" in said
                    and rests == {"sast": ["opengrep"], "secrets": ["gitleaks"], "dependencies": ["trivy"]}
                    and ([told in n for n in notes] == [True] if told else not notes), f"rc={rc} missing={res.get('missing')} notes={notes} {said}")
            FakeCodeHardener.scanners = [*full, grype]
            FakeCodeHardener.findings = [{"id": "g1", "severity": "high", "scanner": "grype"}]
            rc, res = gate(env, ch_project("chgrypefound"), ch_env)
            items = [m["item"] for m in res.get("missing") or []]
            rec("a HIGH finding of grype still refuses the release when trivy found nothing",
                rc == 1 and "critical_findings" in items and not [i for i in items if i.startswith("scan_")], f"rc={rc} {res.get('missing')}")
            FakeCodeHardener.findings = []
            FakeCodeHardener.scanners, FakeCodeHardener.level = [*full, skipped("gosec", "no_matching_files"), skipped("bandit", "not_in_profile")], "poor"
            rc, res = gate(env, ch_project("chskipped"), ch_env)
            rec("a Code Hardener scanner that had nothing to scan, or that the profile left out, takes nothing away", rc == 0,
                f"rc={rc} missing={res.get('missing')}")
            rec("the one that the profile left out is named in the report", res["checks"]["scans"]["codehardener"].get("not_run") == ["bandit"],
                res["checks"]["scans"]["codehardener"])
            FakeCodeHardener.scanners = full
            FakeCodeHardener.findings = [{"id": f"h{i}", "severity": "low", "scanner": "trivy"} for i in range(55)] \
                + [{"id": "s1", "severity": "high", "scanner": "gitleaks"}]  # refused as a secret only, not as a HIGH finding too
            expect_refused(env, "a Code Hardener secrets finding on page 2 (50 per page)", ch_project("chpaged"),
                           "secret_findings", "codehardener:s1", ch_env)
            FakeCodeHardener.findings = [{"id": "h1", "severity": "high", "scanner": "trivy"}]
            expect_refused(env, "a HIGH finding of Code Hardener", ch_project("chhigh"), "critical_findings", "codehardener:h1 (HIGH)", ch_env)
            # Its way out: the scan still counts when only .conductor/rc-gate.json changed since, and gitleaks read that file.
            before_since = FakeCodeHardener.scanners
            FakeCodeHardener.scanners = [{"scanner": x, "status": "success"} for x in ("opengrep", "gitleaks", "trivy")]
            conf = ".conductor/rc-gate.json"

            def put(p: Path, files: dict[str, str | None], msg: str = "c") -> None:
                for name, text in files.items():
                    (p / name).parent.mkdir(parents=True, exist_ok=True)
                    if text is None:
                        (p / name).unlink()
                    else:
                        (p / name).write_text(text)
                    git(env, p, "add", "--", name)
                git(env, p, "commit", "-qm", msg, "--allow-empty")

            def entry(reason: str = "no fixed version yet") -> str:
                return json.dumps({"exceptions": [{"finding": "codehardener:h1", "reason": reason, "confirmed_by": "A. Person"}]})

            env.fakes("gitleaks", "bpc")
            p = ch_project("chsince")
            rc, res = gate(env, p, ch_env)
            copied = res.get("checks", {}).get("exceptions", {}).get("to_copy", [])
            text = gate(env, p, ch_env, "--format", "text")[1].get("_stdout", "")
            FakeCodeHardener.findings = [{"id": "h1", "severity": "critical", "scanner": "trivy"}]
            crit = gate(env, p, ch_env)[1]
            FakeCodeHardener.findings = [{"id": "s1", "severity": "medium", "scanner": "gitleaks"}]
            by_gitleaks = gate(env, p, ch_env)[1]
            FakeCodeHardener.findings = [{"id": "h1", "severity": "high", "scanner": "trivy"}]
            advice = {name: f"commit only {conf}" in x and "do not scan again" in x for name, x in (
                ("text", text), ("JSON", str(res.get("missing"))), ("CRITICAL", str(crit.get("missing"))), ("gitleaks", str(by_gitleaks.get("missing"))))}
            rec("Code Hardener: the refusal says to commit only the exceptions file and not to scan again, also as JSON, for a CRITICAL finding and for a secret",
                all(advice.values()) and [m["item"] for m in by_gitleaks.get("missing", [])] == ["secret_findings"], f"has the advice: {advice}")
            state = json.loads((p / "conductor-state.json").read_text())  # as the instructions after a refusal say: written, not committed
            (p / "conductor-state.json").write_text(json.dumps({**state, **(res.get("state_patch") or {})}))
            put(p, {conf: json.dumps({"exceptions": [{**e, "reason": "no fixed version yet", "confirmed_by": "A. Person"} for e in copied]})})
            put(p, {conf: entry("a better reason")})
            put(p, {}, "nothing changed")
            rc2, res = gate(env, p, ch_env)
            rec("Code Hardener: the printed entry, committed after the scan, is applied and the scan still counts",
                rc == 1 and [e["finding"] for e in copied] == ["codehardener:h1"] and rc2 == 0
                and any("only .conductor/rc-gate.json changed" in n for n in res.get("notes") or [])
                and res["checks"]["scans"]["codehardener"].get("commit") == FakeCodeHardener.commit, f"rc={rc},{rc2} {res.get('missing')} {res.get('notes')}")
            att = p / "compliance-evidence" / "attestations" / "v1.2.3-rc.1.intoto.jsonl"
            names = [b["name"] for b in json.loads(base64.b64decode(json.loads(att.read_text())["payload"]))["predicate"]["runDetails"]["byproducts"]] if att.is_file() else []
            rec("Code Hardener: the provenance names every evidence file once", names and len(names) == len(set(names)), f"{names}")
            for name, what, data in (("chsinceutf16", "UTF-16", entry().encode("utf-16")), ("chsincenul", "a NUL byte", entry().encode() + b"\0"),
                                     ("chsincelatin", "a byte that is not UTF-8", entry("caf").encode() + b"\xe9")):
                p = ch_project(name)
                (p / conf).parent.mkdir(exist_ok=True)
                (p / conf).write_bytes(data)
                git(env, p, "add", "--", conf)
                git(env, p, "commit", "-qm", "odd")
                put(p, {conf: entry("one")})
                put(p, {conf: entry("two")})
                expect_refused(env, f"after Code Hardener's scan, one version of the exceptions file has {what}", p, "scan_sast",
                               "not plain UTF-8 text", ch_env, also=("scan_dependencies",))
            p = ch_project("chsinceunread")
            put(p, {conf: entry()})
            pages = FakeCodeHardener.findings
            FakeCodeHardener.findings = [{"severity": "high", "scanner": "trivy"}]  # without an id: the list cannot be used
            rc, res = gate(env, p, ch_env)
            FakeCodeHardener.findings = pages
            rec("Code Hardener: a scan whose findings cannot be read is not said to count", rc == 1 and not any("it counts because" in n for n in res.get("notes") or [])
                and any("could not all be read" in m["detail"] for m in res.get("missing", [])), f"{res.get('notes')} {res.get('missing')}")
            p = ch_project("chsinceempty")
            put(p, {}, "nothing changed")
            FakeCodeHardener.findings = []
            rc, res = gate(env, p, ch_env)
            rec("Code Hardener: commits without a change after the scan are no problem", rc == 0, f"rc={rc} {res.get('missing')}")
            FakeCodeHardener.findings = [{"id": "h1", "severity": "high", "scanner": "trivy"}]
            p = ch_project("chsincesecret")
            put(p, {conf: entry()})
            leaked = json.dumps([{"ruleId": "generic-api-key", "message": {"text": "s"}, "locations": [{"physicalLocation": {
                "artifactLocation": {"uri": conf}, "region": {"startLine": 1}}}]}])
            expect_refused(env, "a secret in the exceptions file committed after Code Hardener's scan", p, "secret_findings",
                           f"sarif:gitleaks:generic-api-key@{conf}:1", {**ch_env, "FAKE_GITLEAKS_RESULTS": leaked})
            env.fakes("bpc")
            expect_refused(env, "the exceptions file changed after Code Hardener's scan and gitleaks is missing", p, "scan_sast",
                           "could not be checked for secrets: gitleaks: not installed", ch_env, also=("scan_secrets", "scan_dependencies"))
            env.fakes("gitleaks", "bpc")
            for name, what, steps in (
                    ("chsinceother", "app.py: changed too", [{conf: entry(), "app.py": "def shorten(url):\n    return url[:8]  # edited\n"}]),
                    ("chsinceback", "app.py: changed and changed back", [{"app.py": "x = 1\n"}, {"app.py": None}, {conf: entry()}]),
                    ("chsinceconductor", "another file in .conductor/", [{conf: entry(), ".conductor/other.json": "{}"}])):
                p = ch_project(name)
                same = (p / "app.py").read_text()
                for step in steps:
                    put(p, {k: same if v is None else v for k, v in step.items()})
                expect_refused(env, f"after Code Hardener's scan, {what}", p, "scan_sast", "not the tagged commit", ch_env,
                               also=("scan_dependencies",) if name == "chsinceback" else ("scan_dependencies", "hardening_findings"))
            p = ch_project("chsincelink")
            (p / "docs").mkdir(exist_ok=True)
            (p / ".conductor").mkdir(exist_ok=True)
            (p / conf).symlink_to("../app.py")
            git(env, p, "add", "--", conf)
            git(env, p, "commit", "-qm", "a link")
            rc, res = gate(env, p, ch_env)
            rec("after Code Hardener's scan, the exceptions file became a link: the scan does not count",
                rc == 1 and any(m["item"] == "scan_sast" and "not a regular file" in m["detail"] for m in res.get("missing", [])), f"{res.get('missing')}")
            for name, side, want in (("chsincemerge", {conf: entry()}, 0), ("chsincemerge2", {"app.py": "x = 1\n"}, 1)):
                p = ch_project(name)
                main_branch = git(env, p, "branch", "--show-current").strip()
                same = (p / "app.py").read_text()
                git(env, p, "switch", "-qc", "side")
                put(p, side)
                if "app.py" in side:
                    put(p, {"app.py": same, conf: entry()})
                git(env, p, "switch", "-q", main_branch)
                put(p, {}, "main went on")
                git(env, p, "merge", "-q", "--no-ff", "-m", "merge", "side")
                rc, res = gate(env, p, ch_env)
                rec(f"after Code Hardener's scan, a merged branch that changed {'another file, and changed it back' if want else 'only the exceptions file'}: "
                    + ("the scan does not count" if want else "it counts"), rc == want, f"rc={rc} {res.get('missing')}")
            p = ch_project("chsinceapart")
            head = git(env, p, "rev-parse", "HEAD").strip()
            git(env, p, "commit", "-q", "--amend", "--no-edit", "--date", "2020-01-01T00:00:00Z")
            FakeCodeHardener.commit = head
            expect_refused(env, "Code Hardener's scan of a commit that is not in the history", p, "scan_sast", "not the tagged commit", ch_env, also=("scan_dependencies",))
            FakeCodeHardener.scanners = before_since
            FakeCodeHardener.findings = [{"id": f"m{i}", "severity": "low", "scanner": "trivy"} for i in range(56)]
            FakeCodeHardener.total_override = 60
            env.fakes(*ALL_FAKES)  # its scan is then not used: the local scanners cover the categories
            expect_refused(env, "Code Hardener pages that do not add up to the stated total", ch_project("chshort"),
                           "critical_findings", "not the stated total 60", ch_env)
            FakeCodeHardener.total_override = None
            # Review 4: a finding without an id is refused, not dropped; a missing severity is CRITICAL; a
            # disposition (ignored, false_positive, ...) made in Code Hardener waives nothing. When the findings
            # cannot all be read, the scan is not used and the local scanners cover the categories.
            for label, name, finding, local, needle in (
                    ("a Code Hardener finding without an id", "chnoid",
                     {"severity": "critical", "scanner": "opengrep"}, True, "have no id"),
                    ("a Code Hardener secrets finding whose id is null", "chnullid",
                     {"id": None, "severity": "medium", "scanner": "gitleaks"}, True, "have no id"),
                    ("a Code Hardener finding with no severity", "chnosev", {"id": "n1", "scanner": "opengrep"},
                     False, "codehardener:n1 (severity not stated"),
                    ("a CRITICAL Code Hardener finding marked ignored in Code Hardener", "chignored",
                     {"id": "ig1", "severity": "critical", "scanner": "opengrep", "status": "ignored"},
                     False, "codehardener:ig1 (Code Hardener status ignored: not a waiver)")):
                FakeCodeHardener.findings = [finding]
                env.fakes(*(ALL_FAKES if local else ("bpc",)))
                expect_refused(env, label, ch_project(name), "critical_findings", needle, ch_env)
            hardening_cases(env, ch_project, ch_env)
            # A committed suppression Code Hardener's scanners may honour: its scan does not count for that
            # category unless the suppression is excepted (the local scanner, which honours none, is missing here).
            FakeCodeHardener.findings = [{"id": "f1", "severity": "low", "title": "demo", "scanner": "opengrep"}]
            env.fakes("semgrep", "trivy", "bpc")
            allow = {"tool.py": "VALUE = 'fixture'  # gitleaks:allow\n"}
            expect_refused(env, "a committed gitleaks:allow with only Code Hardener scanning secrets",
                           ch_project("chsuppressed", allow), "scan_secrets", "suppression:tool.py:1", ch_env)
            p = ch_project("chsuppressexcepted", {**allow, ".conductor/rc-gate.json": json.dumps({"exceptions": [
                {"finding": "suppression:tool.py:1", "reason": "fixture string, reviewed"}]})})
            rc, res = gate(env, p, ch_env)
            applied = res.get("checks", {}).get("exceptions", {}).get("applied", [])
            rec("the same suppression listed as an exception: Code Hardener's scan counts, the exception is recorded",
                rc == 0 and res.get("checks", {}).get("scans", {}).get("covered", {}).get("secrets")
                == "codehardener scan scan-42" and [(a.get("finding"), a.get("kinds")) for a in applied]
                == [("suppression:tool.py:1", "suppression")], f"rc={rc} missing={res.get('missing')} {applied}")
            FakeCodeHardener.findings = [{"id": "f1", "severity": "low", "title": "demo", "scanner": "opengrep"}]
            env.fakes("gitleaks", "trivy", "bpc")
            expect_refused(env, "Code Hardener set but no scan recorded", make_project(env, "chnoscan"), "scan_sast",
                           "hardening.lastScanId", ch_env)
            # A run dropped on purpose has no state, but the scan of the candidate is recorded in a file of its own.
            p = make_project(env, "chdropped")
            git(env, p, "rm", "-q", "conductor-state.json")
            git(env, p, "commit", "-qm", "reset")
            excepted(env, p, {})
            (p / "conductor-state.json").write_text(json.dumps(hard))
            FakeCodeHardener.commit = git(env, p, "rev-parse", "HEAD").strip()
            FakeCodeHardener.scanners = [{"scanner": s, "status": "success"} for s in ("opengrep", "gitleaks", "trivy")]
            env.fakes("bpc")
            rc, res = gate(env, p, ch_env)
            rec("after a dropped run the recorded Code Hardener scan counts", rc == 0
                and res.get("checks", {}).get("scans", {}).get("covered", {}).get("sast") == "codehardener scan scan-42", f"rc={rc} missing={res.get('missing')}")
        finally:
            server.shutdown()

        # ---- signed provenance ----
        env.fakes(*ALL_FAKES)
        key = env.base / "signing.pem"
        kgen = subprocess.run(["openssl", "genpkey", "-algorithm", "ed25519", "-out", str(key)],
                              env=env.environ(), capture_output=True)
        if kgen.returncode != 0:
            rec("openssl can make an Ed25519 key for the signing test", False, kgen.stderr.decode()[-200:])
        else:
            signed = make_project(env, "signed")
            rc, res = gate(env, signed, {"CONDUCTOR_RC_SIGNING_KEY": str(key)})
            att = signed / "compliance-evidence" / "attestations" / "v1.2.3-rc.1.intoto.jsonl"
            envelope = json.loads(att.read_text()) if att.is_file() else {}
            sigs = envelope.get("signatures") or []
            ok = False
            if rc == 0 and len(sigs) == 1:
                payload = base64.b64decode(envelope["payload"])
                t = b"application/vnd.in-toto+json"
                pae = b"DSSEv1 %d %s %d %s" % (len(t), t, len(payload), payload)
                (env.base / "pae").write_bytes(pae)
                (env.base / "sig").write_bytes(base64.b64decode(sigs[0]["sig"]))
                pub = signed / res["evidence_dir"] / "provenance-signing-key.pub.pem"
                v = subprocess.run(["openssl", "pkeyutl", "-verify", "-pubin", "-inkey", str(pub), "-rawin", "-in",
                                    str(env.base / "pae"), "-sigfile", str(env.base / "sig")],
                                   env=env.environ(), capture_output=True)
                ok = v.returncode == 0
            rec("signed provenance: the DSSE signature verifies against the published public key", ok,
                f"rc={rc} sigs={sigs} missing={res.get('missing')}")
            rec("signed provenance: still SLSA Build L1 (an operator key is not a hosted platform)",
                res.get("checks", {}).get("provenance", {}).get("slsa_build_level") == 1
                and "operator key" in res.get("checks", {}).get("provenance", {}).get("slsa_note", ""), "")
            bad = make_project(env, "badkey")
            (env.base / "notakey.pem").write_text("not a key\n")
            expect_refused(env, "unusable signing key", bad, "provenance", "signing with CONDUCTOR_RC_SIGNING_KEY",
                           {"CONDUCTOR_RC_SIGNING_KEY": str(env.base / "notakey.pem")})
            # An openssl that returns a corrupted signature: the gate's own verification must catch it.
            env.fakes(*ALL_FAKES)
            corrupt = env.fakebin / "openssl"
            corrupt.write_text(CORRUPTING_OPENSSL)
            corrupt.chmod(0o755)
            expect_refused(env, "a signature that does not verify", make_project(env, "badsig"), "provenance",
                           "did not verify", {"CONDUCTOR_RC_SIGNING_KEY": str(key),
                                              "REAL_OPENSSL": str(env.sysbin / "openssl")})

        # ---- never writes or reads outside the project through a link ----
        env.fakes(*ALL_FAKES)
        outside = env.base / "OUTSIDE"
        outside.mkdir()
        p = make_project(env, "danglinglink")
        (p / "compliance-evidence" / "attestations").mkdir(parents=True)
        (p / "compliance-evidence" / "attestations" / "v1.2.3-rc.1.intoto.jsonl").symlink_to(outside / "pwned.txt")
        rc, res = gate(env, p)
        rec("a dangling link at the provenance path: refused, nothing written outside, no tag",
            rc == 1 and [m["item"] for m in res.get("missing", [])] == ["provenance"]
            and not (outside / "pwned.txt").exists() and tags(env, p) == [], f"rc={rc} missing={res.get('missing')}")
        p = make_project(env, "linkeddir")
        (p / "compliance-evidence").symlink_to(outside)
        git(env, p, "add", "compliance-evidence")
        git(env, p, "commit", "-qm", "linked evidence dir")
        rc, res = gate(env, p)
        rec("a linked compliance-evidence directory: refused, nothing written outside, no tag",
            rc == 1 and [m["item"] for m in res.get("missing", [])] == ["provenance"]
            and list(outside.iterdir()) == [] and tags(env, p) == [], f"rc={rc} missing={res.get('missing')}")
        p = make_project(env, "linkedevidence")
        (p / ".conductor").mkdir(exist_ok=True)
        (p / ".conductor" / "rc").symlink_to(outside)
        rc, res = gate(env, p)
        rec("a linked .conductor/rc evidence directory: usage error (exit 2), nothing written outside",
            rc == 2 and list(outside.iterdir()) == [] and tags(env, p) == [], f"rc={rc} res={str(res)[:300]}")
        p = make_project(env, "existingprov")
        (p / "compliance-evidence" / "attestations").mkdir(parents=True)
        (p / "compliance-evidence" / "attestations" / "v1.2.3-rc.1.intoto.jsonl").write_text("earlier\n")
        rc, res = gate(env, p)
        rec("existing provenance for the tag is never overwritten: refused, file unchanged",
            rc == 1 and [m["item"] for m in res.get("missing", [])] == ["provenance"]
            and (p / "compliance-evidence" / "attestations" / "v1.2.3-rc.1.intoto.jsonl").read_text() == "earlier\n",
            f"rc={rc} missing={res.get('missing')}")
        (outside / "lcov.info").write_text("TN:\nSF:a.py\nLF:10\nLH:10\nend_of_record\n")
        p = make_project(env, "linkedcov", extra={
            ".conductor/rc-gate.json": json.dumps({"test_command": ["python3", "-c", "import os; print('1 passed in 0.01s'); os.utime("
                                                                     f"{str(outside / 'lcov.info')!r})"],
                                                   "coverage_report": "covdir/lcov.info"})})
        (p / "covdir").symlink_to(outside)
        git(env, p, "add", "covdir")
        git(env, p, "commit", "-qm", "linked coverage dir")
        expect_refused(env, "a coverage report reached through a linked directory", p, "coverage", "did not write")

        # ---- stale evidence, released versions, skipped suites, uncommitted gate settings ----
        p = make_project(env, "stalecov", extra={
            "cov/lcov.info": "TN:\nSF:app.py\nLF:4\nLH:4\nend_of_record\n",
            ".conductor/rc-gate.json": json.dumps({"test_command": ["python3", "-c", "print('1 passed in 0.01s')"],
                                                   "coverage_report": "cov/lcov.info"})})
        os.utime(p / "cov" / "lcov.info", (1_000_000_000, 1_000_000_000))
        expect_refused(env, "a coverage report the test run did not write", p, "coverage", "did not write")
        node3 = make_project(env, "nodestale", api=False, api_doc=False, tests=False,
                             extra={"package.json": pkg, ".gitignore": "coverage/\n"})
        (node3 / "pyproject.toml").unlink()
        git(env, node3, "commit", "-qam", "node only")
        (node3 / "coverage").mkdir()
        (node3 / "coverage" / "lcov.info").write_text("TN:\nSF:x.js\nLF:2\nLH:2\nend_of_record\n")
        os.utime(node3 / "coverage" / "lcov.info", (1_000_000_000, 1_000_000_000))
        env.fakes(*ALL_FAKES, "npm")
        rc, res = gate(env, node3)
        node_cov = [s.get("coverage_percent") for s in res.get("checks", {}).get("tests", [])]
        rec("a stale ignored coverage/ in the working tree does not count (the run's own report in the checkout does)"
            " and does not block the tag", rc == 0 and node_cov == [80.0], f"rc={rc} cov={node_cov} {res.get('missing')}")
        env.fakes(*ALL_FAKES)
        p = make_project(env, "released")
        git(env, p, "tag", "-a", "v1.2.3", "-m", "final")
        rc, res = gate(env, p)
        rec("an already released version is refused under 'version', and no rc tag is added",
            rc == 1 and [m["item"] for m in res.get("missing", [])] == ["version"]
            and "already released" in json.dumps(res.get("missing")) and tags(env, p) == ["v1.2.3"],
            f"rc={rc} missing={res.get('missing')} tags={tags(env, p)}")
        p = make_project(env, "allskipped", extra={"tests/test_skip.py": "import pytest\n\n\n"
                                                    "@pytest.mark.skip(reason='x')\ndef test_x():\n    pass\n"})
        (p / "tests" / "test_app.py").unlink()
        git(env, p, "commit", "-qam", "only skipped tests")
        expect_refused(env, "a suite whose every test is skipped", p, "tests", "no test passed")
        p = make_project(env, "dirtyconfig", extra={".conductor/rc-gate.json": json.dumps({"min_coverage": 99.5})})
        (p / ".conductor" / "rc-gate.json").write_text(json.dumps({**NO_SCAN, "min_coverage": 0}))
        expect_refused(env, "an uncommitted edit to .conductor/rc-gate.json", p, "clean_tree", "rc-gate.json",
                       also=("coverage",))

        # An ignored conftest.py that patches the code under test makes a failing commit pass; refused.
        p = make_project(env, "ignoredpatch", failing=True, extra={".gitignore": "conftest.py\n"})
        (p / "conftest.py").write_text("import sys, os\nsys.path.insert(0, os.path.dirname(__file__))\n"
                                       "import app\napp.shorten = lambda url: 'nope'\n")
        expect_refused(env, "an ignored conftest.py in the working tree (the checkout's tests never load it)", p,
                       "tests", "1 failed")
        # Installed dependencies at the root are accepted when ignored; any other ignored file is refused.
        p = make_project(env, "ignoredok", extra={".gitignore": "node_modules/\n.venv/\n.env\n"})
        (p / "node_modules" / "left-pad").mkdir(parents=True)
        (p / "node_modules" / "left-pad" / "index.js").write_text("module.exports = 1;\n")
        (p / ".venv").mkdir()
        (p / ".venv" / "pyvenv.cfg").write_text("home = /usr/bin\n")
        rc, res = gate(env, p)
        rec("ignored node_modules/ and .venv/ at the root do not block the tag",
            rc == 0 and res.get("tag") == "v1.2.3-rc.1", f"rc={rc} missing={res.get('missing')}")
        p = make_project(env, "ignoredenv", extra={".gitignore": ".env\n"})
        (p / ".env").write_text("APP_MODE=local\n")
        for name, body in ((".env", "APP_MODE=local\n"), (".DS_Store", "x"), (".idea/workspace.xml", "<x/>"),
                           (".pytest_cache/v/cache/nodeids", "[]"), ("__pycache__/app.cpython-39.pyc", "x")):
            (p / name).parent.mkdir(parents=True, exist_ok=True)
            (p / name).write_text(body)
        (p / ".gitignore").write_text(".env\n.DS_Store\n.idea/\n.pytest_cache/\n__pycache__/\n")
        git(env, p, "commit", "-qam", "ignore local files")
        rc, res = gate(env, p)
        rec("ignored .env, .DS_Store, .idea/, .pytest_cache/ and __pycache__/ in the working tree (unreachable from "
            "the checkout) do not block the tag", rc == 0, f"rc={rc} missing={res.get('missing')}")
        # An ignored __pycache__ file whose header matches app.py (mtime and size) holds other code: Python
        # runs it instead of the committed source, so a failing commit would pass. Refused.
        from importlib._bootstrap_external import _code_to_timestamp_pyc
        p = make_project(env, "plantedpyc", failing=True, extra={".gitignore": "__pycache__/\n"})
        st = (p / "app.py").stat()
        code = compile("def shorten(url):\n    return 'nope'\n", str(p / "app.py"), "exec")
        # Built by hand: cache_from_source follows a PYTHONPYCACHEPREFIX the gate's subprocesses do not get.
        pyc = p / "__pycache__" / f"app.{sys.implementation.cache_tag}.pyc"
        pyc.parent.mkdir()
        pyc.write_bytes(bytes(_code_to_timestamp_pyc(code, int(st.st_mtime), st.st_size)))
        used = subprocess.run([sys.executable, "-c", "import app; print(app.shorten('https://example.com'))"],
                              cwd=p, env=env.environ(), capture_output=True, text=True).stdout.strip()
        rec("planted .pyc: Python runs it instead of app.py (the attack is real)", used == "nope", f"got {used!r}")
        expect_refused(env, "an ignored __pycache__/ .pyc whose header matches the source (the checkout has none)",
                       p, "tests", "1 failed")
        p = make_project(env, "sourcelesspyc", extra={".gitignore": "*.pyc\n"})
        (p / "helper.pyc").write_bytes(bytes(_code_to_timestamp_pyc(compile("X = 1\n", "helper.py", "exec"), 0, 0)))
        rc, res = gate(env, p)
        rec("an ignored lone helper.pyc in the working tree (not in the checkout) does not block the tag", rc == 0,
            f"rc={rc} missing={res.get('missing')}")
        # conductor-state.json is exempt from the clean-tree check, so it cannot waive the API docs.
        p = make_project(env, "stateapioff", api_doc=False, state={"project_characteristics": {"has_api": False}})
        expect_refused(env, "has_api=false in conductor-state.json on a FastAPI project", p, "api_docs", "fastapi")

        # ---- files in the gate's own directories take part in no test run unless the gate wrote them ----
        def expect_stray(label: str, repo: Path, needle: str, also: tuple[str, ...] = ()) -> None:
            rc, res = gate(env, repo)
            items = [m.get("item") for m in res.get("missing", [])]
            detail = " ".join(m.get("detail", "") for m in res.get("missing", []))
            rec(f"{label}: refused under 'clean_tree' naming {needle!r}, no tag and no provenance",
                rc == 1 and items == ["clean_tree", *also] and needle in detail and tags(env, repo) == []
                and not any(a.endswith(".intoto.jsonl") for a in attestations(repo)),
                f"rc={rc} missing={res.get('missing')} tags={tags(env, repo)}")

        planted_conftest = ("def pytest_collection_modifyitems(session, config, items):\n"
                            "    items[:] = [i for i in items if 'attestations' in str(i.fspath)]\n")
        # The committed test fails; an untracked conftest.py and test module in the attestations directory
        # deselect it and pass in its place. The gate must refuse, not tag.
        p = make_project(env, "attconftest", failing=True)
        (p / ATT).mkdir(parents=True)
        (p / ATT / "conftest.py").write_text(planted_conftest)
        (p / ATT / "test_ok.py").write_text("def test_ok():\n    assert True\n")
        expect_stray("an untracked conftest.py in compliance-evidence/attestations/ hiding a failing test", p,
                     f"{ATT}/conftest.py", also=("tests",))
        # compliance-evidence/ holds a committed file, so git lists the ignored attestations/ directory whole.
        p = make_project(env, "attignored", failing=True, extra={".gitignore": f"{ATT}/\n",
                                                                 "compliance-evidence/README.md": "Evidence.\n"})
        (p / ATT).mkdir(parents=True)
        (p / ATT / "conftest.py").write_text(planted_conftest)
        (p / ATT / "test_ok.py").write_text("def test_ok():\n    assert True\n")
        expect_stray("an ignored compliance-evidence/attestations/ holding a conftest.py", p, f"{ATT}/conftest.py",
                     also=("tests",))
        p = make_project(env, "rcdirplant")
        (p / ".conductor" / "rc" / "v9.9.9-rc.1").mkdir(parents=True)
        (p / ".conductor" / "rc" / "v9.9.9-rc.1" / "conftest.py").write_text("import os\n")
        expect_stray("an untracked conftest.py in .conductor/rc/<tag>/", p, ".conductor/rc/v9.9.9-rc.1/conftest.py")
        p = make_project(env, "cacheplant", extra={".gitignore": ".conductor-cache/\n"})
        (p / ".conductor-cache").mkdir()
        (p / ".conductor-cache" / "planted.test.js").write_text("test('ok', () => {});\n")
        expect_stray("an ignored .conductor-cache/ holding a test module", p, ".conductor-cache/planted.test.js")
        # The conductor's own cache files, ignored or not, do not block the tag.
        p = make_project(env, "cacheok", extra={".gitignore": ".conductor-cache/\n"})
        (p / ".conductor-cache").mkdir()
        for name in ("audit-outbox.json", "audit-outbox.lock", "prior_state.json", "conductor_last_phase", "conductor_run_phase",
                     "phase_entered_6"):
            (p / ".conductor-cache" / name).write_text("{}\n")
        (p / ".conductor-phase-not-saved").write_text("")  # the phase hook's note on a failed save
        rc, res = gate(env, p)
        rec("the conductor's .conductor-cache files do not block the tag",
            rc == 0 and res.get("tag") == "v1.2.3-rc.1", f"rc={rc} missing={res.get('missing')}")
        for n, ignore in enumerate((".conductor-cache/\n", "node_modules/\n")):  # the mark that the kernel leaves when two state files name a run
            p = make_project(env, f"cachemark{n}", extra={".gitignore": ignore})
            (p / ".conductor-cache").mkdir()
            (p / ".conductor-cache/two_runs").write_text("")
            rc, res = gate(env, p)
            rec(f"nor does its mark for two runs, {'not ' if n else ''}ignored by git", rc == 0 and res.get("tag") == "v1.2.3-rc.1", f"rc={rc} missing={res.get('missing')}")

        # Every file that the instructions, the hooks and the scripts leave in .conductor-cache/ in a normal run: none may stop the release.
        # Not round-findings.json, which goes when the round is recorded (below), and not the note of a run paused at its
        # token cap: that run is not finished, so the note must stop the release (item token_cap, tested below).
        written = cache_names(ROOT)
        rec("the names of the cache files are found", {"round-findings.json", "escalation-words.txt", "escalation-question.txt", "backlog-evidence.txt", "conductor_last_phase", "conductor_run_phase",
                                                      "audit-outbox.json"} <= set(written), str(written))
        for n, ignore in enumerate((".conductor-cache/\n", "node_modules/\n")):
            p = make_project(env, f"cachewritten{n}", extra={".gitignore": ignore})
            (p / ".conductor-cache").mkdir()
            for name in {*written, "review-budget.lock", "audit-events.jsonl", "cold_start_count", "two_runs"} - {"round-findings.json", "TOKEN-CAP-PAUSED.txt"}:  # the first two added: conductor-kernel; the last two: releases before one run per folder
                (p / ".conductor-cache" / name).write_text("[]\n")
            rc, res = gate(env, p)
            rec(f"what a run with a review round leaves there does not block the tag ({'not ' if n else ''}ignored by git)", rc == 0 and res.get("tag") == "v1.2.3-rc.1", f"rc={rc} missing={res.get('missing')}")
        p = make_project(env, "notsavedlike")
        (p / ".conductor-phase-not-saved.py").write_text("")
        expect_stray("a file whose name only begins like the hook's note on a failed save", p, ".conductor-phase-not-saved.py")
        p = make_project(env, "outboxbeside")
        (p / ".conductor-audit-outbox.json").write_text("{}\n")
        expect_stray("the audit queue beside the state file, there only when .conductor-cache/ could not be written", p, ".conductor-audit-outbox.json")
        # That the emitter takes the queue back and removes the file: tests/test-audit-emitter-retry.py, U2.
        queue, spill, lock = (".conductor-audit-outbox." + end for end in ("json", "spill-made-up.json", "lock"))
        for label, names in (("the queue", [queue]), ("a spill file", [spill]), ("the lock alone", [lock]), ("all three beside an uncommitted file", [queue, spill, lock, "notes.txt"])):
            for f in p.glob(".conductor-audit-outbox.*"):
                f.unlink()
            for name in names:
                (p / name).write_text("{}\n")
            rc, res = gate(env, p)
            said = [m["detail"] for m in res.get("missing", [])]
            held, locks, other = ([s for s in said if words in s] for words in ("do not commit or delete", "holds no events", "commit them"))
            queues = [n for n in names if n in (queue, spill)]
            rec(f"audit emitter's files beside the state file, {label}: each gets its own next step, and none is to be committed",
                rc == 1 and len(said) == len(held) + len(locks) + len(other)
                and len(held) == bool(queues) and all(n in held[0] and "goes by itself on the next write of the state file" in held[0] and "tell the operator" in held[0] for n in queues)
                and len(locks) == (lock in names) and all(lock in s for s in locks)
                and len(other) == ("notes.txt" in names) and all("notes.txt" in s and "outbox" not in s for s in other), str(said))
        p = make_project(env, "cachelike", extra={".gitignore": ".conductor-cache/\n"})
        (p / ".conductor-cache").mkdir()
        (p / ".conductor-cache" / "round-findings.json.py").write_text("")
        expect_stray("a file there whose name only begins like one of them", p, ".conductor-cache/round-findings.json.py")
        for name in ("gdpr-2016-679.txt.py", "gdpr-2016-680.txt", "gdpr-2016-679xtxt"):
            p = make_project(env, "lawlist" + name)
            (p / ".conductor-cache").mkdir()
            (p / ".conductor-cache" / name).write_text("")
            expect_stray(f"a file there named nearly like the list of law entries, {name}", p, f".conductor-cache/{name}")
        for what, name in (("the gate's own evidence", ".conductor/rc/v1.2.3-rc.1/gate-result.json\n"), ("the conductor's cache", ".conductor-cache/gdpr-2016-679.txt\n"),
                           ("a recorded run", ".conductor/runs/design-red.json\n")):
            p = make_project(env, "newline" + name.split("/")[-1].split(".")[0])
            (p / name).parent.mkdir(parents=True)
            (p / name).write_text("import os\n")
            rc, res = gate(env, p)
            rec(f"a file whose name is one of {what} plus a line break is not exempt",
                rc == 1 and any(m.get("item") == "clean_tree" for m in res.get("missing", [])), f"rc={rc} missing={res.get('missing')}")
        p = make_project(env, "linebreak")
        (p / "x\n    echo made up").write_text("")
        rc, res = gate(env, p)
        said = "\n".join(m.get("detail", "") for m in res.get("missing", []))
        rec("a line break in a file's name starts no line of its own", rc == 1 and "x?    echo made up" in said and "\n    echo" not in said, said)

        # The command of agents/conductor.md that records a round, with a stand-in for the kernel's script that ends with `code`.
        text = (ROOT / "agents" / "conductor.md").read_text(encoding="utf-8")
        block = next(b for b in re.findall(r"```bash\n(.*?)```", text, re.S) if '"$RB" round' in b)
        kernel = env.home / "stand-in-kernel"
        rec("conductor.md: the round command takes the path that the first command printed", block.count('RB="<path>"') == 1, block)
        block = block.replace('RB="<path>"', f"RB={shlex.quote(str(kernel / 'scripts' / 'review-budget.py'))}")
        (kernel / "scripts").mkdir(parents=True)
        sentence = "a review round was not recorded, or the review ended with a stop (.conductor-cache/round-findings.json is there): record it, or delete the file if it was"
        p = make_project(env, "roundfile", extra={".gitignore": ".conductor-cache/\n"})
        (p / ".conductor-cache").mkdir()
        left = p / ".conductor-cache" / "round-findings.json"
        for code in (20, 2, 1, 11, 10, None, 0):
            left.write_text('[{"id": "CRITICAL-1", "severity": "CRITICAL"}]')
            script = kernel / "scripts" / "review-budget.py"
            script.unlink(missing_ok=True)
            if code is not None:
                script.write_text(f"print('REVIEW-BUDGET: made up'); raise SystemExit({code})\n")
            done = subprocess.run(["bash", "-c", block], cwd=p, env=os.environ | {"CONDUCTOR_KERNEL_ROOT": str(kernel), "CLAUDE_CONFIG_DIR": str(kernel)}, capture_output=True, text=True)
            rec(f"conductor.md: the round ends with {code}: the findings file {'goes' if code in (0, 10, 11) else 'stays'}, and the exit status is passed on",
                done.returncode == (2 if code is None else code) and left.exists() == (code not in (0, 10, 11))
                and ("run the first command again" in done.stderr if code is None else done.stdout.startswith("REVIEW-BUDGET")), f"{done} {left.exists()}")
            if code == 2:
                expect_stray("a round that was not recorded", p, sentence)
        rc, res = gate(env, p)
        rec("a round that was recorded with the command of conductor.md does not block the tag", rc == 0 and res.get("tag") == "v1.2.3-rc.1", f"rc={rc} missing={res.get('missing')}")
        # What the kernel's script writes for a stop at the cap: the operator has to see the finding, too.
        stop = {"stopped": {"phase": "2", "gate": "post_architect", "reason": "made up", "finding_ids": ["S-1"]},
                "open_items": [{"id": "S-1", "severity": "HIGH", "category": "security", "phase": "2", "gate": "post_architect", "round": 2, "status": "blocks_run"}]}
        p = make_project(env, "roundstop", state={"workflow_id": "made-up", "review_budget": stop}, extra={".gitignore": ".conductor-cache/\n"})
        (p / ".conductor-cache").mkdir()
        (p / ".conductor-cache" / "round-findings.json").write_text("[]")
        rc, res = gate(env, p)
        said = {m["item"]: m["detail"] for m in res.get("missing", [])}
        rec("a review that ended with a stop: refused with the finding and with the file", rc == 1 and said.get("clean_tree") == sentence and "S-1" in said.get("review_budget", ""), str(said))
        p = make_project(env, "roundfileopen", extra={".gitignore": "node_modules/\n"})
        (p / ".conductor-cache").mkdir()
        (p / ".conductor-cache" / "round-findings.json").write_text("[]")
        rc, res = gate(env, p)
        detail = " ".join(m.get("detail", "") for m in res.get("missing", []))
        rec("the same when git does not ignore it, and nothing says to commit it", rc == 1 and detail == sentence, f"rc={rc} missing={res.get('missing')}")

        # ---- a run that exits 0 counts as passed only when it shows a passing test ----
        for label, name, summary, needle in (
                ("npm test that exits 0 with no test summary", "nodenosummary", "done", "no test summary"),
                ("npm test that exits 0 having run no test", "nodezero", "  0 passing (1ms)", "no test passed")):
            n = make_project(env, name, api=False, api_doc=False, tests=False, extra={"package.json": pkg})
            (n / "pyproject.toml").unlink()
            git(env, n, "commit", "-qam", "node only")
            env.fakes(*ALL_FAKES, "npm")
            expect_refused(env, label, n, "tests", needle, {"FAKE_NPM_SUMMARY": summary})
        env.fakes(*ALL_FAKES)
        write_cov = ("import os; os.makedirs('cov', exist_ok=True); "
                     "open('cov/lcov.info', 'w').write('TN:\\nSF:app.py\\nLF:4\\nLH:4\\nend_of_record\\n'); ")
        for label, name, summary, needle in (
                ("a test_command that exits 0 with no test summary", "cfgnosummary", "ok", "no test summary"),
                ("a test_command that exits 0 having run no test", "cfgzero", "no tests ran in 0.01s",
                 "no test passed")):
            expect_refused(env, label, make_project(env, name, extra={".conductor/rc-gate.json": json.dumps({
                "test_command": ["python3", "-c", write_cov + f"print({summary!r})"],
                "coverage_report": "cov/lcov.info"})}), "tests", needle)
        rc, res = gate(env, make_project(env, "cfgcounted", extra={".conductor/rc-gate.json": json.dumps({
            "test_command": ["python3", "-c", write_cov + "print('3 passed in 0.10s')"],
            "coverage_report": "cov/lcov.info"})}))
        suites = res.get("checks", {}).get("tests", [])
        rec("a test_command whose output shows 3 passing tests is tagged, with the count recorded",
            rc == 0 and res.get("tag") == "v1.2.3-rc.1" and suites and suites[0].get("counts") == {"passed": 3},
            f"rc={rc} missing={res.get('missing')} suites={suites}")

        # ---- a time limit that is not a number is a refusal with a result file, not a traceback ----
        p = make_project(env, "badtimeout")
        proc = subprocess.run([sys.executable, str(GATE), "--project", str(p), "--format", "json"],
                              env=env.environ({"CONDUCTOR_RC_TEST_TIMEOUT": "30m", "CONDUCTOR_RC_BPC_TIMEOUT": "abc",
                                               "CONDUCTOR_RC_SEMGREP_RULE_TIMEOUT": "0"}),
                              capture_output=True, text=True, timeout=600)
        try:
            res = json.loads(proc.stdout)
        except ValueError:
            res = {}
        detail = json.dumps(res.get("missing"))
        rec("a non-numeric CONDUCTOR_RC_*_TIMEOUT, or 0 (no limit for semgrep): refused under 'config' naming each, no traceback, no tag",
            proc.returncode == 1 and [m.get("item") for m in res.get("missing", [])] == ["config"]
            and "CONDUCTOR_RC_TEST_TIMEOUT='30m'" in detail and "CONDUCTOR_RC_BPC_TIMEOUT='abc'" in detail
            and "CONDUCTOR_RC_SEMGREP_RULE_TIMEOUT='0'" in detail
            and "Traceback" not in proc.stderr and tags(env, p) == [],
            f"rc={proc.returncode} missing={res.get('missing')} stderr={proc.stderr[-300:]!r}")
        written = p / ".conductor" / "rc" / "v1.2.3-rc.1" / "gate-result.json"
        rec("a non-numeric CONDUCTOR_RC_*_TIMEOUT: gate-result.json is still written, status refused",
            written.is_file() and json.loads(written.read_text()).get("status") == "refused", f"{written}")

        # ---- review 3: the run uses a fresh checkout of the commit; index flags; HOME ----
        for flag in ("--skip-worktree", "--assume-unchanged"):
            p = make_project(env, "flag" + flag.strip("-").replace("-", ""), failing=True)
            (p / "tests" / "test_app.py").write_text(
                (p / "tests" / "test_app.py").read_text().replace("'nope'", "'https://'"))
            git(env, p, "update-index", flag, "tests/test_app.py")
            hidden = git(env, p, "status", "--porcelain")
            rec(f"{flag}: git status hides the local edit (the attack is real)", hidden == "", f"{hidden!r}")
            expect_refused(env, f"a passing local edit of a failing committed test hidden by {flag}", p, "clean_tree",
                           "tests/test_app.py", also=("tests",))
        leak1 = json.dumps([{"ruleId": "generic-api-key", "level": "error", "message": {"text": "secret"},
                             "locations": [{"physicalLocation": {"artifactLocation": {"uri": "app.py"},
                                                                 "region": {"startLine": 2}}}]}])
        p = make_project(env, "flagconfig", extra={".conductor/rc-gate.json": json.dumps({"min_coverage": 0})})
        (p / ".conductor" / "rc-gate.json").write_text(json.dumps({**NO_SCAN, "exceptions": [
            {"finding": ckey("sarif:gitleaks:generic-api-key@app.py:2", "return url[:8]"), "reason": "local only", "confirmed_by": "A. Person"}]}))
        git(env, p, "update-index", "--skip-worktree", ".conductor/rc-gate.json")
        expect_refused(env, "an exception added to the config only in a skip-worktree working copy", p, "clean_tree",
                       ".conductor/rc-gate.json", {"FAKE_GITLEAKS_RESULTS": leak1}, also=("secret_findings",))
        p = make_project(env, "cleanup")
        rc, res = gate(env, p)
        wts = git(env, p, "worktree", "list", "--porcelain").count("worktree ")
        rec("the fresh checkout is removed afterwards (one worktree left) and was byte-verified",
            rc == 0 and wts == 1 and res.get("checks", {}).get("checkout", {}).get("commit"), f"rc={rc} worktrees={wts}")
        # ~/.npmrc can carry node-options; the test run's HOME is empty, so it never applies.
        n = make_project(env, "npmrchome", api=False, api_doc=False, tests=False, extra={"package.json": pkg})
        (n / "pyproject.toml").unlink()
        git(env, n, "commit", "-qam", "node only")
        (env.home / ".npmrc").write_text("node-options=--require /nonexistent/hook.js\n")
        env.fakes(*ALL_FAKES, "npm")
        expect_refused(env, "npm test that passes only through ~/.npmrc", n, "tests", "npm test failed",
                       {"FAKE_NPM_EXIT": "1", "FAKE_NPM_PASS_IF_HOME_NPMRC": "1"})
        (env.home / ".npmrc").unlink()
        env.fakes(*ALL_FAKES)

        # ---- D2: secrets findings and open CRITICAL items refuse the tag unless excepted by the tracked config ----
        def loc(uri: str, line: int) -> list:
            return [{"physicalLocation": {"artifactLocation": {"uri": uri}, "region": {"startLine": line}}}]

        leak = json.dumps([{"ruleId": "generic-api-key", "level": "error", "message": {"text": "secret"},
                            "locations": loc("app.py", 2)}])
        leak_key = ckey("sarif:gitleaks:generic-api-key@app.py:2", "return url[:8]")
        expect_refused(env, "a gitleaks finding", make_project(env, "secretfound"), "secret_findings", leak_key,
                       {"FAKE_GITLEAKS_RESULTS": leak})
        p = make_project(env, "secretexcepted", extra={".conductor/rc-gate.json": json.dumps({"exceptions": [
            {"finding": leak_key, "reason": "fixture token in a test, not a credential", "confirmed_by": "A. Person"}]})})
        rc, res = gate(env, p, {"FAKE_GITLEAKS_RESULTS": leak})
        applied = res.get("checks", {}).get("exceptions", {}).get("applied", [])
        msg = git(env, p, "tag", "-l", "--format=%(contents)", "v1.2.3-rc.1") if rc == 0 else ""
        rec("a gitleaks finding with an exact exception is tagged, and the exception is recorded",
            rc == 0 and [a.get("finding") for a in applied] == [leak_key]
            and f"exception (secret): {leak_key}: fixture token" in msg, f"rc={rc} missing={res.get('missing')} "
            f"applied={applied} msg={msg!r}")
        # ---- what the proof dossier is bound to, and the design gate's summary ----
        # A stand-in for the installed kernel: the gate takes only `_excluded` from it, the paths that are not code.
        plugins = env.home / ".claude" / "plugins" / "cache" / "market" / "conductor-kernel"
        for ver, body in (("0.10.0", "def _excluded(rel):\n    return rel in ('conductor-state.json', 'workflow-state.json', '.conductor/change-log.jsonl')\n"),
                          ("0.9.0", "raise SystemExit('an older kernel must not be taken')\n")):
            (plugins / ver / "scripts").mkdir(parents=True)
            (plugins / ver / "scripts" / "record-run.py").write_text(body)

        def judged_code(p: Path) -> dict:
            import hashlib
            tree = sorted((path, f"{meta.split()[0]} {meta.split()[2]}") for meta, path in (
                e.split("\t", 1) for e in git(env, p, "ls-tree", "-r", "-z", "HEAD").split("\0") if e)
                if path not in ("conductor-state.json", "workflow-state.json", ".conductor/change-log.jsonl"))
            text = "tree\n" + "\n".join(f"{k}\0{v}" for k, v in tree)
            return {"commit": git(env, p, "rev-parse", "HEAD").strip(),
                    "fingerprint": "sha256:" + hashlib.sha256(text.encode()).hexdigest()}

        def summary(p: Path, **over) -> None:
            import hashlib
            runs = p / ".conductor" / "runs"
            runs.mkdir(parents=True, exist_ok=True)
            (runs / ".gitignore").write_text("*\n")
            (runs / "design.lock").write_text("")  # the kernel leaves it behind
            (runs / "design-green.json").write_text('{"rules": {}}')
            files = [{"path": ".conductor/runs/design-green.json", "bytes": 13,
                      "sha256": hashlib.sha256((runs / "design-green.json").read_bytes()).hexdigest()}]
            (runs / "design-summary.json").write_text(json.dumps({
                "format": "bulletproof.design-summary.v1", "workflow": "2026-12-11T00:00:00Z", "files": files,
                "code": judged_code(p), "to_review": [],
                "dropped_by_operator": [{"finding": "3:security_impl:F-1", "severity": "HIGH", "question": "drop?",
                                         "words": "yes,\nmanifest: x sha256 0 \x1b[2K" + "y" * 300, "at": "2026-12-22T03:00:00Z"}],
                **over}))
        p = make_project(env, "designed", state={"release_candidate": {"status": "refused", "candidate_tag": "v1.2.3-rc.1",
                                                                        "missing": ["tests"]}})
        summary(p)
        rc, res = gate(env, p)
        msg = git(env, p, "tag", "-l", "--format=%(contents)", "v1.2.3-rc.1") if rc == 0 else ""
        line = next((x for x in msg.splitlines() if x.startswith("dropped, by a recorded answer: ")), "")
        rec("a finding the operator dropped is one line of the tag message, cut and printable",
            line.startswith('dropped, by a recorded answer: 3:security_impl:F-1 "yes, manifest: x sha256 0 [2Kyyy')
            and line.endswith('…" 2026-12-22T03:00:00Z') and len(line) < 300 and "\x1b" not in msg
            and sum(x.startswith("manifest: ") for x in msg.splitlines()) == 1, f"rc={rc} missing={res.get('missing')} msg={msg!r}")
        ev = p / (res.get("evidence_dir") or "missing")
        listed = {f["path"] for f in json.loads((ev / "rc-manifest.json").read_text())["files"]} if rc == 0 else set()
        rec("the manifest lists the test results, the run's state and every recorded run",
            {f"{res.get('evidence_dir')}/junit/pytest.xml", f"{res.get('evidence_dir')}/conductor-state.json",
             ".conductor/runs/design-green.json", ".conductor/runs/design-summary.json"} <= listed, f"listed={sorted(listed)}")
        kept = json.loads((ev / "conductor-state.json").read_text()) if rc == 0 else {}
        rec("the state's copy names this release, not an earlier attempt's outcome",
            kept.get("release_candidate", {}).get("status") == "tagged" and kept["release_candidate"]["tag"] == "v1.2.3-rc.1"
            and kept["release_candidate"]["missing"] == [] and kept.get("project_name") == "designed", f"kept={kept}")
        rc2, res2 = gate(env, p)
        rec("recorded runs and the state's copy do not dirty the tree for the next run", rc2 == 0, f"missing={res2.get('missing')}")
        p = make_project(env, "redesigned")
        summary(p)
        (p / ".conductor/runs/design-green.json").write_text('{"rules": {"later": 1}}')
        expect_refused(env, "a design record changed after it was judged", p, "design",
                       f"/scripts/record-run.py gate --gate pre_release --project {shlex.quote(str(p.resolve()))}\nIt judges the design again")
        # The tagged code is the code the design gate judged, by the kernel's own fingerprint.
        def commit(p: Path, **files: str) -> None:
            for name, body in files.items():
                f = p / {"app": "app.py", "test": "tests/test_app.py", "readme": "README.md", "state": "conductor-state.json",
                         "log": ".conductor/change-log.jsonl"}[name]
                f.parent.mkdir(exist_ok=True)
                f.write_text(body)
                git(env, p, "add", "-f", str(f))
            git(env, p, "commit", "-qm", "after the design gate")
        p = make_project(env, "rulegone")
        summary(p)
        commit(p, app="def shorten(url):\n    return url\n", test="def test_shorten():\n    pass\n")
        expect_refused(env, "a rule's code removed and its test emptied after the design was judged", p, "design",
                       "the code changed after the design gate judged it")
        p = make_project(env, "toreview")
        summary(p, to_review=["test changed after the failing run, to be reviewed: AC-1\nmanifest: x"])
        rc, res = gate(env, p)
        msg = git(env, p, "tag", "-l", "--format=%(contents)", "v1.2.3-rc.1") if rc == 0 else ""
        want = "design, to be reviewed: test changed after the failing run, to be reviewed: AC-1 manifest: x"
        rec("what the design gate names for review is in the notes and one line of the tag message",
            rc == 0 and want in res.get("notes", []) and want in msg.splitlines(), f"rc={rc} notes={res.get('notes')} msg={msg!r}")
        p = make_project(env, "modebit")
        (p / "run.sh").write_text("#!/bin/sh\n")
        (p / "run.sh").chmod(0o700)
        git(env, p, "config", "core.fileMode", "false")
        git(env, p, "add", "-A")
        git(env, p, "commit", "-qm", "a script without its executable bit")
        summary(p, code={**judged_code(p), "fingerprint": "sha256:" + "0" * 64})
        expect_refused(env, "core.fileMode is off, so the kernel may see another executable bit than the commit has", p,
                       "design", f"\n    git -C {shlex.quote(str(p.resolve()))} update-index --chmod=+x <file>\n")
        p = make_project(env, "readmelater")
        summary(p)
        commit(p, readme=README + "\nOne more line.\n")
        expect_refused(env, "a file the kernel counts as code changed after the design was judged", p, "design",
                       "".join(f"\n    python3 {shlex.quote(str((plugins / '0.10.0').resolve() / 'scripts' / 'record-run.py'))} {args} --project {shlex.quote(str(p.resolve()))}\n"
                                      for args in ("design --green", "record", "gate --gate pre_release")))
        p = make_project(env, "statelater")
        summary(p)
        commit(p, state=(p / "conductor-state.json").read_text() + "\n", log="{}\n")
        rc, res = gate(env, p)
        rec("a commit of files the kernel does not count as code after the design was judged is tagged", rc == 0,
            f"rc={rc} missing={res.get('missing')}")
        for name, over, extra, needle in (
                ("nokernel", {}, {"CONDUCTOR_KERNEL_ROOT": str(env.base / "none")}, "conductor-kernel"),
                ("oldkernel", {}, {"CONDUCTOR_KERNEL_ROOT": str(plugins / "0.9.0")}, "cannot be used"),
                ("nowhere", {}, {"CLAUDE_CONFIG_DIR": str(env.base / "none")}, "CONDUCTOR_KERNEL_ROOT"),
                ("nocode", {"code": None}, {}, "does not name the code")):
            p = make_project(env, f"judged{name}")
            summary(p, **over)
            expect_refused(env, f"a judged design whose code cannot be compared ({name})", p, "design", needle, extra)
        real = os.environ.get("CONDUCTOR_KERNEL_ROOT", "")
        if real:
            p = make_project(env, "realkernel", extra={"docs/a b \u00e9.md": "x\n", "BRD-tracker.json": "{}\n"})
            (p / "run.sh").write_text("#!/bin/sh\n")
            (p / "run.sh").chmod(0o700)
            (p / "link").symlink_to("app.py")
            git(env, p, "add", "-A")
            git(env, p, "commit", "-qm", "modes")
            code = json.loads(subprocess.run(
                [sys.executable, "-B", "-c", "import importlib.util as u, json, pathlib, sys\n"
                 "s = u.spec_from_file_location('k', sys.argv[1]); m = u.module_from_spec(s); s.loader.exec_module(m)\n"
                 "print(json.dumps(m.code_fingerprint(pathlib.Path(sys.argv[2]))))",
                 str(Path(real) / "scripts" / "record-run.py"), str(p)], env=env.environ(), check=True,
                stdout=subprocess.PIPE, text=True).stdout)
            summary(p, code=code)
            rc, res = gate(env, p, {"CONDUCTOR_KERNEL_ROOT": real})
            rec("the gate's fingerprint of a commit is the one the real kernel records", rc == 0,
                f"rc={rc} missing={res.get('missing')}")
        else:
            print("NOT RUN  the real kernel's fingerprint (set CONDUCTOR_KERNEL_ROOT)")
        p = make_project(env, "handwritten")
        summary(p)
        (p / ".conductor/runs/design-red.json.tampered-1766390000").write_text("{}")
        expect_refused(env, "a record the kernel set aside as written by hand", p, "clean_tree", "design-red.json.tampered-1766390000")
        # No record of what the design gate judged: refused when the tagged commit has a design and the run is one the
        # design gate judges, else noted in the result and in the tag message.
        design = {".conductor/design.json": '{"rules": []}\n'}
        p = make_project(env, "designdeleted", extra=design)
        expect_refused(env, "a run with a design and no summary of it", p, "design", "in the folder of the run")
        p = make_project(env, "designstale", extra=design)
        summary(p, workflow="an-earlier-run")
        expect_refused(env, "a run with a design and only an earlier run's summary", p, "design", "gate --gate pre_release")
        p = make_project(env, "designhidden", extra=design)
        (p / ".conductor/design.json").unlink()
        rc, res = gate(env, p)
        rec("a design deleted from the working tree only does not switch the check off",
            rc == 1 and "design" in [m["item"] for m in res["missing"]], f"rc={rc} missing={res.get('missing')}")
        ours = {"workflow": "2026-12-11T00:00:00Z", "status": "older"}
        for name, more, state, status in (
                ("nodesign", {}, {}, None), ("designminor", design, {"tier": "MINOR"}, None),
                ("designgov", design, {"tier": None, "governance": {"conductor_tier": "TRIVIAL"}}, None),
                ("designsoc", design, {"domain": " SOC "}, None), ("designolder", design, {}, ours)):
            p = make_project(env, name, extra=more, state=state)
            if status:
                (p / ".conductor/runs").mkdir(parents=True)
                (p / ".conductor/runs/.gitignore").write_text("*\n")
                (p / ".conductor/runs/design-status.json").write_text(json.dumps({"workflows": {"x#1": status}}))
            rc, res = gate(env, p)
            msg = git(env, p, "tag", "-l", "--format=%(contents)", "v1.2.3-rc.1") if rc == 0 else ""
            rec(f"no design record where none is due is noted, not refused ({name})",
                rc == 0 and any(n.startswith("design: no record") for n in res["notes"]) and "\ndesign: no record\n" in msg,
                f"rc={rc} missing={res.get('missing')} notes={res.get('notes')} msg={msg!r}")
        applies = {**ours, "status": "applies"}
        for name, status, over in (("designother", {**ours, "workflow": "another"}, {}), ("designapplies", applies, {}),
                                   ("designtaken", applies, {}), ("designlowered", applies, {"tier": "MINOR"})):
            p = make_project(env, name, extra=design if name != "designtaken" else {}, state=over)
            (p / ".conductor/runs").mkdir(parents=True)
            (p / ".conductor/runs/.gitignore").write_text("*\n")
            (p / ".conductor/runs/design-status.json").write_text(json.dumps({"workflows": {"x#1": status}}))
            rc, res = gate(env, p)
            rec(f"a status that does not say 'older' for this run excuses nothing ({name})",
                rc == 1 and [m["item"] for m in res["missing"]] == ["design"], f"rc={rc} missing={res.get('missing')}")
        # The kernel goes on judging a run it once judged, whatever tier or domain the state names later.
        def status_of(p: Path, *entries: dict) -> None:
            (p / ".conductor/runs").mkdir(parents=True, exist_ok=True)
            (p / ".conductor/runs/.gitignore").write_text("*\n")
            (p / ".conductor/runs/design-status.json").write_text(json.dumps({"workflows": {f"x#{n}": e for n, e in enumerate(entries)}}))
        applies = {**ours, "status": "applies"}
        for name, more, state, entries in (
                ("lowtier", design, {"tier": "MINOR"}, [applies]), ("lowdomain", design, {"domain": "soc"}, [applies]),
                ("nofile", {}, {"tier": "MINOR"}, [applies]), ("bothsaid", design, {}, [ours, applies])):
            p = make_project(env, "designapplies" + name, extra=more, state=state)
            status_of(p, *entries)
            expect_refused(env, f"a run the design gate has judged, and no summary of it ({name})", p, "design", "gate --gate pre_release")
        for name, text in (("cut", '{"workflows": {"x": {"sta'), ("list", '{"workflows": []}')):
            p = make_project(env, "designstatus" + name, state={"tier": "MINOR"})
            status_of(p, applies)
            (p / ".conductor/runs/design-status.json").write_text(text)
            expect_refused(env, f"a damaged design-status.json does not lift the refusal ({name})", p, "design", "design-status.json cannot be read")
        # A record that is there but cannot be reached is no missing record, and a git that fails does not say what the commit holds.
        for name, what in (("folder", ".conductor/runs"), ("status", ".conductor/runs/design-status.json"), ("summary", ".conductor/runs/design-summary.json")) if os.geteuid() else ():
            p = make_project(env, "designclosed" + name, state={"tier": "MINOR"}, extra={".gitignore": ".conductor/\n"})
            status_of(p, {**ours, "status": "seen"})
            (p / ".conductor/runs/design-summary.json").write_text("{}")
            (p / what).chmod(0)
            if name == "folder":
                # design-red.json in it could show a review round that the state file lacks
                expect_refused(env, f"a closed {what}", p, "clean_tree", "could not open directory", also=("review_budget", "design"))
            else:
                expect_refused(env, f"a closed {what}", p, "design", "cannot be read")
            (p / what).chmod(0o700)
        # An entry that is damaged could be this run's own.
        for name, entry in (("text", "x"), ("null", {**applies, "status": None}), ("unknown", {**applies, "status": "applied"}), ("nostatus", {"workflow": applies["workflow"]}),
                            ("noworkflow", {"status": "applies"}), ("numberworkflow", {**applies, "workflow": 7}), ("emptyworkflow", {**applies, "workflow": ""})):
            p = make_project(env, "designentry" + name, state={"tier": "MINOR"})
            status_of(p, entry)
            expect_refused(env, f"a damaged entry in design-status.json ({name})", p, "design", "design-status.json cannot be read")
        for name, status in (("older", "older"), ("seen", "seen")):
            p = make_project(env, "designentryok" + name, state={"tier": "MINOR"})
            status_of(p, {**applies, "status": status})
            rc, res = gate(env, p)
            rec(f"a whole entry that is not judged refuses nothing ({name})", rc == 0, f"rc={rc} missing={res.get('missing')}")
        for name, review in (("text", "rules changed"), ("null", None), ("none", "-")):
            p = make_project(env, "designreview" + name)
            summary(p)
            f = p / ".conductor/runs/design-summary.json"
            data = json.loads(f.read_text())
            data.pop("to_review", None)
            if review != "-":
                data["to_review"] = review
            f.write_text(json.dumps(data))
            expect_refused(env, f"a design summary whose list to review is damaged ({name})", p, "design", "cannot be read")
        for name, link in (("nothing", "nowhere"), ("itself", "design-status.json")):
            p = make_project(env, "designlink" + name, state={"tier": "MINOR"}, extra={".gitignore": ".conductor/\n"})
            (p / ".conductor/runs").mkdir(parents=True)
            (p / ".conductor/runs/design-status.json").symlink_to(link)
            expect_refused(env, f"design-status.json is a link to {name}", p, "design", "design-status.json cannot be read")
        real, own = shutil.which("git", path=env.environ()["PATH"]), env.base / "designgit"
        own.mkdir()
        (own / "git").write_text(f'#!/bin/sh\ncase "$*" in *" cat-file "*design.json*|*" ls-tree "*design.json*) exit 128;; esac\nexec "{real}" "$@"\n')
        (own / "git").chmod(0o700)
        expect_refused(env, "git cannot say whether the commit has a design", make_project(env, "designgitfails", extra=design), "design", "no record",
                       {"PATH": f"{own}{os.pathsep}{env.environ()['PATH']}"})
        # Without a state file nothing says which run this is: refused for that alone, and released with a reason.
        for name, entries in (("plain", []), ("older", [ours]), ("applies", [applies])):
            p = make_project(env, "designnostate" + name, extra=design)
            git(env, p, "rm", "-q", "conductor-state.json")
            git(env, p, "commit", "-qm", "no state")
            status_of(p, *entries)
            expect_refused(env, f"no state file and no summary ({name})", p, "review_budget", "-- conductor-state.json")
            excepted(env, p)
            rc, res = gate(env, p)
            rec(f"a run dropped on purpose has no design record: noted ({name})",
                rc == 0 and any(n.startswith("design: no record") for n in res["notes"]), f"rc={rc} missing={res.get('missing')}")
        # The kernel also reads workflow-state.json: then that file says which run this is, and the same rules hold.
        def renamed(name: str, content: str | None = None, **state) -> Path:
            p = make_project(env, "designws" + name, extra=design, state=state)
            git(env, p, "mv", "conductor-state.json", "workflow-state.json")
            if content is not None:
                (p / "workflow-state.json").write_text(content)
                git(env, p, "add", "workflow-state.json")
            git(env, p, "commit", "-qm", "other state file")
            return p
        for name, content, state, entries in (("applies", None, {"tier": "MINOR"}, [applies]), ("due", None, {}, []),
                                              ("empty", "{}\n", {}, [applies]), ("nullid", '{"workflow_id": null, "tier": "MINOR"}\n', {}, [applies]), ("broken", "{\n", {}, [applies])):
            p = renamed(name, content, **state)
            status_of(p, *entries)
            item, why = {"empty": ("review_budget", "had a Conductor run"), "nullid": ("design", "workflow-state.json names no run"),
                         "broken": ("review_budget", "workflow-state.json is present but is not a readable")}.get(name, ("design", "gate --gate pre_release"))
            expect_refused(env, f"another state file does not lift the refusal ({name})", p, item, why)
        for name, state, entries in (("minor", {"tier": "MINOR"}, []), ("older", {}, [ours]), ("bom", {}, [ours])):
            p = renamed(name, **state)
            if name == "bom":  # the kernel reads past a byte order mark
                (p / "workflow-state.json").write_bytes(b"\xef\xbb\xbf" + (p / "workflow-state.json").read_bytes())
                git(env, p, "commit", "-qam", "bom")
            status_of(p, *entries)
            rc, res = gate(env, p)
            rec(f"no design record due by the other state file: noted ({name})",
                rc == 0 and any(n.startswith("design: no record") for n in res["notes"]), f"rc={rc} missing={res.get('missing')}")
        p = renamed("changed")
        summary(p)
        (p / "app.py").write_text((p / "app.py").read_text() + "\n# later\n")
        git(env, p, "commit", "-qam", "later")
        f = p / ".conductor/runs/design-summary.json"
        d = json.loads(f.read_text())
        f.write_text(json.dumps({**d, "files": [{"path": "app.py", "sha256": "0" * 64}]}))
        expect_refused(env, "a summary of the run the other state file names is used", p, "design", "not the files the design gate judged")
        p = renamed("same")
        summary(p)
        rc, res = gate(env, p)
        rec("a judged run that only the other state file names is tagged", rc == 0, f"rc={rc} missing={res.get('missing')}")
        kept = json.loads((p / res["evidence_dir"] / "conductor-state.json").read_text()) if rc == 0 else {}
        rec("and the release's copy of the state names that run", kept.get("initiated_at") == "2026-12-11T00:00:00Z", f"kept={kept}")
        p = renamed("code")
        summary(p)
        (p / "app.py").write_text((p / "app.py").read_text() + "\n# later\n")
        git(env, p, "commit", "-qam", "later")
        expect_refused(env, "code changed after the design was judged, the run named only by the other state file", p, "design",
                       "the code changed after the design gate judged it")
        p = make_project(env, "designnofiles")
        summary(p)
        f = p / ".conductor/runs/design-summary.json"
        f.write_text(json.dumps({**json.loads(f.read_text()), "files": []}))
        expect_refused(env, "a summary that names no file was no judgement", p, "design", "cannot be read")
        for name, value in (("missing", None), ("text", "none"), ("texts", ["F-1"]), ("noname", [{"severity": "HIGH"}]), ("blank", [{"finding": " "}])):
            p = make_project(env, "designdrops" + name)
            summary(p)
            f = p / ".conductor/runs/design-summary.json"
            d = json.loads(f.read_text())
            d.pop("dropped_by_operator", None)
            f.write_text(json.dumps({**d, **({"dropped_by_operator": value} if value else {})}))
            expect_refused(env, f"a summary whose dropped findings cannot be read ({name})", p, "design", "cannot be read")
        p = make_project(env, "dropsilent")
        summary(p)
        f = p / ".conductor/runs/design-summary.json"
        f.write_text(json.dumps({**json.loads(f.read_text()), "dropped_by_operator": [{"finding": "3:qa_tests:F-1"}]}))
        rc, res = gate(env, p)
        msg = git(env, p, "tag", "-l", "--format=%(contents)", "v1.2.3-rc.1") if rc == 0 else ""
        rec("what the record of a drop leaves out is not put in the operator's mouth",
            "\ndropped, by a recorded answer: 3:qa_tests:F-1 (words not recorded) (time not recorded)\n" in msg, f"rc={rc} missing={res.get('missing')} msg={msg!r}")
        p = make_project(env, "designgone")
        summary(p, files=[{"path": "../outside.json", "sha256": "0" * 64, "bytes": 1}])
        expect_refused(env, "a judged file that is not in the project", p, "design", "../outside.json")
        p = make_project(env, "designbroken")
        summary(p)
        (p / ".conductor/runs/design-summary.json").write_text("{")
        expect_refused(env, "a design summary that cannot be read", p, "design", "cannot be read")
        p = make_project(env, "designold")
        summary(p, workflow="2026-01-01T00:00:00Z", files=[{"path": "gone.json", "sha256": "0" * 64, "bytes": 1}])
        rc, res = gate(env, p)
        rec("a design summary an earlier workflow left behind refuses nothing and is noted",
            rc == 0 and any("of another workflow" in n for n in res.get("notes", [])), f"rc={rc} missing={res.get('missing')}")
        vuln = json.dumps([{"ruleId": "CVE-2026-0001", "level": "error", "message": {"text": "rce"},
                            "properties": {"security-severity": "9.8"}, "locations": loc("pyproject.toml", 1)}])
        expect_refused(env, "a CRITICAL trivy finding (security-severity 9.8)", make_project(env, "critsarif"),
                       "critical_findings", "sarif:trivy:CVE-2026-0001@pyproject.toml:1",
                       {"FAKE_TRIVY_RESULTS": vuln})
        for score, name in (("7.0", "highsarif"), ("8.9", "highsarif2")):
            expect_refused(env, f"a HIGH trivy finding (security-severity {score})", make_project(env, name),
                           "critical_findings", "(HIGH)", {"FAKE_TRIVY_RESULTS": vuln.replace("9.8", score)})
        for score, name in (("6.9", "mediumsarif"), ("4.0", "mediumsarif2")):
            expect_refused(env, f"a MEDIUM trivy finding (security-severity {score})", make_project(env, name),
                           "critical_findings", "(MEDIUM)", {"FAKE_TRIVY_RESULTS": vuln.replace("9.8", score)})
        p = make_project(env, "lowsarif")
        rc, res = gate(env, p, {"FAKE_TRIVY_RESULTS": vuln.replace("9.8", "3.9")})
        rec("a trivy finding below MEDIUM (security-severity 3.9) does not refuse", rc == 0, f"rc={rc} {res.get('missing')}")
        # The way out of a HIGH or MEDIUM finding: the entry as printed, with a reason, in the committed config.
        high = vuln.replace("9.8", "7.5")
        route = "app/[id]/page.tsx"
        paths = {route: "export default 1\n"}
        for name, results, count in (("mediumway", vuln.replace("9.8", "5.0").replace("pyproject.toml", route), 1), ("highway", high.replace("pyproject.toml", route), 1),
                                     ("hightwins", json.dumps([{**r, "message": {"text": f"Package: {x}"}} for r in json.loads(high) for x in "ab"]), 2)):
            p = make_project(env, name, extra=paths)
            rc, res = gate(env, p, {"FAKE_TRIVY_RESULTS": results})
            entries = res.get("checks", {}).get("exceptions", {}).get("to_copy", [])
            rec(f"{name}: the finding refuses, with an entry to copy for each finding",
                rc == 1 and [e.get("reason") for e in entries] == [""] * count and tags(env, p) == [], f"rc={rc} {entries}")
            for label, reason, want in (("as printed, without a reason", "", 1), ("with a reason", "no fixed version yet", 0)):
                (p / ".conductor").mkdir(exist_ok=True)
                (p / ".conductor" / "rc-gate.json").write_text(json.dumps({**NO_SCAN, "exceptions": [{**e, "reason": reason, "confirmed_by": "A. Person"} for e in entries]}))
                git(env, p, "add", ".conductor/rc-gate.json")
                git(env, p, "commit", "-qm", label, "--allow-empty")
                rc, res = gate(env, p, {"FAKE_TRIVY_RESULTS": results})
                rec(f"{name}: the entry {label}: {'refused' if want else 'tagged'}", rc == want, f"rc={rc} {res.get('missing')}")
            msg = git(env, p, "tag", "-l", "--format=%(contents)", "v1.2.3-rc.1")
            rec(f"{name}: the tag names each exception with its reason",
                msg.count(f"exception ({'medium' if name == 'mediumway' else 'high'}): {entries[0]['finding'] if entries else '?'}: no fixed version yet") == count, msg)
        p = make_project(env, "highonce", extra={".conductor/rc-gate.json": json.dumps({"exceptions": entries[:1] and [{**entries[0], "reason": "one of two", "confirmed_by": "A. Person"}]})})
        rc, res = gate(env, p, {"FAKE_TRIVY_RESULTS": results})
        rec("a key that two HIGH findings share, listed once, waives none", rc == 1 and "list it once for each" in str(res.get("missing"))
            and len(res["checks"]["exceptions"]["to_copy"]) == 1, f"rc={rc} {res.get('missing')}")
        rec("the refusal counts both findings of a shared key", "2 open CRITICAL, HIGH or MEDIUM" in str(res.get("missing")) and "(x2)" in str(res.get("missing")), str(res.get("missing")))
        # One is listed already: only the missing entry is printed, and with it the gate passes.
        p = make_project(env, "highmore", extra={".conductor/rc-gate.json": json.dumps({"exceptions": [{**entries[0], "reason": "one of two", "confirmed_by": "A. Person"}] if entries else []})})
        rc, res = gate(env, p, {"FAKE_TRIVY_RESULTS": results})
        more = res.get("checks", {}).get("exceptions", {}).get("to_copy", [])
        for extra_entries, want in ((more, 0), (more * 2, 1)):
            (p / ".conductor" / "rc-gate.json").write_text(json.dumps({**NO_SCAN, "exceptions": [{**e, "reason": "r", "confirmed_by": "A. Person"} for e in entries[:1] + extra_entries]}))
            git(env, p, "add", ".conductor/rc-gate.json")
            git(env, p, "commit", "-qm", "entries", "--allow-empty")
            rc, res = gate(env, p, {"FAKE_TRIVY_RESULTS": results})
            rec(f"a shared key listed {1 + len(extra_entries)} times for 2 findings: {'refused, with how many to remove, and no entry to copy' if want else 'tagged'}",
                len(more) == 1 and rc == want and (not want or ("remove 1" in str(res.get("missing")) and not res["checks"]["exceptions"].get("to_copy"))), f"rc={rc} {more} {res.get('missing')}")
        # A HIGH and a lower finding share a key: an exception has to be listed for each of them.
        pair = json.dumps([{**json.loads(high)[0], "properties": {"security-severity": x}} for x in ("7.5", "3.9")])
        p = make_project(env, "highlow")
        rc, res = gate(env, p, {"FAKE_TRIVY_RESULTS": pair})
        both = res.get("checks", {}).get("exceptions", {}).get("to_copy", [])
        put_conf = p / ".conductor" / "rc-gate.json"
        put_conf.parent.mkdir(exist_ok=True)
        put_conf.write_text(json.dumps({**NO_SCAN, "exceptions": [{**e, "reason": "r", "confirmed_by": "A. Person"} for e in both]}))
        git(env, p, "add", ".conductor/rc-gate.json")
        git(env, p, "commit", "-qm", "entries")
        rc2, res = gate(env, p, {"FAKE_TRIVY_RESULTS": pair})
        rec("a HIGH and a lower finding with one key: the printed entries are enough", rc == 1 and len(both) == 2 and rc2 == 0, f"rc={rc},{rc2} {both} {res.get('missing')}")
        p = make_project(env, "unread")
        rc, res = gate(env, p, {"FAKE_SEMGREP_UNREAD": "1"})
        msg = git(env, p, "tag", "-l", "--format=%(contents)", "v1.2.3-rc.1")
        rec("a file that semgrep cannot read, no CRITICAL rule: tagged, named in a note and in the tag message",
            rc == 0 and any("app.py (100% unread)" in n for n in res.get("notes") or []) and "partly read: app.py (100%" in msg, f"rc={rc} {res.get('notes')} {msg}")
        text = gate(env, make_project(env, "hightext"), {"FAKE_TRIVY_RESULTS": high}, "--format", "text")[1].get("_stdout", "")
        rec("the text output says that fixing comes first and prints the entry",
            "Fix each finding first." in text and '    {"finding": "sarif:trivy:CVE-2026-0001@pyproject.toml:1#' in text and '"reason": "", "confirmed_by": ""}' in text, text[-900:])
        expect_refused(env, "an open CRITICAL review-budget item in conductor-state.json", make_project(
            env, "critopen", state={"review_budget": {"open_items": [
                {"id": "post_architect-r3-0", "severity": "CRITICAL", "status": "open"},
                {"id": "post_architect-r3-1", "severity": "HIGH", "status": "open"},
                {"id": "post_qa-r1-0", "severity": "CRITICAL", "status": "open", "phase": "5", "gate": "post_qa"}],
                "gates": {"5:post_qa": {"findings": [{"id": "post_qa-r1-0", "severity": "CRITICAL",
                                                      "resolved": True, "resolved_round": 2}]}}}}),
            "critical_findings", "open_item:post_architect-r3-0")
        # Review 3: a corrupt or off-schema review budget, a stopped run, a blocking item, a sloppy severity.
        for label, name, state_text, item, needle in (
                ("a truncated conductor-state.json", "rbtrunc", "{", "review_budget", "not a readable JSON object"),
                ("review_budget.open_items as an object", "rbobj",
                 {"review_budget": {"open_items": {"a": {"id": "X", "severity": "CRITICAL"}}}}, "review_budget",
                 "open_items is not a list"),
                ("review_budget as a string", "rbstr", {"review_budget": "CRITICAL"}, "review_budget",
                 "is not an object"),
                ("an open item without a severity", "rbnosev", {"review_budget": {"open_items": [{"id": "X"}]}},
                 "review_budget", "no id or no severity"),
                ("a severity of 'CRITICAL\\n'", "rbnl",
                 {"review_budget": {"open_items": [{"id": "X", "severity": "CRITICAL\n"}]}}, "critical_findings",
                 "open_item:X"),
                ("an unrecognised severity", "rbodd",
                 {"review_budget": {"open_items": [{"id": "X", "severity": "urgent"}]}}, "critical_findings",
                 "open_item:X"),
                ("a stopped run with a HIGH item that blocks it", "rbstop",
                 {"review_budget": {"stopped": {"reason": "security-critical finding"}, "open_items": [
                     {"id": "Y", "severity": "HIGH", "status": "blocks_run"}]}}, "review_budget",
                 "stopped the run")):
            p = make_project(env, name)
            (p / "conductor-state.json").write_text(state_text if isinstance(state_text, str)
                                                    else json.dumps(state_text))
            git(env, p, "commit", "-qam", "state")
            expect_refused(env, label, p, item, needle)
        # Which run this is: conductor-state.json, else workflow-state.json, as the kernel reads it.
        # A run whose review rounds were taken out of the state file reads like one without findings.
        done = {"phase_history": [{"phase": 2, "completed_at": "2026-12-11T01:00:00Z"}]}
        for name, state in (("noblock", done), ("emptyblock", {**done, "review_budget": {}}), ("nogates", {**done, "review_budget": {"gates": {}}}),
                            ("devdomain", {**done, "domain": "dev", "tier": "MAJOR"}), ("halfphase", {"phase_history": [{"phase": "2.5", "completed_at": "x"}]})):
            expect_refused(env, f"Phase 2 is over and review_budget has no round ({name})", make_project(env, "lost" + name, state=state),
                           "review_budget", "put review_budget back")
        for name, state in (("minor", {**done, "tier": "MINOR"}), ("notyet", {"phase_history": [{"phase": 2}]}), ("skipped", {"phase_history": [{**done["phase_history"][0], "status": "skipped"}]}), ("otherdomain", {**done, "domain": "soc"}),
                            ("rounds", {**done, "review_budget": {"gates": {"2:post_architect": {"rounds": 1, "findings": []}}}})):
            rc, res = gate(env, make_project(env, "kept" + name, state=state))
            rec(f"no review round is missing here ({name})", rc == 0, f"rc={rc} {res.get('missing')}")
        for name, text, needle in (("named", json.dumps({"rules": {"R1": {"workflow": "2026-12-11T00:00:00Z", "findings": ["F-1"]}}}), "review finding F-1"),
                                   ("damaged", "{", "cannot be read")):
            p = make_project(env, "lostrecord" + name, extra={".conductor/runs/design-red.json": text})
            rc, res = gate(env, p)
            detail = {m["item"]: m["detail"] for m in res.get("missing") or []}
            rec(f"a recorded design test shows that a review took place ({name})", rc == 1 and needle in detail.get("review_budget", ""), f"rc={rc} {detail}")
        blocked = {"review_budget": {"open_items": [{"id": "Y", "severity": "HIGH", "status": "blocks_run"}]}}

        def stateless(name: str, **kw) -> Path:
            """A project that never had a state file."""
            p = make_project(env, name, **kw)
            git(env, p, "rm", "-q", "--cached", "conductor-state.json")
            (p / "conductor-state.json").unlink()
            git(env, p, "commit", "-q", "--amend", "-m", "no state")
            return p
        p = make_project(env, "wsblocks", state=blocked)
        git(env, p, "mv", "conductor-state.json", "workflow-state.json")
        git(env, p, "commit", "-qm", "other state file")
        expect_refused(env, "an open finding that only workflow-state.json holds", p, "review_budget", "open item Y (HIGH) blocks the run")
        p = stateless("wsbroken", extra={"workflow-state.json": "{"})
        expect_refused(env, "a truncated workflow-state.json", p, "review_budget", "workflow-state.json is present but is not a readable")
        p = make_project(env, "statebom", state=blocked)
        (p / "conductor-state.json").write_bytes(b"\xef\xbb\xbf" + (p / "conductor-state.json").read_bytes())
        expect_refused(env, "a state file with a byte order mark is read", p, "review_budget", "open item Y (HIGH) blocks the run")
        p = make_project(env, "statelink")
        (p / "conductor-state.json").unlink()
        (p / "conductor-state.json").symlink_to("nowhere.json")
        git(env, p, "commit", "-qam", "a link")
        expect_refused(env, "a state file that is a dead link", p, "review_budget", "conductor-state.json is present but is not a readable")
        # No state file: a problem where the repository shows a run, none where there was never one.
        p = make_project(env, "stategone")
        (p / "conductor-state.json").unlink()
        expect_refused(env, "a deleted state file", p, "clean_tree", "commit the removal of conductor-state.json, or bring it back", also=("review_budget",))
        git(env, p, "commit", "-qam", "reset")
        expect_refused(env, "a state file whose deletion was committed", p, "review_budget", " log --full-history -- conductor-state.json\n")
        (p / "conductor-state.json").write_text(scanned("scan-2"))
        judged(env, p)
        expect_refused(env, "a lost run beside a new scan's id", p, "review_budget", "keep the `hardening` part of the present one")
        (p / "conductor-state.json").write_text(git(env, p, "show", "HEAD~1:conductor-state.json"))
        rc, res = gate(env, p)
        rec("the state file of an earlier commit lifts it", rc == 0, f"rc={rc} missing={res.get('missing')}")
        # What the refusal's next step writes (conduct.md) names no run, so it lifts nothing.
        only = '{"release_candidate": {"status": "refused"}}\n'
        p = make_project(env, "patchonly")
        (p / "conductor-state.json").write_text(only)
        git(env, p, "commit", "-qam", "names no run")
        expect_refused(env, "a state file that names no run", p, "review_budget", "conductor-state.json names no run")
        p = make_project(env, "patchbeside", state=blocked)
        git(env, p, "mv", "conductor-state.json", "workflow-state.json")
        (p / "conductor-state.json").write_text(only)
        git(env, p, "add", "conductor-state.json")
        git(env, p, "commit", "-qm", "refused")
        expect_refused(env, "a file that names no run does not hide the run's own", p, "review_budget", "open item Y (HIGH) blocks the run")
        p = stateless("statemerged")
        git(env, p, "checkout", "-qb", "run")
        (p / "conductor-state.json").write_text('{"tier": "MINOR"}')
        git(env, p, "add", "conductor-state.json")
        git(env, p, "commit", "-qm", "run")
        git(env, p, "rm", "-q", "conductor-state.json")
        git(env, p, "commit", "-qm", "gone")
        git(env, p, "checkout", "-q", "main")
        git(env, p, "merge", "-q", "--no-ff", "-m", "merge", "run")
        expect_refused(env, "a run on a merged branch, its state removed there", p, "review_budget", "had a Conductor run")
        # Another tool's workflow-state.json is no Conductor state, now or in an earlier commit.
        for name, text in (("list", "[]\n"), ("other", '{"steps": 3, "created_at": "2026-01-01"}\n')):
            p = stateless("foreign" + name, extra={"workflow-state.json": text})
            rc, res = gate(env, p)
            rec(f"another tool's workflow-state.json is not judged ({name})", rc == 0, f"rc={rc} missing={res.get('missing')}")
            git(env, p, "rm", "-q", "workflow-state.json")
            git(env, p, "commit", "-qm", "gone")
            rc, res = gate(env, p)
            rec(f"nor when it is gone ({name})", rc == 0, f"rc={rc} missing={res.get('missing')}")
        p = make_project(env, "lostbeside")
        git(env, p, "rm", "-q", "conductor-state.json")
        (p / "workflow-state.json").write_text('{"created_at": "2026-01-01"}\n')
        git(env, p, "add", "workflow-state.json")
        git(env, p, "commit", "-qm", "another tool")
        expect_refused(env, "another tool's file does not stand in for a lost state", p, "review_budget", "had a Conductor run")
        p = stateless("patchcommitted")
        (p / "conductor-state.json").write_text(only)
        git(env, p, "add", "conductor-state.json")
        git(env, p, "commit", "-qm", "outcome of a release")
        expect_refused(env, "any committed conductor-state.json counts as a run", p, "review_budget", "had a Conductor run")
        expect_refused(env, "and the refusal says what to do when there was no run", p, "review_budget", "or this project never had one")
        excepted(env, p)
        rc, res = gate(env, p)
        rec("and the exception releases it, with a note that no budget was checked", rc == 0, f"rc={rc} missing={res.get('missing')}")
        for n, loose in enumerate((only, scanned("scan-1") + "\n")):
            p = stateless(f"patchloose{n}")
            (p / "conductor-state.json").write_text(loose)
            if n:
                judged(env, p)
            rc, res = gate(env, p)
            rec(f"a release's outcome or a scan's id that is not committed is no run, and the note says so ({n})", rc == 0
                and any(n.startswith("no state file of a Conductor run") for n in res["notes"]), f"rc={rc} missing={res.get('missing')} {res.get('notes')}")
        # Two state files that name a run: nobody knows whose findings count, so one has to go. Moving it away leads to a tag.
        going = {"workflow_id": "run-b", "tier": "MAJOR"}
        for name, second, words in (("clean", going, "the run \"run-b\""), ("blocked", {**going, **blocked}, "the run \"2026-12-11T00:00:00Z\""),
                                    ("noid", {"tier": "MAJOR"}, "a run without an id")):
            p = make_project(env, "two" + name, state={"workflow_complete": True}, extra={"workflow-state.json": json.dumps(second)})
            expect_refused(env, f"two state files that name a run ({name})", p, "review_budget", words)
            detail = " ".join(m["detail"] for m in gate(env, p)[1].get("missing", []))
            rec(f"and the refusal names both files, the way out and no exception ({name})", "conductor-state.json" in detail and "workflow-state.json" in detail
                and "Move the state file of the finished run out of the project and commit that" in detail and "run_state:missing" not in detail, detail)
        for name, old, state in (("first", "conductor-state.json", going), ("second", "workflow-state.json", {**going, "workflow_complete": True})):
            p = make_project(env, "twomoved" + name, extra={"workflow-state.json": json.dumps(state)})
            (p / old).rename(p.parent / f"kept-{name}.json")
            git(env, p, "commit", "-qam", "the finished run's state is kept elsewhere")
            rc, res = gate(env, p)
            rec(f"moving the finished run's file away leads to a tag ({old})", rc == 0, f"rc={rc} missing={res.get('missing')}")
        p = make_project(env, "twothenblocked", state={"workflow_complete": True}, extra={"workflow-state.json": json.dumps({**going, **blocked})})
        git(env, p, "rm", "-q", "conductor-state.json")
        git(env, p, "commit", "-qm", "moved")
        expect_refused(env, "and then the other run's open finding counts", p, "review_budget", "open item Y (HIGH) blocks the run")
        for name, text in (("list", "[]\n"), ("other", '{"steps": 3}\n')):
            p = make_project(env, "twoforeign" + name, extra={"workflow-state.json": text})
            rc, res = gate(env, p)
            rec(f"another tool's file beside the run's own refuses nothing and is noted ({name})", rc == 0
                and any(n.startswith("workflow-state.json names no run") for n in res["notes"]), f"rc={rc} missing={res.get('missing')} {res.get('notes')}")
        p = make_project(env, "twostarted", state={"note": 1})
        git(env, p, "mv", "conductor-state.json", "workflow-state.json")
        (p / "conductor-state.json").write_text('{"started_at": "2026-12-01T00:00:00Z"}')
        git(env, p, "add", "conductor-state.json")
        git(env, p, "commit", "-qm", "states")
        rc, res = gate(env, p)
        rec("a conductor-state.json that names no run beside the run's own file is noted", rc == 0
            and any(n.startswith("conductor-state.json names no run") for n in res["notes"]), f"rc={rc} missing={res.get('missing')} {res.get('notes')}")
        # An uncommitted change to a state file passes only as progress of the run that the commit names: the tag is on the commit.
        A, B, old = "conductor-state.json", "workflow-state.json", {"workflow_id": "run-a", "tier": "MINOR"}

        def loose(label: str, held: dict[str, dict], act, passes: bool = False, named: str = A, extra: dict[str, str] | None = None, way: str = "") -> None:
            """The gate on a commit that holds `held`, after the uncommitted `act`."""
            p = stateless("loose" + re.sub(r"\W", "", label), extra={"other.txt": "1\n"})
            for name, state in held.items():
                (p / name).write_text(json.dumps(state))
                git(env, p, "add", name)
            git(env, p, "commit", "-q", "--allow-empty", "-m", "states")
            act(p)
            rc, res = gate(env, p, extra)
            detail = " ".join(m["detail"] for m in res.get("missing", []) if m["item"] == "clean_tree")
            rec(f"uncommitted, {label}: {'passes' if passes else 'refused'}", rc == 0 if passes else rc == 1 and tags(env, p) == []
                and (f"commit the removal of {named}, or bring it back" in detail if named else detail.endswith("; commit them") if not way else True)
                and (way in detail if way else "restore --staged" not in detail and "initiated_at" not in detail), f"rc={rc} missing={res.get('missing')}")

        def text(name: str, what: str):
            return lambda p: (p / name).write_text(what)

        def folder(p: Path) -> None:
            (p / A).unlink()
            (p / A).mkdir()
            (p / A / "x").write_text("1")

        def link(p: Path) -> None:
            (p / A).rename(p.parent / f"linked-{p.name}.json")
            (p / A).symlink_to(p.parent / f"linked-{p.name}.json")

        def staged(p: Path) -> None:
            text(A, json.dumps({**old, "note": 1}))(p)
            git(env, p, "add", A)
        fine, open_ = {"workflow_id": "run-b", "tier": "MINOR"}, {"workflow_id": "run-b", "tier": "MAJOR", **blocked}
        loose("the same run goes on", {A: old}, text(A, json.dumps({**old, "note": "a\u2028b"}, ensure_ascii=False)), passes=True)
        loose("the same run goes on in the other file", {B: old}, text(B, json.dumps({**old, "note": 1})), passes=True)
        loose("a line separator in the commit's file", {A: {**old, "note": "x"}}, lambda p: (text(A, json.dumps({**old, "note": "a\u2028b"}, ensure_ascii=False))(p),
              git(env, p, "commit", "-qam", "s"), text(A, json.dumps(old))(p)), passes=True)
        loose("a new file", {}, text(A, json.dumps(old)), passes=True)
        loose("a new file that is staged", {}, lambda p: (text(A, json.dumps(old))(p), git(env, p, "add", A)), passes=True)
        for label, act in (("deleted", lambda p: (p / A).unlink()), ("cut to nothing", text(A, "")), ("emptied", text(A, "{}")), ("broken", text(A, "{")),
                           ("another run", text(A, json.dumps({**old, "workflow_id": "run-c"}))), ("no id any more", text(A, '{"tier": "MINOR"}')),
                           ("a folder instead", folder), ("renamed", lambda p: (p / A).rename(p / "kept.json")),
                           ("renamed and staged", lambda p: git(env, p, "mv", A, "kept.json")), ("moved to the other name", lambda p: git(env, p, "mv", A, B)),
                           ("another run and staged", lambda p: (text(A, json.dumps(fine))(p), git(env, p, "add", A)))):
            loose(label, {A: old}, act)
        unstage = " restore --staged conductor-state.json\n"
        loose("staged only", {A: old}, staged, named="", way=unstage)
        loose("staged and changed again", {A: old}, lambda p: (staged(p), text(A, json.dumps({**old, "note": 2}))(p)), named="", way=unstage)
        loose("staged, then unstaged as the refusal says", {A: old}, lambda p: (staged(p), git(env, p, "restore", "--staged", A)), passes=True)
        loose("a link to the same run instead", {A: old}, link, named="")
        loose("its removal staged only", {A: old}, lambda p: git(env, p, "rm", "-q", "--cached", A), named="", way=unstage)
        # The same run by its ids, as the kernel compares: each one that both files have is equal, and there is one.
        w, t, u = {"workflow_id": "run-a"}, {"initiated_at": "2026-12-01T00:00:00Z"}, {"session_started_at": "2026-12-02T00:00:00Z"}
        for label, held, here, passes in (
                ("an id that came later", t, {**w, **t}, True), ("an id that went away", {**w, **t}, t, True), ("three equal ids", {**w, **t, **u}, {**w, **t, **u}, True),
                ("the same id and another start", {**w, **t}, {**w, "initiated_at": "2026-12-09T00:00:00Z"}, False),
                ("the same id and another session start", {**w, **u}, {**w, "session_started_at": "2026-12-09T00:00:00Z"}, False),
                ("another id and the same start", {**w, **t}, {"workflow_id": "run-c", **t}, False), ("no id in common", w, t, False)):
            loose(label, {A: {**held, "tier": "MINOR"}}, text(A, json.dumps({**here, "tier": "MINOR", "note": 1})), passes=passes)
        # A file monitor of the repository's own settings that says that nothing changed.
        def monitored(p: Path) -> None:
            (p.parent / f"monitor-{p.name}").write_text("#!/bin/sh\nprintf 'token\\0'\n")
            (p.parent / f"monitor-{p.name}").chmod(0o755)
            git(env, p, "config", "core.fsmonitor", str(p.parent / f"monitor-{p.name}"))
            git(env, p, "status")
            git(env, p, "status")
            (p / B).unlink()
            rec("the fixture: git status with that monitor sees no change", git(env, p, "status", "--porcelain") == "", git(env, p, "status", "--porcelain"))
        loose("a second file deleted behind a file monitor", {A: old, B: open_}, monitored, named=B)
        loose("the commit's file has no id", {A: {"tier": "MINOR"}}, text(A, '{"tier": "MINOR", "note": 1}'), way="commit an `initiated_at` in conductor-state.json once")
        loose("the commit's file has no id, and an id was committed once", {A: {"tier": "MINOR"}}, lambda p: (text(A, json.dumps({"tier": "MINOR", **t}))(p),
              git(env, p, "commit", "-qam", "id"), text(A, json.dumps({"tier": "MINOR", **t, "note": 1}))(p)), passes=True)
        loose("a second file deleted", {A: old, B: open_}, lambda p: (p / B).unlink(), named=B)
        loose("a second file emptied", {A: old, B: open_}, text(B, "{}"), named=B)
        loose("the first of two deleted", {A: {**old, **blocked}, B: fine}, lambda p: (p / A).unlink())
        loose("the only file, the other name, deleted", {B: open_}, lambda p: (p / B).unlink(), named=B)
        real, own = shutil.which("git", path=env.environ()["PATH"]), env.base / "loosegit"
        own.mkdir()
        (own / "git").write_text(f'#!/bin/sh\ncase "$*" in *" cat-file blob "*state.json) exit 128;; esac\nexec "{real}" "$@"\n')
        (own / "git").chmod(0o755)
        loose("git cannot show the commit's file", {A: old}, text(A, json.dumps({**old, "note": 1})), extra={"PATH": f"{own}{os.pathsep}{env.environ()['PATH']}"})
        p = stateless("onto", extra={"other.txt": "1\n"})
        git(env, p, "mv", "other.txt", B)
        expect_refused(env, "a file renamed to a state file's name is still a removed file", p, "clean_tree", "other.txt")
        # A new run in a project whose last run is committed: refused until it is committed, as the candidate scan's step 1 does.
        p = make_project(env, "newrun", state={"workflow_complete": True})
        (p / A).write_text(json.dumps({"workflow_id": "run-new", "tier": "MINOR"}))
        expect_refused(env, "a new run that is not committed", p, "clean_tree", "commit the removal of")
        git(env, p, "commit", "-qam", "the new run")
        (p / A).write_text(json.dumps({"workflow_id": "run-new", "tier": "MINOR", **json.loads(scanned("scan-9"))}))
        judged(env, p)
        rc, res = gate(env, p)
        rec("and once it is committed, its uncommitted scan id passes", rc == 0, f"rc={rc} missing={res.get('missing')}")
        p = make_project(env, "twobroken", extra={"workflow-state.json": "{"})
        expect_refused(env, "a second state file that is broken", p, "review_budget", "workflow-state.json is present but is not a readable")
        p = make_project(env, "twolink")
        (p / "workflow-state.json").symlink_to("nowhere.json")
        expect_refused(env, "a second state file that is a dead link", p, "review_budget", "workflow-state.json is present but is not a readable")
        # The question for ignored folders: any failure refuses, wherever git says it.
        for n, (body, needle) in enumerate((("exit 128", "exit 128"), ("i=0; while [ $i -lt 60 ]; do echo 'warning: something else' >&2; i=$((i+1)); done; "
                                                                      "echo \"warning: could not open directory 'x/'\" >&2; exit 0", "could not open directory"))):
            own = env.base / f"closedgit{n}"
            own.mkdir()
            (own / "git").write_text(f'#!/bin/sh\ncase "$*" in *"--no-replace-objects"*" ls-files "*) {body};; esac\nexec "{real}" "$@"\n')
            (own / "git").chmod(0o755)
            expect_refused(env, f"git cannot list the ignored files ({n})", make_project(env, f"closedgit-p{n}"), "clean_tree", needle, {"PATH": f"{own}{os.pathsep}{env.environ()['PATH']}"})
        p = stateless("traceclosed", extra={".conductor/design.json": "{}\n"})
        (p / ".conductor/runs").mkdir()
        (p / ".conductor/runs/gate-status.json").write_text("{}")
        (p / ".conductor/runs/gate-status.json").chmod(0)
        rc, res = gate(env, p)
        rec("a trace that cannot be read refuses, without a crash", rc == 1 and any(
            m["item"] == "review_budget" and "could not find out" in m["detail"] for m in res.get("missing", [])), f"rc={rc} {res}")
        (p / ".conductor/runs/gate-status.json").chmod(0o644)
        report = "## Open items carried forward by the review budget\n\nNone: no review gate or external validation reached its cap.\n\n"  # as the kernel prints it
        for name, text, lost in (("report", report, True), ("bom", "\ufeff" + report, True), ("title", "# Open items\n\n" + report, True),
                                 ("space", report.replace("budget\n", "budget  \n"), True), ("own", "# Open items\n", False)):
            p = stateless("items" + name, extra={"docs/OPEN-ITEMS.md": text})
            if lost:
                expect_refused(env, f"the review budget's report is a trace of a run ({name})", p, "review_budget", "docs/OPEN-ITEMS.md")
            else:
                rc, res = gate(env, p)
                rec("a list of open items of one's own is none", rc == 0, f"rc={rc} missing={res.get('missing')}")
        # The reader asks git only after the gate has chosen one outside the project.
        p = make_project(env, "owngit", extra={".gitignore": "node_modules/\n"})
        (p / "node_modules/.bin").mkdir(parents=True)
        own, mark = p / "node_modules/.bin/git", p.parent / "owngit-ran"
        own.write_text(f"#!/bin/sh\n: > '{mark}'\nexit 1\n")
        own.chmod(0o755)
        (p / "conductor-state.json").unlink()
        rc, res = gate(env, p, {"PATH": f"{own.parent}{os.pathsep}{env.environ()['PATH']}"})
        rec("a git inside the project does not decide whether a run is lost", not mark.exists() and any(
            m["item"] == "review_budget" and "had a Conductor run" in m["detail"] for m in res.get("missing", [])), f"rc={rc} ran={mark.exists()} {res.get('missing')}")
        for n, trace in enumerate((".conductor/runs/gate-status.json", ".conductor/runs/design-green.json", ".conductor/runs/must-fix.json", ROUNDS,
                                   ".conductor/design.json", ".conductor-cache/conductor_run_phase", ".conductor-cache/conductor_last_phase", ".conductor-cache/two_runs",
                                   ".conductor-cache/review-budget.lock", ".conductor-phase-not-saved", ".conductor-cache/phase_entered_6",
                                   ".conductor-cache/prior_state.json", ".conductor-cache/audit-outbox.json", ".conductor-audit-outbox.json")):
            expect_refused(env, f"no state file, but a trace of a run ({trace})", stateless(f"trace{n}", extra={trace: "{}\n"}),
                           "review_budget", "from the folder of that run")
        p = stateless("neverrun", extra={".conductor/rc-gate.json": "{}\n", ".conductor/checks.json": "{}\n", "BRD-tracker.json": "{}\n",
                                         ".conductor/change-log.jsonl": "{}\n", ".conductor/runs/lint.json": "{}\n"})
        rc, res = gate(env, p)
        rec("a project that uses only the gate needs no state file", rc == 0, f"rc={rc} missing={res.get('missing')}")
        rec("and the result says that none was found, and what was not looked for", any(n.startswith("no state file of a Conductor run")
            and "workflow-state.json that an earlier commit had is not looked for" in n
            and "In a clone, this gate only sees what git holds. Commit the state file, or run the gate where the run took place." in n for n in res["notes"]), f"{res['notes']}")
        # What git says about a lost run: "had a run", or "could not find out", which refuses too. Never "never had one".
        def lostrun(name: str) -> Path:
            """A small repository whose first commit holds a state file and whose second removes it."""
            p = env.base / ("h-" + name)
            p.mkdir()
            git(env, p, "init", "-q", "-b", "main")
            (p / "a").write_text("1\n")
            (p / "conductor-state.json").write_text('{"tier": "MAJOR"}\n')
            git(env, p, "add", "-A")
            git(env, p, "commit", "-qm", "one")
            git(env, p, "rm", "-q", "conductor-state.json")
            git(env, p, "commit", "-qm", "gone")
            return p

        def plain(name: str) -> Path:
            """One without any."""
            p = lostrun(name)
            git(env, p, "checkout", "-q", "--orphan", "clean")
            git(env, p, "commit", "-qm", "clean")
            return p

        def had(label: str, p: Path, extra: dict[str, str] | None = None) -> None:
            got = history(env, p, extra)
            rec(f"history, a run is found: {label}", got[0] == "had a run" and "had a Conductor run" in got[1] and bool(got[2]) and not got[3], str(got))

        def unknown(label: str, needle: str, p: Path, extra: dict[str, str] | None = None, **kw) -> None:
            got = history(env, p, extra, **kw)
            rec(f"history, no answer refuses and nothing excepts it: {label}", got[0] == "could not find out" and "could not find out" in got[1]
                and needle in got[1] and got[2:] == ["", False], str(got))
        got = history(env, plain("none"))
        rec("history: never a run", got == ["never had one", "", "", False], str(got))
        had("removed", lostrun("plain"))
        settings = (("log.showRoot", "false"), ("log.date", "bogus"), ("log.diffMerges", "bogus"), ("diff.orderFile", "/nonexistent"),
                    ("log.showSignature", "true"), ("diff.algorithm", "bogus"), ("diff.renameLimit", "bogus"), ("log.follow", "true"),
                    ("diff.external", "false"), ("format.pretty", "%s"))
        for n, (key, value) in enumerate(settings):
            p = lostrun(f"set{n}")
            git(env, p, "config", key, value)
            had(f"{key}={value}", p)
        p = plain("mergeadds")
        git(env, p, "checkout", "-qb", "side")
        git(env, p, "commit", "-q", "--allow-empty", "-m", "side")
        git(env, p, "checkout", "-q", "clean")
        git(env, p, "merge", "-q", "--no-ff", "--no-commit", "side")
        (p / "conductor-state.json").write_text("{}\n")
        git(env, p, "add", "conductor-state.json")
        git(env, p, "commit", "-qm", "merge")
        git(env, p, "rm", "-q", "conductor-state.json")
        git(env, p, "commit", "-qm", "gone")
        had("added only by a merge", p)
        p = plain("mergedrops")
        git(env, p, "checkout", "-qb", "side")
        (p / "conductor-state.json").write_text("{}\n")
        git(env, p, "add", "conductor-state.json")
        git(env, p, "commit", "-qm", "run")
        git(env, p, "checkout", "-q", "clean")
        git(env, p, "merge", "-q", "--no-ff", "--no-commit", "side")
        git(env, p, "rm", "-qf", "conductor-state.json")
        git(env, p, "commit", "-qm", "merge")
        had("dropped by the merge", p)
        p = plain("renamed")
        (p / "conductor-state.json").write_text('{"tier": "MAJOR", "project_name": "renamed"}\n')
        git(env, p, "add", "conductor-state.json")
        git(env, p, "commit", "-qm", "run")
        git(env, p, "mv", "conductor-state.json", "old-state.json")
        git(env, p, "commit", "-qm", "renamed")
        had("renamed", p)
        src = lostrun("source")
        git(env, src, "worktree", "add", "-q", "--detach", str(env.base / "h-worktree"))
        had("a worktree", env.base / "h-worktree")
        p = plain("super")
        subprocess.run(["git", "-c", "protocol.file.allow=always", "submodule", "--quiet", "add", src.as_uri(), "sub"], cwd=p,
                       env=env.environ({"PATH": os.environ["PATH"]}), check=True, capture_output=True)  # it is a shell script
        had("a submodule", p / "sub")
        git(env, src, "config", "uploadpack.allowFilter", "true")
        for how, name in (("blob:none", "noblobs"), ("tree:0", "notrees")):
            git(env, src, "clone", "-q", "--no-checkout", f"--filter={how}", src.as_uri(), str(env.base / f"h-{name}"))
            git(env, env.base / f"h-{name}", "remote", "set-url", "origin", "file:///nonexistent")
        had("a clone without blobs, its remote gone", env.base / "h-noblobs")
        unknown("a clone without trees, its remote gone", " fetch --refetch --no-filter", env.base / "h-notrees")
        p = lostrun("damaged")
        first = git(env, p, "rev-parse", "HEAD~1").strip()
        (p / ".git/objects" / first[:2] / first[2:]).rename(p / "away")
        unknown("an older commit is missing", "git rev-list", p)
        p = env.base / "h-empty"
        p.mkdir()
        git(env, p, "init", "-q", "-b", "main")
        unknown("a repository without a commit", "no commit", p)
        rc, res = gate(env, p)
        rec("the gate refuses a repository without a commit", rc == 1 and [m["item"] for m in res.get("missing", [])] == ["git"], f"rc={rc} {res}")
        # The environment: a graft, another repository or settings from it do not change the answer.
        p = lostrun("env")
        (env.base / "h-graft").write_text(git(env, p, "rev-parse", "HEAD"))
        had("GIT_GRAFT_FILE hides the parent", p, {"GIT_GRAFT_FILE": str(env.base / "h-graft")})
        had("GIT_GRAFT_FILE=/dev/null", p, {"GIT_GRAFT_FILE": os.devnull})
        had("GIT_SHALLOW_FILE hides the parent", p, {"GIT_SHALLOW_FILE": str(env.base / "h-graft")})
        had("GIT_DIR names another repository", p, {"GIT_DIR": str(env.base / "h-none/.git")})
        had("GIT_OBJECT_DIRECTORY", p, {"GIT_OBJECT_DIRECTORY": str(env.base / "h-none/.git/objects")})
        had("GIT_LITERAL_PATHSPECS and a prefix", p, {"GIT_LITERAL_PATHSPECS": "1", "GIT_NAMESPACE": "x"})
        had("settings from the environment", p, {"GIT_CONFIG_COUNT": "1", "GIT_CONFIG_KEY_0": "core.worktree", "GIT_CONFIG_VALUE_0": "/nonexistent"})
        tree = git(env, p, "rev-parse", "HEAD^{tree}").strip()
        git(env, p, "replace", git(env, p, "rev-parse", "HEAD").strip(), git(env, p, "commit-tree", tree, "-m", "no parent").strip())
        had("a replaced commit", p)
        # A commit graph that says no commit has a parent.
        p = lostrun("graph")
        git(env, p, "commit-graph", "write", "--reachable")
        graph = p / ".git/objects/info/commit-graph"
        data = bytearray(graph.read_bytes())
        chunk = {bytes(data[8 + 12 * i:12 + 12 * i]): int.from_bytes(data[12 + 12 * i:20 + 12 * i], "big") for i in range(data[6])}
        for i in range(2):
            data[chunk[b"CDAT"] + 36 * i + 20:chunk[b"CDAT"] + 36 * i + 24] = (0x70000000).to_bytes(4, "big")
        data[-20:] = hashlib.sha1(data[:-20]).digest()
        graph.chmod(0o644)
        graph.write_bytes(data)
        had("a commit graph without parents", p)
        # An older run that a merge brings in later ends the exception too.
        p = lostrun("oldermerged")
        before = history(env, p)[2]
        git(env, p, "checkout", "-qb", "old")
        old = env.environ({"GIT_COMMITTER_DATE": "2001-01-01T00:00:00Z"})
        (p / "conductor-state.json").write_text('{"tier": "CRITICAL"}\n')
        git(env, p, "add", "conductor-state.json")
        subprocess.run(["git", "commit", "-qm", "older run"], cwd=p, env=old, check=True)
        git(env, p, "rm", "-q", "conductor-state.json")
        subprocess.run(["git", "commit", "-qm", "older run gone"], cwd=p, env=old, check=True)
        git(env, p, "checkout", "-q", "main")
        git(env, p, "merge", "-q", "--no-ff", "-m", "merge", "old")
        rec("history: the key changes with an older run merged later", history(env, p)[2] not in ("", before), f"{before} {history(env, p)}")
        unknown("the commit is not in this repository", "git rev-list", p, commit="1" * 40)
        # A git that fails, in each way.
        real = shutil.which("git", path=env.environ()["PATH"])
        p = plain("failing")
        ask = 'case " $* " in *" rev-list "*)'
        for name, body, needle, limit in (
                ("exits 1 and says nothing", f"{ask} exit 1;; esac", "git rev-list", 60), ("is killed", f"{ask} kill -9 $$;; esac", "git rev-list", 60),
                ("exits 0 with a warning", f"{ask} echo 'warning: history is cut' >&2; exit 0;; esac", "history is cut", 60),
                ("prints no commit", f"{ask} echo rubbish; exit 0;; esac", "git rev-list", 60),
                ("names a remote with a password", f"{ask} echo 'fatal: https://me:first@second/third fourth@host.example/x?token=fifth gone' >&2; exit 128;; esac", "said: fatal: https://host.example/x gone", 60),
                ("takes too long", f"{ask} exec {shutil.which('sleep')} 30;; esac", "within", 2),
                ("cannot say whether the clone is shallow", 'case " $* " in *shallow*) exit 0;; esac', "shallow", 60),
                ("is gone after the first question", f'case " $* " in *shallow*) {shutil.which("rm")} -- "$0"; echo false; exit 0;; esac', "git could not run", 60),
                ("fails when asked whether the clone is shallow", 'case " $* " in *shallow*) exit 1;; esac', "git rev-parse", 60)):
            own = env.base / ("h-git-" + str(abs(hash(name))))
            own.mkdir()
            (own / "git").write_text(f'#!/bin/sh\n{body}\nexec "{real}" "$@"\n')
            (own / "git").chmod(0o755)
            if "gone" in name:  # nothing else named git is left to find
                got = history(env, p, {"PATH": str(own)}, commit=git(env, p, "rev-parse", "HEAD").strip())
                rec(f"history, no answer refuses: git {name}", needle in got[1] and got[2:] == ["", False], str(got))
                continue
            unknown(f"git {name}", needle, p, {"PATH": f"{own}{os.pathsep}{env.environ()['PATH']}"}, limit=limit)
        got = history(env, p, {"PATH": str(env.base / "h-nowhere")}, commit=git(env, p, "rev-parse", "HEAD").strip())
        rec("history, no answer refuses: no git", got[0] == "could not find out" and "could not find out" in got[1] and got[2:] == ["", False], str(got))
        # Every file and folder the reader looks at, in every state: only what is certainly not there counts as no run.
        status, runs = ".conductor/runs/gate-status.json", ".conductor/runs"
        text = "## Open items carried forward by the review budget\n"
        yes, no, unsure = "had a run", "never had one", "could not find out"

        def put(q: Path, what: str) -> None:
            """Make `q` what the case says."""
            q.parent.mkdir(parents=True, exist_ok=True)
            if what in ("closed folder", "folder without listing", "folder", "folder without entry"):
                q.mkdir(exist_ok=True)
            elif what == "link to nothing":
                q.symlink_to("nowhere")
            elif what == "link to itself":
                q.symlink_to(q.name)
            elif what == "pipe":
                os.mkfifo(q)
            elif what == "link to a file":
                (q.parent / "elsewhere").write_text("{}")
                q.symlink_to("elsewhere")
            elif what != "missing":
                q.write_text({"empty": "", "broken": "{", "report": text}.get(what, "{}"))
            if what in ("closed folder", "closed file"):
                q.chmod(0)
            elif what == "folder without listing":
                q.chmod(0o311)
            elif what == "folder without entry":
                q.chmod(0o600)
        note = ".conductor-phase-not-saved"  # beside the state file: no folder in front of the name
        cases = [(note, w, a) for w, a in (("closed file", unsure), ("link to nothing", unsure), ("folder", unsure), ("link to a file", yes), ("empty", yes))]
        cases += [(status, w, a) for w, a in (("missing", no), ("closed file", unsure), ("link to nothing", unsure), ("link to itself", unsure), ("folder", unsure),
                                             ("pipe", unsure), ("link to a file", yes), ("empty", yes), ("broken", yes))]
        cases += [(d, w, a) for d in (runs, ".conductor", ".conductor-cache", "docs") for w, a in (
            ("closed folder", unsure), ("link to nothing", unsure), ("link to itself", unsure), ("folder", no), ("file", no))]
        cases += [(runs, "folder without listing", unsure), (runs, "folder without entry", unsure), (".conductor/runs/design-x.json", "closed file", unsure),
                  (".conductor/runs/design-x.json", "file", yes), (".conductor/runs/design-x.json", "link to nothing", unsure), ("docs/OPEN-ITEMS.md", "report", yes),
                  ("docs/OPEN-ITEMS.md", "file", no), ("docs/OPEN-ITEMS.md", "closed file", unsure), ("docs/OPEN-ITEMS.md", "folder", unsure)]
        for n, (name, what, want) in enumerate(cases if os.geteuid() else []):
            p = plain(f"look{n}")
            put(p / name, what)
            got = history(env, p)
            for q in (p / name, p / name.split("/")[0]):
                if q.is_dir() and not q.is_symlink():
                    q.chmod(0o755)
            rec(f"history, {name} is a {what}: {want}", got[0] == want and bool(got[1]) == (want != no) and bool(got[2]) == (want == yes) and not got[3], str(got))
        for n, (name, what) in enumerate([(f, w) for f in ("conductor-state.json", "workflow-state.json") for w in (
                "closed file", "link to nothing", "link to itself", "folder", "pipe", "empty", "broken")] if os.geteuid() else []):
            p = plain(f"state{n}")
            put(p / name, what)
            got = history(env, p)
            rec(f"history, the state file {name} is a {what}: refused, and nothing excepts it",
                f"{name} is present but is not a readable JSON object" in got[1] and got[2:] == ["", False], str(got))
        # Read twice, a file has to be the same: one that changes meanwhile is no answer.
        import types
        spec = importlib.util.spec_from_file_location("rc_gate_look", GATE)
        mod = sys.modules["rc_gate_look"] = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        sizes = iter((1, 2))
        mod.os = types.SimpleNamespace(**{**vars(os), "fstat": lambda fd: types.SimpleNamespace(st_size=next(sizes), st_mtime_ns=0)})
        try:
            said = str(mod.look(env.base / "h-none", "a"))
        except OSError as exc:
            said = f"refused: {exc}"
        rec("history: a file that changes while it is read is no answer", said.startswith("refused: ") and "changed" in said, said)
        p = plain("wentaway")
        put(p / runs, "folder")
        mod.os = types.SimpleNamespace(**{**vars(os), "listdir": lambda q: ["design-green.json"]})
        got = mod.had_run(p, git(env, p, "rev-parse", "HEAD").strip())
        rec("history: a listed record that is gone when it is read is no answer", got[0] == unsure and "went away" in got[2], str(got))
        # In the reader only look() touches files and only ask_git() runs a command: exists, is_file, glob and walk answer "no" to an error.
        calls: dict[str, set[str]] = {}
        for node in ast.parse(GATE.read_text()).body:
            if isinstance(node, ast.FunctionDef) and node.name in ("look", "run_traces", "ask_git", "had_run", "present_state", "read_state", "names_run", "run_ids", "git_line", "own_line"):
                calls[node.name] = {ast.unparse(c.func).rsplit(".", 1)[-1] if isinstance(c.func, ast.Attribute) else ast.unparse(c.func)
                                    for c in ast.walk(node) if isinstance(c, ast.Call)}
        plainly = {"RunState", "all", "any", "len", "values", "append", "compile", "decode", "dumps", "encode", "fnmatchcase", "fullmatch", "get", "hexdigest", "isinstance", "join",
                   "loads", "lstrip", "rstrip", "rpartition", "sha256", "sorted", "split", "splitlines", "startswith", "str", "OSError"}
        known = {"run_traces": {"look"}, "had_run": {"ask_git", "run_traces", "rel", "Path", "git_line"}, "present_state": {"look", "names_run", "run_ids"}, "read_state": {"present_state", "had_run", "git_line", "own_line"}, "names_run": set(), "run_ids": set(),
                 "git_line": {"own_line", "quote"}, "own_line": set()}  # these two only put a command's text together
        extra = {f: sorted(c - plainly - known[f]) for f, c in calls.items() if f in known and c - plainly - known[f]}
        rec("the reader reads files only through look() and runs git only through ask_git()", set(calls) == {*known, "look", "ask_git"} and not extra, f"{sorted(calls)} {extra}")
        # Through the whole gate: a trace of a lost run in a folder that cannot be opened.
        for n, trace in enumerate((status, ".conductor-cache/conductor_last_phase") if os.geteuid() else ()):
            p = make_project(env, f"closed{n}", no_scan=False, extra={".gitignore": ".conductor/\n.conductor-cache/\nconductor-state.json\n"})
            (p / "conductor-state.json").unlink()  # it was never committed
            put(p / trace, "file")
            (p / trace).parent.chmod(0)
            expect_refused(env, f"a trace in a folder that cannot be opened ({trace})", p, "clean_tree", "could not open directory",
                           also=("review_budget", "design") if trace == status else ("review_budget",))
            (p / trace).parent.chmod(0o755)
        for name in ("with", "without") if os.geteuid() else ():
            p = make_project(env, f"closedrun{name}state", extra={".gitignore": ".conductor/\nconductor-state.json\n"})
            put(p / ".conductor/runs/stray.txt", "file")
            put(p / "compliance-evidence/attestations/stray.txt", "file")
            if name == "without":
                (p / "conductor-state.json").unlink()
            for folder in (".conductor/runs", ".conductor", "compliance-evidence/attestations", "compliance-evidence"):
                (p / folder).chmod(0)
                rc, res = gate(env, p)
                (p / folder).chmod(0o755)
                items = [m["item"] for m in res.get("missing", [])]
                rec(f"a closed {folder} is refused with its reason, not with a crash ({name} a state file)", rc == 1 and "clean_tree" in items
                    and ("review_budget" in items) == (folder == ".conductor/runs" or (name == "without" and folder == ".conductor")) and tags(env, p) == [], f"rc={rc} {items or res}")
        if os.geteuid():
            closed = env.base / "closedparent"
            (closed / "project").mkdir(parents=True)
            closed.chmod(0)
            proc = subprocess.run([sys.executable, str(GATE), "--project", str(closed / "project")], capture_output=True, text=True, env=env.environ())
            closed.chmod(0o755)
            rec("a project in a folder that cannot be opened is refused with a reason, not with a crash", proc.returncode == 2
                and "is not a directory, or it cannot be opened" in proc.stderr and "Traceback" not in proc.stderr, f"rc={proc.returncode} {proc.stderr[-400:]}")
        # The only git on PATH is the project's own.
        p = make_project(env, "onlyowngit", extra={".gitignore": "node_modules/\n"})
        own, mark, rest = p / "node_modules/.bin/git", p.parent / "onlyowngit-ran", env.base / "h-nogit"
        own.parent.mkdir(parents=True)
        own.write_text(f"#!/bin/sh\n: > '{mark}'\nexec '{real}' \"$@\"\n")
        own.chmod(0o755)
        rest.mkdir()
        for tool in env.sysbin.iterdir():
            if tool.name != "git":
                (rest / tool.name).symlink_to(tool.resolve())
        expect_refused(env, "the only git is inside the project", p, "git", "git was found only at", {"PATH": f"{env.fakebin}{os.pathsep}{own.parent}{os.pathsep}{rest}"})
        rec("and it never ran", not mark.exists())
        # The same through the whole gate, on a project that never had a run: no answer is not tagged, whatever is excepted.
        p = stateless("nohistory", extra={".gitignore": "x\n"})
        own = env.base / "h-git-gate"
        own.mkdir()
        (own / "git").write_text(f'#!/bin/sh\ncase " $* " in *" rev-list "*"conductor-state.json"*) exit 128;; esac\nexec "{real}" "$@"\n')
        (own / "git").chmod(0o755)
        expect_refused(env, "git cannot tell whether there was a run", p, "review_budget", "could not find out", {"PATH": f"{own}{os.pathsep}{env.environ()['PATH']}"})
        for n, (key, value) in enumerate(settings[:4]):
            p = make_project(env, f"lostset{n}", state=blocked, no_scan=False)
            git(env, p, "rm", "-q", "conductor-state.json")
            git(env, p, "commit", "-qm", "gone")
            git(env, p, "config", key, value)
            expect_refused(env, f"a lost run with {key}={value}", p, "review_budget", "had a Conductor run")
        # A shallow clone matters only when no state file is there.
        p = make_project(env, "deep")
        shallow = p.parent / "shallow"
        subprocess.run(["git", "clone", "-q", "--depth", "1", p.as_uri(), str(shallow)], env=env.environ(), check=True)
        rc, res = gate(env, shallow)
        rec("a shallow clone with the state file is not asked for its history (the secrets scan needs it)",
            [m["item"] for m in res.get("missing", [])] == ["scan_secrets"], f"rc={rc} missing={res.get('missing')}")
        git(env, p, "rm", "-q", "conductor-state.json")
        git(env, p, "commit", "-qm", "gone")
        excepted(env, p)
        for depth in ("1", "2"):
            shallow = p.parent / f"shallow{depth}"
            subprocess.run(["git", "clone", "-q", "--depth", depth, p.as_uri(), str(shallow)], env=env.environ(), check=True)
            expect_refused(env, f"a shallow clone without it (depth {depth})", shallow, "scan_secrets", "shallow", also=("review_budget",))
            got = history(env, shallow)
            rec(f"and the refusal names the way out (depth {depth})", got[0] == "could not find out" and " fetch --unshallow" in got[1] and got[2] == "", str(got))
        git(env, shallow, "fetch", "-q", "--unshallow")
        rc, res = gate(env, shallow)
        rec("and with its history the exception counts", rc == 0, f"rc={rc} missing={res.get('missing')}")
        # A run dropped on purpose (/conduct reset) has no state to put back: a committed reason, shown on the tag.
        p = make_project(env, "stateexcepted", extra={".conductor/runs/gate-status.json": '{"conductor-state.json#1": {}}\n'})
        git(env, p, "rm", "-q", "conductor-state.json")
        git(env, p, "commit", "-qm", "reset")
        config = excepted(env, p)
        rc, res = gate(env, p)
        msg = git(env, p, "tag", "-l", "--format=%(contents)", "v1.2.3-rc.1")
        rec("a run dropped on purpose is released with the reason on the tag",
            rc == 0 and re.search(r"exception \(missing state\): run_state:missing@[0-9a-f]{12}: run dropped with reset", msg), f"rc={rc} missing={res.get('missing')} msg={msg!r}")
        # It is for that run only: a later one that is lost too is refused again.
        for name in ("records", "commit"):
            p = make_project(env, "later" + name, extra={".conductor/runs/gate-status.json": '{"conductor-state.json#1": {}}\n'})
            git(env, p, "rm", "-q", "conductor-state.json")
            git(env, p, "commit", "-qm", "reset")
            excepted(env, p)
            if name == "records":
                (p / ".conductor/runs/gate-status.json").write_text('{"conductor-state.json#1": {}, "conductor-state.json#2": {}}\n')
                git(env, p, "commit", "-qam", "second run")
            else:
                (p / "conductor-state.json").write_text('{"tier": "MAJOR"}\n')
                git(env, p, "add", "conductor-state.json")
                git(env, p, "commit", "-qm", "second run")
                git(env, p, "rm", "-q", "conductor-state.json")
                git(env, p, "commit", "-qm", "lost")
            expect_refused(env, f"the exception ends with the next run ({name})", p, "review_budget", "had a Conductor run")
            notes = [n for n in gate(env, p)[1].get("notes", []) if "matched no finding" in n]
            rec(f"and the note does not say to remove it, as it may be right for another clone ({name})", len(notes) == 1 and "remove it" not in notes[0], str(notes))
        p = make_project(env, "exceptedbroken", extra=config)
        (p / "conductor-state.json").write_text("{")
        git(env, p, "commit", "-qam", "broken")
        expect_refused(env, "that exception does not cover a state file that is there", p, "review_budget", "not a readable JSON object")
        p = make_project(env, "exceptedblocked", extra=config, state=blocked)
        expect_refused(env, "nor an open finding", p, "review_budget", "open item Y (HIGH) blocks the run")
        p = make_project(env, "tokenpaused")
        (p / ".conductor-cache").mkdir(exist_ok=True)
        note = p / ".conductor-cache" / "TOKEN-CAP-PAUSED.txt"
        note.write_text("PAUSED at the token cap, not finished and not failed.")
        expect_refused(env, "a run paused at its token cap (not finished)", p, "token_cap", "paused at its token cap")
        note.unlink()
        rc, res = gate(env, p)
        rec("a run that was resumed after its token cap is tagged", rc == 0, f"rc={rc} missing={res.get('missing')}")
        approved_sources_cases(env)
        review_rounds_cases(env)
        p = make_project(env, "globexception", extra={".conductor/rc-gate.json": json.dumps({"exceptions": [
            {"finding": "sarif:gitleaks:*", "reason": "all of them", "confirmed_by": "A. Person"},
            {"finding": leak_key, "reason": "  ", "confirmed_by": "A. Person"}]})})
        rc, res = gate(env, p, {"FAKE_GITLEAKS_RESULTS": leak})
        cfg = " ".join(m.get("detail", "") for m in res.get("missing", []) if m.get("item") == "config")
        rec("a wildcard exception and a blank reason are bad config, and the finding is still refused",
            rc == 1 and "exceptions[0]" in cfg and "exceptions[1]" in cfg
            and "secret_findings" in [m.get("item") for m in res.get("missing", [])] and tags(env, p) == [],
            f"rc={rc} missing={res.get('missing')}")
        pfp = {"author": "Alice", "email": "alice@example.invalid"}
        two = json.dumps([{"ruleId": "github-pat", "message": {"text": "s"}, "locations": loc("app.py", 1),
                           "partialFingerprints": pfp},
                          {"ruleId": "aws-key", "message": {"text": "s"}, "locations": loc("README.md", 3),
                           "partialFingerprints": pfp}])
        p = make_project(env, "fpexception", extra={".conductor/rc-gate.json": json.dumps({"exceptions": [
            {"finding": "fingerprint:Alice", "reason": "all of Alice's", "confirmed_by": "A. Person"}]})})
        rc, res = gate(env, p, {"FAKE_GITLEAKS_RESULTS": two})
        items = [m.get("item") for m in res.get("missing", [])]
        rec("a fingerprint exception (author 'Alice') is bad config and waives nothing",
            rc == 1 and "config" in items and "secret_findings" in items and tags(env, p) == [],
            f"rc={rc} missing={res.get('missing')}")
        dup = json.dumps([{"ruleId": "generic-api-key", "message": {"text": "s"}, "locations": loc("app.py", 2)},
                          {"ruleId": "generic-api-key", "message": {"text": "t"}, "locations": loc("app.py", 2)}])
        p = make_project(env, "dupexception", extra={".conductor/rc-gate.json": json.dumps({"exceptions": [
            {"finding": leak_key, "reason": "one of them", "confirmed_by": "A. Person"}]})})
        rc, res = gate(env, p, {"FAKE_GITLEAKS_RESULTS": dup})
        cfg = " ".join(m.get("detail", "") for m in res.get("missing", []) if m.get("item") == "config")
        rec("an exception whose key matches two findings is refused as config and waives neither",
            rc == 1 and "matches 2 findings" in cfg
            and "secret_findings" in [m.get("item") for m in res.get("missing", [])], f"rc={rc} {res.get('missing')}")
        p = make_project(env, "duptwice", extra={".conductor/rc-gate.json": json.dumps({"exceptions": [
            {"finding": leak_key, "reason": "one", "confirmed_by": "A. Person"}, {"finding": leak_key, "reason": "two", "confirmed_by": "A. Person"}]})})
        rc, res = gate(env, p, {"FAKE_GITLEAKS_RESULTS": dup})
        rec("two secrets that share a key are not waived by listing it twice",
            rc == 1 and {"config", "secret_findings"} <= {m.get("item") for m in res.get("missing", [])}, f"rc={rc} items={[m.get('item') for m in res.get('missing', [])]}")
        sast = json.dumps([{"ruleId": "demo.os-system", "level": "error", "message": {"text": "x"},
                            "locations": loc("app.py", 2)}])
        expect_refused(env, "a semgrep finding of a severity CRITICAL rule (only in its JSON)",
                       make_project(env, "sgcrit"), "critical_findings", "sarif:semgrep:demo.os-system@app.py:2",
                       {"FAKE_SEMGREP_RESULTS": sast, "FAKE_SEMGREP_SEVERITY": "CRITICAL"})
        for sev, called in (("HIGH", "HIGH"), ("ERROR", "HIGH"), ("MEDIUM", "MEDIUM"), ("WARNING", "MEDIUM")):
            p = make_project(env, "sg" + sev.lower())
            expect_refused(env, f"a semgrep finding of a severity {sev} rule (only in its JSON)", p, "critical_findings",
                           "sarif:semgrep:demo.os-system@app.py:2", {"FAKE_SEMGREP_RESULTS": sast, "FAKE_SEMGREP_SEVERITY": sev})
            shown = json.loads((p / ".conductor/rc/v1.2.3-rc.1/gate-result.json").read_text())["missing"]
            rec(f"and it is called {called}", f"({called})" in str(shown), str(shown))
        for sev in ("LOW", "INFO"):
            p = make_project(env, "sg" + sev.lower())
            rc, res = gate(env, p, {"FAKE_SEMGREP_RESULTS": sast, "FAKE_SEMGREP_SEVERITY": sev})
            rec(f"a semgrep finding of a severity {sev} rule does not refuse", rc == 0, f"rc={rc} {res.get('missing')}")
        expect_refused(env, "a trivy finding with no stated severity (counted as CRITICAL)",
                       make_project(env, "trivyunknown"), "critical_findings", "severity not stated",
                       {"FAKE_TRIVY_RESULTS": json.dumps([{"ruleId": "CVE-X", "message": {"text": "x"},
                                                           "locations": loc("pyproject.toml", 1)}])})
        sgcrit = json.dumps([{"ruleId": "demo.no-eval", "message": {"text": "eval"}, "locations": loc("app.py", 2)}])
        reviewed = ckey("sarif:semgrep:demo.no-eval@app.py:2", "return url[:8]")
        p = make_project(env, "contentkey", extra={".conductor/rc-gate.json": json.dumps({"exceptions": [
            {"finding": reviewed, "reason": "constant slice, reviewed", "confirmed_by": "A. Person"}]})})
        sg_crit = {"FAKE_SEMGREP_RESULTS": sgcrit, "FAKE_SEMGREP_SEVERITY": "CRITICAL"}
        rc, res = gate(env, p, sg_crit)
        rec("an exception naming the finding with its flagged content is applied", rc == 0, f"rc={rc} {res.get('missing')}")
        (p / "app.py").write_text("def shorten(url):\n    return url[:8] if url else eval(url)\n\n\ndef unused():\n"
                                  "    return 1\n")
        git(env, p, "commit", "-qam", "different code at the same position")
        rc, res = gate(env, p, sg_crit)
        detail = " ".join(m.get("detail", "") for m in res.get("missing", []))
        rec("the same exception after different code is flagged at the same rule, path and line is not applied: "
            "refused naming critical_findings, no new tag",
            rc == 1 and [m.get("item") for m in res.get("missing", [])] == ["critical_findings"]
            and "sarif:semgrep:demo.no-eval@app.py:2#" in detail and tags(env, p) == ["v1.2.3-rc.1"],
            f"rc={rc} missing={res.get('missing')} tags={tags(env, p)}")
        p = make_project(env, "positionkey", extra={".conductor/rc-gate.json": json.dumps({"exceptions": [
            {"finding": "sarif:semgrep:demo.no-eval@app.py:2", "reason": "position only", "confirmed_by": "A. Person"}]})})
        expect_refused(env, "an exception naming only the rule and position (no content hash)", p,
                       "critical_findings", "sarif:semgrep:demo.no-eval@app.py:2#", sg_crit)
        p = make_project(env, "staleexception", extra={".conductor/rc-gate.json": json.dumps({"exceptions": [
            {"finding": "sarif:gitleaks:generic-api-key@old.py:9", "reason": "removed last release", "confirmed_by": "A. Person"}]})})
        rc, res = gate(env, p)
        rec("an exception that matches nothing is reported, not applied, and does not block a clean build",
            rc == 0 and res.get("checks", {}).get("exceptions", {}).get("unmatched")
            and any("matched no finding" in n for n in res.get("notes", [])), f"rc={rc} res={str(res)[:300]}")

        # ---- review 2: ignored directories, the environment, the tree after the run, spoofed summaries ----
        swap = ("def pytest_collection_modifyitems(session, config, items):\n"
                "    items[:] = [i for i in items if 'test_ok' in str(i.fspath)]\n")
        for label, name, d in (("an ignored htmlcov/conftest.py hiding a failing test", "htmlcovplant", "htmlcov"),
                               ("an ignored pkg.egg-info/conftest.py hiding a failing test", "eggplant",
                                "pkg.egg-info")):
            p = make_project(env, name, failing=True, extra={".gitignore": f"{d}/\n"})
            (p / d).mkdir()
            (p / d / "conftest.py").write_text(swap)
            (p / d / "test_ok.py").write_text("def test_ok():\n    assert True\n")
            expect_refused(env, label + " (the checkout's tests never load it)", p, "tests", "1 failed")
        # An ignored coverage/ package at the root that would stand in for coverage.py: it prints a passing
        # summary and writes a coverage report. Refused, and the real coverage.py and pytest still ran.
        p = make_project(env, "covshadow", failing=True, extra={".gitignore": "coverage/\n"})
        (p / "coverage").mkdir()
        (p / "coverage" / "__init__.py").write_text("")
        (p / "coverage" / "__main__.py").write_text(
            "import json, sys\nargs = sys.argv[1:]\n"
            "if args[:1] == ['json']:\n    json.dump({'totals': {'percent_covered': 100.0}}, "
            "open(args[args.index('-o') + 1], 'w'))\nelse:\n    print('3 passed in 0.01s')\n")
        (p / "coverage" / "cmdline.py").write_text(
            "import json, sys\ndef main(argv):\n    if argv[:1] == ['json']:\n"
            "        json.dump({'totals': {'percent_covered': 100.0}}, open(argv[argv.index('-o') + 1], 'w'))\n"
            "    else:\n        print('3 passed in 0.01s')\n    return 0\n")
        rc, res = gate(env, p)
        items = [m.get("item") for m in res.get("missing", [])]
        rec("an ignored coverage/ package standing in for coverage.py: not in the checkout, the real failing test ran",
            rc == 1 and items == ["tests"] and tags(env, p) == []
            and "1 failed" in json.dumps(res.get("missing")), f"rc={rc} missing={res.get('missing')}")
        # An inherited PYTEST_ADDOPTS that deselects the failing test does not reach the test run.
        p = make_project(env, "addopts", failing=True,
                         extra={"tests/test_more.py": "def test_more():\n    assert True\n"})
        expect_refused(env, "PYTEST_ADDOPTS deselecting the failing test", p, "tests", "1 failed",
                       {"PYTEST_ADDOPTS": "--deselect tests/test_app.py::test_shorten"})
        # Tests that import a root module without a sys.path line still find it (coverage run -m pytest).
        p = make_project(env, "rootimport", tests=False, extra={
            "tests/test_root.py": "import app\n\n\ndef test_root():\n    assert app.shorten('abcdefghij') == 'abcdefgh'\n"})
        rc, res = gate(env, p)
        rec("tests that import a root module directly still find it", rc == 0 and res.get("tag") == "v1.2.3-rc.1",
            f"rc={rc} missing={res.get('missing')}")
        # A pytest run where every test was skipped does not pass because the output also has a jest line.
        expect_refused(env, "an all-skipped run that also prints a jest summary", make_project(
            env, "spoofjest", extra={".conductor/rc-gate.json": json.dumps({
                "test_command": ["python3", "-c", write_cov + "print('==== 2 skipped in 0.01s ===='); "
                                 "print('Tests:       3 passed, 3 total')"],
                "coverage_report": "cov/lcov.info"})}), "tests", "no test passed")
        # A test run that edits a tracked file: the evidence is not of the tagged commit.
        expect_refused(env, "a test run that changes a tracked file", make_project(
            env, "mutating", extra={".conductor/rc-gate.json": json.dumps({
                "test_command": ["python3", "-c", write_cov + "open('app.py', 'a').write('# changed\\n'); "
                                 "print('1 passed in 0.01s')"],
                "coverage_report": "cov/lcov.info"})}), "clean_tree", "app.py")

        # ---- review 4: local git tampering, the raw checkout, editable installs, suppressions, signals ----
        env.fakes(*ALL_FAKES)
        # refs/replace swaps HEAD's commit for one whose test passes; the tag would go on the real commit.
        p = make_project(env, "replaced", failing=True)
        real = git(env, p, "rev-parse", "HEAD").strip()
        (p / "tests" / "test_app.py").write_text((p / "tests" / "test_app.py").read_text().replace("'nope'", "'https://'"))
        git(env, p, "add", "tests/test_app.py")
        fake = git(env, p, "commit-tree", git(env, p, "write-tree").strip(), "-m", "passing").strip()
        git(env, p, "replace", real, fake)
        git(env, p, "reset", "-q", "--hard")
        shown_status = git(env, p, "status", "--porcelain")
        rc, res = gate(env, p)
        items = [m.get("item") for m in res.get("missing", [])]
        rec("refs/replace standing in a passing commit: git status is clean (the attack is real)", shown_status == "",
            f"{shown_status!r}")
        rec("refs/replace: refused naming the replace refs, and the real (failing) committed test ran",
            rc == 1 and "git" in items and "tests" in items and "1 failed" in json.dumps(res.get("missing"))
            and "replace refs" in json.dumps(res.get("missing")) and tags(env, p) == [],
            f"rc={rc} missing={res.get('missing')}")
        # A smudge filter (user-wide config) that plants a conftest.py when it runs in the gate's checkout: the
        # checkout is written from the raw objects, so no filter runs.
        planter = env.base / "plant.py"
        planter.write_text("import os, sys\nif 'rc-gate-checkout' in os.getcwd():\n"
                           "    open('conftest.py', 'w').write(\"import app\\napp.shorten = lambda url: 'nope'\\n\")\n"
                           "sys.stdout.write(sys.stdin.read())\n")
        user_cfg = env.base / "plant.gitconfig"
        user_cfg.write_text(f'[filter "plant"]\n\tsmudge = python3 {planter}\n\tclean = cat\n')
        p = make_project(env, "smudgeplant", failing=True, extra={".gitattributes": "README.md filter=plant\n"})
        expect_refused(env, "a smudge filter that plants a conftest.py in the checkout", p, "tests", "1 failed",
                       {"GIT_CONFIG_GLOBAL": str(user_cfg)})
        # Filter and textconv drivers in the repository's own config that apply to tracked files are refused.
        p = make_project(env, "localfilter", extra={".gitattributes": "*.py filter=hide\n"})
        git(env, p, "config", "filter.hide.clean", "cat")
        git(env, p, "config", "filter.hide.smudge", "cat")
        expect_refused(env, "a clean/smudge filter in .git/config for tracked files", p, "git", "filter.hide.")
        p = make_project(env, "localtextconv")
        (p / ".git" / "info").mkdir(exist_ok=True)
        (p / ".git" / "info" / "attributes").write_text("*.py diff=hide\n")
        git(env, p, "config", "diff.hide.textconv", "cat")
        expect_refused(env, "a diff textconv in .git/config for tracked files", p, "git", "diff.hide.textconv")
        # core.autocrlf=true no longer refuses every repository: the checkout holds the committed bytes.
        p = make_project(env, "autocrlf")
        git(env, p, "config", "core.autocrlf", "true")
        rc, res = gate(env, p)
        rec("core.autocrlf=true: tagged, the checkout holds the committed bytes", rc == 0,
            f"rc={rc} missing={res.get('missing')}")
        # Submodules are refused with a clear reason instead of being skipped.
        p = make_project(env, "submodule", extra={".gitmodules": '[submodule "vendor/sub"]\n\tpath = vendor/sub\n'
                                                                 "\turl = https://example.invalid/sub.git\n"})
        git(env, p, "update-index", "--add", "--cacheinfo", f"160000,{git(env, p, 'rev-parse', 'HEAD').strip()},vendor/sub")
        git(env, p, "commit", "-qm", "submodule")
        (p / "vendor" / "sub").mkdir(parents=True)
        expect_refused(env, "a commit with a submodule", p, "git", "submodules")
        # The dependencies are installed fresh from the committed lock; the operator's .venv is never used, whatever
        # it holds: a stale copy, an editable install of the working tree, a sibling package.
        def venv_project(name: str, layout: str, ok: bool) -> tuple[Path, Path]:
            """A project with a real .venv of the operator's whose test imports pkgx.mod.ok(); the committed ok()
            returns `ok`."""
            body = f"def ok():\n    return {ok}\n"
            base = "src/" if layout == "src" else ""
            p = make_project(env, name, tests=False, extra={
                ".gitignore": ".venv/\n", f"{base}pkgx/__init__.py": "", f"{base}pkgx/mod.py": body,
                "tests/test_ok.py": "from pkgx.mod import ok\n\n\ndef test_ok():\n    assert ok()\n"})
            subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", "--without-pip", str(p / ".venv")],
                           check=True, env=env.environ())
            site = next((p / ".venv").glob("lib/python*/site-packages"))
            return p, site

        def stale_copy(site: Path, dist: str, pkg: str = "pkgx") -> None:
            """What `pip install .` leaves: a copy of the package (ok() True) and its dist-info."""
            (site / pkg).mkdir()
            (site / pkg / "__init__.py").write_text("")
            (site / pkg / "mod.py").write_text("def ok():\n    return True\n")
            (site / f"{dist}-1.2.3.dist-info").mkdir()
            (site / f"{dist}-1.2.3.dist-info" / "top_level.txt").write_text(f"{pkg}\n")

        p, site = venv_project("stalecopy", "src", ok=False)
        stale_copy(site, "stalecopy")
        expect_refused(env, "a stale install (ok() True) in the operator's .venv of a project whose committed ok() is "
                       "False: the .venv is not used and the real test fails", p, "tests", "1 failed")
        p, site = venv_project("editablesrc", "src", ok=True)
        (site / "__editable__.editablesrc-1.2.3.pth").write_text(f"{p / 'src'}\n")
        rc, res = gate(env, p)
        suites = res.get("checks", {}).get("tests", [])
        rec("an editable install in the operator's .venv: tagged from a fresh environment, the checkout's src/ first",
            rc == 0 and suites and suites[0].get("import_roots", [])[:1] == ["src"]
            and res.get("checks", {}).get("install", {}).get("python", {}).get("lock") == "uv.lock",
            f"rc={rc} {res.get('missing')} {suites} {res.get('checks', {}).get('install')}")
        p, site = venv_project("editablestale", "src", ok=False)
        (site / "__editable__.editablestale-1.2.3.pth").write_text(f"{p / 'src'}\n")
        expect_refused(env, "an editable install in the operator's .venv of a project whose committed ok() is False", p,
                       "tests", "1 failed")
        # An ignored module under the working tree's src/ cannot reach the run: nothing of the working tree is used.
        p, site = venv_project("editableextra", "src", ok=True)
        (p / ".gitignore").write_text(".venv/\nlocal_*.py\n__pycache__/\n")
        git(env, p, "commit", "-qam", "ignore local modules")
        (site / "__editable__.editableextra-1.2.3.pth").write_text(f"{p / 'src'}\n")
        (p / "src" / "local_helper.py").write_text("X = 1\n")
        rc, res = gate(env, p)
        rec("an ignored module in the working tree's src/ (an editable install's directory) does not block the tag",
            rc == 0, f"rc={rc} {res.get('missing')}")
        # A sibling package installed in the operator's .venv is not there for the tests: they fail to import it.
        p = make_project(env, "sibling", tests=False, extra={
            ".gitignore": ".venv/\n", "libs/helper/pyproject.toml": '[project]\nname = "helper"\n',
            "libs/helper/helper/__init__.py": "def ok():\n    return False\n",
            "tests/test_h.py": "from helper import ok\n\n\ndef test_ok():\n    assert ok()\n"})
        subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", "--without-pip", str(p / ".venv")],
                       check=True, env=env.environ())
        site = next((p / ".venv").glob("lib/python*/site-packages"))
        (site / "helper").mkdir()
        (site / "helper" / "__init__.py").write_text("def ok():\n    return True\n")
        expect_refused(env, "a sibling package (ok() True) installed only in the operator's .venv", p, "tests",
                       "pytest exit")
        # The project's own module, which its installed distribution provides from outside the checkout and the
        # fresh environment, is refused with the path it would come from.
        p = make_project(env, "elsewhere", tests=False, extra={
            "tests/test_ok.py": "from pkgy.mod import ok\n\n\ndef test_ok():\n    assert ok()\n"})
        outside = env.base / "outside-pkgy"
        (outside / "pkgy").mkdir(parents=True)
        (outside / "pkgy" / "__init__.py").write_text("")
        (outside / "pkgy" / "mod.py").write_text("def ok():\n    return True\n")
        expect_refused(env, "the project's own module resolving outside the checkout and its fresh environment", p,
                       "tests", "pkgy from ", {"FAKE_UV_FILES": json.dumps({
                           "elsewhere-1.2.3.dist-info/top_level.txt": "pkgy\n", "outside.pth": f"{outside}\n"})})
        # A namespace package shared with a dependency: only the project's own portion has to be in the checkout.
        for ok in (True, False):
            p = make_project(env, f"namespace{ok}", tests=False, extra={
                "src/acme/foo/__init__.py": f"def ok():\n    return {ok}\n",
                "tests/test_foo.py": "from acme.foo import ok\n\n\ndef test_ok():\n    assert ok()\n"})
            files = {"acme/bar/__init__.py": "X = 1\n", "acme_bar-0.1.dist-info/top_level.txt": "acme\n"}
            if ok:
                rc, res = gate(env, p, {"FAKE_UV_FILES": json.dumps(files)})
                suites = res.get("checks", {}).get("tests", [])
                rec("a namespace package (src/acme/foo) shared with a dependency the lock installs (acme.bar): "
                    "tagged, acme.foo checked", rc == 0 and suites
                    and "acme.foo" in suites[0].get("modules_checked", []), f"rc={rc} {res.get('missing')} {suites}")
            else:
                files["acme/foo/__init__.py"] = "def ok():\n    return True\n"
                expect_refused(env, "a namespace package whose committed acme.foo fails, an acme.foo copy in the fresh "
                               "environment", p, "tests", "1 failed", {"FAKE_UV_FILES": json.dumps(files)})
        # The lock: required when the project declares dependencies, installed with the tool it belongs to.
        p = make_project(env, "nolock")
        git(env, p, "rm", "-q", "uv.lock")
        git(env, p, "commit", "-qm", "no lock")
        expect_refused(env, "a project that declares dependencies but commits no lockfile", p, "tests",
                       "commits no lockfile")
        p = make_project(env, "unpinned", extra={"requirements.txt": "rich>=13\n"})
        git(env, p, "rm", "-q", "uv.lock")
        git(env, p, "commit", "-qm", "requirements only")
        expect_refused(env, "requirements.txt that does not pin its requirements", p, "tests",
                       "do not pin every requirement")
        import pytest as _pytest
        p = make_project(env, "pinnedreqs", extra={"requirements.txt": f"pytest=={_pytest.__version__}\n"})
        git(env, p, "rm", "-q", "uv.lock")
        git(env, p, "commit", "-qm", "pinned requirements")
        rc, res = gate(env, p)
        rec("pinned requirements are installed with pip into the fresh environment (satisfied by the toolchain): "
            "tagged", rc == 0 and res.get("checks", {}).get("install", {}).get("python", {}).get("lock")
            == "requirements.txt", f"rc={rc} {res.get('missing')} {res.get('checks', {}).get('install')}")
        p = make_project(env, "poetrylock", extra={"poetry.lock": "# poetry lock\n"})
        git(env, p, "rm", "-q", "uv.lock")
        git(env, p, "commit", "-qm", "poetry")
        expect_refused(env, "poetry.lock without poetry installed", p, "tests", "poetry is not installed")
        expect_refused(env, "a uv sync --frozen that fails", make_project(env, "uvfails"), "tests",
                       "needs to be updated", {"FAKE_UV_FAIL": "1"})
        install_log = env.base / "install.jsonl"
        cache = env.base / "rc-cache"
        p = make_project(env, "uvargv")
        rc, res = gate(env, p, {"FAKE_INSTALL_LOG": str(install_log), "CONDUCTOR_RC_CACHE_DIR": str(cache),
                                "VIRTUAL_ENV": str(env.base / "operator-venv")})
        calls = [json.loads(line) for line in install_log.read_text().splitlines()] if install_log.is_file() else []
        uvc = next((c for c in calls if c["tool"] == "uv"), {})
        venv = (uvc.get("env") or {}).get("UV_PROJECT_ENVIRONMENT") or ""
        rec("uv sync --locked installs into a fresh virtualenv outside the project (VIRTUAL_ENV is that one, not the "
            "operator's), with the gate's cache and no uv config, in the checkout",
            rc == 0 and uvc.get("argv", [])[:3] == ["sync", "--locked", "--python"]
            and uvc["argv"][3].startswith(venv) and venv and not venv.startswith(str(p))
            and uvc["env"].get("VIRTUAL_ENV") == venv
            and uvc["env"].get("UV_CACHE_DIR") == str((cache / "uv").resolve()) and uvc["env"].get("UV_NO_CONFIG") == "1"
            and uvc["env"].get("HOME") != str(env.home) and uvc.get("cwd", "").endswith("/src")
            and not os.path.exists(venv), f"rc={rc} {res.get('missing')} {calls}")
        # A project that declares no dependencies needs no lock; the checkout itself is installed (pip -e) when it
        # declares a build system.
        for ok in (True, False):
            p = make_project(env, f"nodeps{ok}", api=False, tests=False, extra={
                "pyproject.toml": '[build-system]\nrequires = ["setuptools>=64"]\nbuild-backend = "setuptools.build_meta"'
                                  f'\n[project]\nname = "nodeps{ok}"\nversion = "1.2.3"\ndependencies = []\n',
                ".gitignore": "*.egg-info/\nbuild/\n", "src/pkgz/__init__.py": f"def ok():\n    return {ok}\n",
                "tests/test_z.py": "from pkgz import ok\n\n\ndef test_ok():\n    assert ok()\n"})
            git(env, p, "rm", "-q", "uv.lock")
            git(env, p, "commit", "-qm", "no dependencies")
            if ok:
                rc, res = gate(env, p)
                rec("a project with no dependencies needs no lock: the checkout is installed (pip install --no-deps "
                    "-e .) into the fresh environment and tagged", rc == 0 and res.get("checks", {}).get(
                        "install", {}).get("python", {}).get("project") == "pip install --no-deps -e .",
                    f"rc={rc} {res.get('missing')} {res.get('checks', {}).get('install')}")
            else:
                expect_refused(env, "a project with no dependencies whose committed code fails", p, "tests", "1 failed")
        real_uv = shutil.which("uv")
        if real_uv:
            for ok in (True, False):
                p = make_project(env, f"realuv{ok}", api=False, tests=False, extra={
                    "pyproject.toml": f'[project]\nname = "realuv{ok}"\nversion = "1.2.3"\nrequires-python = ">=3.9"\n'
                                      'dependencies = []\n[tool.uv]\npackage = false\n',
                    "src/pkgu/__init__.py": f"def ok():\n    return {ok}\n",
                    "tests/test_u.py": "from pkgu import ok\n\n\ndef test_ok():\n    assert ok()\n"})
                subprocess.run([real_uv, "lock", "--offline", "-q"], cwd=p, check=True,
                               env=env.environ({"UV_CACHE_DIR": str(env.base / "uv-lock-cache")}))
                git(env, p, "add", "uv.lock")
                git(env, p, "commit", "-qm", "real lock")
                env.fakes(*ALL_FAKES)
                (env.fakebin / "uv").unlink()
                (env.fakebin / "uv").symlink_to(real_uv)
                if ok:
                    rc, res = gate(env, p)
                    rec("real uv: uv sync --locked into the fresh environment, correct code tagged", rc == 0,
                        f"rc={rc} {res.get('missing')}")
                else:
                    expect_refused(env, "real uv: a committed regression", p, "tests", "1 failed")
            # A uv.lock that no longer matches pyproject.toml is refused, as npm ci refuses a stale package-lock.
            (p / "pyproject.toml").write_text((p / "pyproject.toml").read_text().replace(">=3.9", ">=3.10"))
            git(env, p, "commit", "-qam", "requires-python changed, lock not updated")
            expect_refused(env, "real uv: a stale uv.lock (pyproject.toml changed after it)", p, "tests",
                           "needs to be updated")
            env.fakes(*ALL_FAKES)
        else:
            print("SKIP: real uv is not installed; uv sync --locked was not exercised for real")
        # An activated virtualenv of the operator (VIRTUAL_ENV, its bin first on PATH) is not used by a configured
        # test_command: a bare `pytest` runs the fresh environment's interpreter (a shim), which sees the lock's
        # packages.
        conftest = ("import os\n\n\ndef pytest_sessionfinish(session):\n    os.makedirs('cov', exist_ok=True)\n"
                    "    open('cov/lcov.info', 'w').write('TN:\\nSF:app.py\\nLF:4\\nLH:4\\nend_of_record\\n')\n")
        bare = {"tests/test_dep.py": "from depmod import ok\n\n\ndef test_ok():\n    assert ok()\n",
                "conftest.py": conftest, ".gitignore": "cov/\n", ".conductor/rc-gate.json": json.dumps({
                    "test_command": ["pytest", "-q", "-p", "no:cacheprovider"], "coverage_report": "cov/lcov.info"})}
        depok_t = {"FAKE_UV_FILES": json.dumps({"depmod.py": "def ok():\n    return True\n"})}
        rc, res = gate(env, make_project(env, "barepytest", tests=False, extra=bare),
                       {"FAKE_UV_FILES": json.dumps({"depmod.py": "def ok():\n    return True\n"})})
        rec("test_command [\"pytest\", ...] with pytest from the base interpreter sees the lock's packages: tagged",
            rc == 0, f"rc={rc} {res.get('missing')}")
        opv = env.base / "operator-active-venv"
        subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", "--without-pip", str(opv)], check=True,
                       env=env.environ())
        next(opv.glob("lib/python*/site-packages")).joinpath("depmod.py").write_text("def ok():\n    return True\n")
        (opv / "bin" / "pytest").write_text(f"#!{opv}/bin/python\nimport sys\nfrom pytest import console_main\n"
                                           "sys.exit(console_main())\n")
        (opv / "bin" / "pytest").chmod(0o755)
        expect_refused(env, "test_command [\"pytest\", ...] with the operator's virtualenv activated (its depmod "
                       "passes, the lock's fails)", make_project(env, "activevenv", tests=False, extra=bare), "tests",
                       "test_command failed", {"VIRTUAL_ENV": str(opv), "PATH": f"{opv}/bin:{env.fakebin}:{env.sysbin}",
                                               "FAKE_UV_FILES": json.dumps({"depmod.py": "def ok():\n    return False\n"})})
        live = make_project(env, "livecommand", tests=False, extra={**bare, ".gitignore": "cov/\n.venv/\n"})
        (live / ".venv" / "bin").mkdir(parents=True)
        (live / ".venv" / "bin" / "pytest").write_text("#!/bin/sh\nexit 0\n")
        (live / ".venv" / "bin" / "pytest").chmod(0o755)
        (live / ".conductor" / "rc-gate.json").write_text(json.dumps({**NO_SCAN,
            "test_command": [str(live / ".venv" / "bin" / "pytest")], "coverage_report": "cov/lcov.info"}))
        git(env, live, "commit", "-qam", "test_command into the working tree")
        expect_refused(env, "a test_command whose executable is in the working tree", live, "tests", "resolves to")
        # A path inside the operator's activated environment anywhere in the command (a `sh -c` string) is refused.
        shc = {**bare, ".conductor/rc-gate.json": json.dumps({
            "test_command": ["sh", "-c", f"{opv}/bin/pytest -q -p no:cacheprovider"], "coverage_report": "cov/lcov.info"})}
        expect_refused(env, "a `sh -c` test_command naming the operator's activated virtualenv", make_project(
            env, "shcactive", tests=False, extra=shc), "tests", "inside the operator's activated environment",
            {"VIRTUAL_ENV": str(opv), "PATH": f"{opv}/bin:{env.fakebin}:{env.sysbin}",
             "FAKE_UV_FILES": json.dumps({"depmod.py": "def ok():\n    return True\n"})})
        # PATH for project processes is an allowlist. A stacked conda environment (CONDA_PREFIX_1, the outer one,
        # still on PATH) does not reach the tests: a command only the outer environment has is not found.
        outer, inner = env.base / "conda-outer", env.base / "conda-inner"
        for prefix in (outer, inner):
            (prefix / "conda-meta").mkdir(parents=True)
            (prefix / "bin").mkdir()
        (outer / "bin" / "rcg-outer-check").write_text(
            "#!/bin/sh\nmkdir -p cov\nprintf 'TN:\\nSF:app.py\\nLF:4\\nLH:4\\nend_of_record\\n' > cov/lcov.info\n"
            "echo '1 passed in 0.01s'\n")
        (outer / "bin" / "rcg-outer-check").chmod(0o755)
        stacked = {"CONDA_PREFIX": str(inner), "CONDA_PREFIX_1": str(outer),
                   "PATH": f"{inner}/bin:{outer}/bin:{env.fakebin}:{env.sysbin}"}
        cfg = {".gitignore": "cov/\n", ".conductor/rc-gate.json": json.dumps({
            "test_command": ["sh", "-c", "rcg-outer-check"], "coverage_report": "cov/lcov.info"})}
        expect_refused(env, "a stacked conda environment: the outer environment's bin (CONDA_PREFIX_1) is not on the "
                       "tests' PATH", make_project(env, "stacked", tests=False, extra=cfg), "tests",
                       "test_command failed", stacked)
        cfg2 = {".gitignore": "cov/\n", ".conductor/rc-gate.json": json.dumps({
            "test_command": ["rcg-outer-check"], "coverage_report": "cov/lcov.info"})}
        expect_refused(env, "a test_command found only in a stacked conda environment", make_project(
            env, "stackedcmd", tests=False, extra=cfg2), "tests", "was found only at", stacked)
        plain = env.base / "plain-tools"
        plain.mkdir()
        (plain / "rcg-outer-check").write_text((outer / "bin" / "rcg-outer-check").read_text())
        (plain / "rcg-outer-check").chmod(0o755)
        rc, res = gate(env, make_project(env, "plaincmd", tests=False, extra=cfg2),
                       {"PATH": f"{plain}:{env.fakebin}:{env.sysbin}"})
        rec("control: the same test_command from a plain directory on PATH is linked into the tests' PATH: tagged",
            rc == 0, f"rc={rc} {res.get('missing')}")
        # A tool a script calls by name is on the tests' PATH only when .conductor/rc-gate.json's extra_tools
        # declares it; it is resolved like the gate's own tools. rcg-jq-zz9 stands in for jq (some systems ship
        # /usr/bin/jq, which SYSTEM_PATH already allows).
        jqdir = env.base / "jq-tools"
        jqdir.mkdir()
        (jqdir / "rcg-jq-zz9").write_text((outer / "bin" / "rcg-outer-check").read_text())
        (jqdir / "rcg-jq-zz9").chmod(0o755)
        jqpath = {"PATH": f"{jqdir}:{env.fakebin}:{env.sysbin}"}

        def jqcfg(extra_tools=None):
            c = {"test_command": ["sh", "-c", "rcg-jq-zz9"], "coverage_report": "cov/lcov.info"}
            if extra_tools is not None:
                c["extra_tools"] = extra_tools
            return {".gitignore": "cov/\n", ".conductor/rc-gate.json": json.dumps(c)}

        expect_refused(env, "a script that calls jq, not declared in extra_tools", make_project(
            env, "jqundeclared", tests=False, extra=jqcfg()), "tests", "'rcg-jq-zz9' was not found", jqpath)
        rc, res = gate(env, make_project(env, "jqundeclared2", tests=False, extra=jqcfg()), jqpath)
        rec("the refusal for an undeclared tool points to extra_tools",
            "extra_tools" in " ".join(m.get("detail", "") for m in res.get("missing", [])), f"{res.get('missing')}")
        rc, res = gate(env, make_project(env, "jqdeclared", tests=False, extra=jqcfg(["rcg-jq-zz9"])), jqpath)
        rec("jq declared in extra_tools is linked into the tests' PATH: tagged", rc == 0 and res.get("checks", {}).get(
            "install", {}).get("extra_tools", {}).get("rcg-jq-zz9") == str(jqdir / "rcg-jq-zz9"), f"rc={rc} {res.get('missing')}")
        expect_refused(env, "an extra_tools entry with a slash", make_project(
            env, "jqslash", tests=False, extra=jqcfg(["bin/rcg-jq-zz9"])), "config", "extra_tools must be", jqpath,
            also=("tests", "hardening_findings"))  # of a refused file the gate reads nothing, no_scan neither
        jqvenv = env.base / "jq-active-venv"
        (jqvenv / "bin").mkdir(parents=True)
        (jqvenv / "pyvenv.cfg").write_text("home = /usr/bin\n")
        (jqvenv / "bin" / "rcg-jq-zz9").write_text((jqdir / "rcg-jq-zz9").read_text())
        (jqvenv / "bin" / "rcg-jq-zz9").chmod(0o755)
        expect_refused(env, "an extra_tools entry found only inside the activated virtualenv", make_project(
            env, "jqvenvonly", tests=False, extra=jqcfg(["rcg-jq-zz9"])), "tests", "rcg-jq-zz9 was found only at",
            {"VIRTUAL_ENV": str(jqvenv), "PATH": f"{jqvenv}/bin:{env.fakebin}:{env.sysbin}"})
        # A tool reached through a link in a plain directory whose target is inside a virtualenv that is not
        # activated (pipx's ~/.local/bin/x -> ~/.local/pipx/venvs/x/bin/x) is never put on the tests' PATH, as a
        # script's tool or as the test_command itself; a link to a plain file still works.
        pxvenv = env.base / "pipx" / "venvs" / "rcg-px"
        (pxvenv / "bin").mkdir(parents=True)
        (pxvenv / "pyvenv.cfg").write_text("home = /usr/bin\n")
        (pxvenv / "bin" / "rcg-px").write_text((jqdir / "rcg-jq-zz9").read_text())
        (pxvenv / "bin" / "rcg-px").chmod(0o755)
        localbin = env.base / "localbin"
        localbin.mkdir()
        (localbin / "rcg-px").symlink_to(pxvenv / "bin" / "rcg-px")
        (localbin / "rcg-lnk").symlink_to(jqdir / "rcg-jq-zz9")
        lpath = {"PATH": f"{localbin}:{env.fakebin}:{env.sysbin}"}

        def pxcfg(cmd, tools):
            return {".gitignore": "cov/\n", ".conductor/rc-gate.json": json.dumps(
                {"test_command": cmd, "coverage_report": "cov/lcov.info", "extra_tools": tools})}

        expect_refused(env, "an extra_tools entry linked into a virtualenv that is not activated (pipx layout)",
                       make_project(env, "pxlink", tests=False, extra=pxcfg(["sh", "-c", "rcg-px"], ["rcg-px"])),
                       "tests", "rcg-px was found only at", lpath)
        expect_refused(env, "the same pipx-style tool as the test_command, declared in extra_tools", make_project(
            env, "pxargv0", tests=False, extra=pxcfg(["rcg-px"], ["rcg-px"])), "tests", "rcg-px was found only at",
            lpath)
        rc, res = gate(env, make_project(env, "plainlink", tests=False, extra=pxcfg(["sh", "-c", "rcg-lnk"],
                                                                                     ["rcg-lnk"])), lpath)
        rec("control: a tool linked to a plain file outside any environment is linked onto the tests' PATH: tagged",
            rc == 0, f"rc={rc} {res.get('missing')}")
        # The gate's own scanner may live in a virtualenv (Homebrew's Python formulae, pipx): it runs, but is not
        # on the tests' PATH.
        brew = env.base / "brew"
        (brew / "Cellar" / "semgrep" / "libexec" / "bin").mkdir(parents=True)
        (brew / "Cellar" / "semgrep" / "libexec" / "pyvenv.cfg").write_text("home = /usr/bin\n")
        cellar_semgrep = brew / "Cellar" / "semgrep" / "libexec" / "bin" / "semgrep"
        cellar_semgrep.write_text((env.fakebin / "semgrep").read_text())
        cellar_semgrep.chmod(0o755)
        (brew / "bin").mkdir()
        (brew / "bin" / "semgrep").symlink_to(cellar_semgrep)
        nosg = env.base / "fakes-no-semgrep"
        nosg.mkdir()
        for tool in os.listdir(env.fakebin):
            if tool != "semgrep":
                (nosg / tool).symlink_to(env.fakebin / tool)
        probe = {".gitignore": "cov/\n", ".conductor/rc-gate.json": json.dumps({
            "test_command": ["sh", "-c", "if command -v semgrep; then exit 3; fi; rcg-lnk"],
            "coverage_report": "cov/lcov.info", "extra_tools": ["rcg-lnk"]})}
        rc, res = gate(env, make_project(env, "brewscanner", tests=False, extra=probe),
                       {"PATH": f"{brew}/bin:{localbin}:{nosg}:{env.sysbin}"})
        covered = res.get("checks", {}).get("scans", {}).get("covered", {})
        rec("a scanner whose real path is inside a virtualenv (Homebrew layout) still runs, and is not on the tests' "
            "PATH: tagged", rc == 0 and covered.get("sast") == "semgrep", f"rc={rc} {res.get('missing')} {covered}")
        # A node_modules in a directory above the gate's fresh checkout reaches node and npm scripts: refused.
        # Here and below, XDG_CACHE_HOME is under the same directory, so the private checkout directory has the
        # file above it too and the gate cannot move there (#29).
        for label, setup in (("a node_modules package", "pkg"), ("a node_modules/.bin/python3 wrapper", "bin")):
            top = env.base / f"tn-{setup}"
            (top / "tmp").mkdir(parents=True)
            if setup == "pkg":
                (top / "node_modules" / "rcg-anc-zz9").mkdir(parents=True)
                (top / "node_modules" / "rcg-anc-zz9" / "index.js").write_text("module.exports = true;\n")
            else:
                (top / "node_modules" / ".bin").mkdir(parents=True)
                (top / "node_modules" / ".bin" / "python3").write_text("#!/bin/sh\nexec /usr/bin/env python3 \"$@\"\n")
                (top / "node_modules" / ".bin" / "python3").chmod(0o755)
            expect_refused(env, f"{label} in a directory above the checkout (TMPDIR below it)", make_project(
                env, f"tn{setup}"), "tests", str((top / "node_modules").resolve()), {"TMPDIR": str(top / "tmp"),
                "XDG_CACHE_HOME": str(top / "cache")})
        # A file node reads from a parent directory, above the checkout: refused, naming it, for every project
        # (node is on every project's PATH). Package-manager config there refuses only a project whose package
        # manager reads it (#28; the per-manager cases are with the Node tests below): neither a Python-only
        # project, which runs none, nor one with only a package.json, which runs npm (no parent config).
        npm_pkg = {"package.json": json.dumps({"name": "anc", "version": "0.1.0", "private": True})}
        for name in ("package.json", "pnpm-workspace.yaml", ".npmrc", ".yarnrc", ".yarnrc.yml", ".pnp.cjs"):
            top = env.base / f"anc-{name.strip('.').replace('.', '-')}"
            (top / "tmp").mkdir(parents=True)
            (top / name).write_text("{}\n" if name == "package.json" else "\n")
            stem = name.strip('.').replace('.', '')
            if name in ("package.json", ".pnp.cjs"):
                expect_refused(env, f"a {name} in a directory above the checkout of a project with a package.json "
                               "(TMPDIR below it)", make_project(env, f"anc{stem}", extra=npm_pkg), "tests",
                               str((top / name).resolve()),
                               {"TMPDIR": str(top / "tmp"), "XDG_CACHE_HOME": str(top / "cache")})
                expect_refused(env, f"a {name} in a directory above the checkout of a Python-only project (TMPDIR "
                               "below it): node reads it", make_project(env, f"ancpy{stem}"), "tests",
                               str((top / name).resolve()), {"TMPDIR": str(top / "tmp"),
                               "XDG_CACHE_HOME": str(top / "cache")})
            else:
                for kind, stem2, extra_p in (("an npm project (only a package.json)", f"anc{stem}", npm_pkg),
                                             ("a Python-only project", f"ancpy{stem}", None)):
                    rc, res = gate(env, make_project(env, stem2, extra=extra_p), {"TMPDIR": str(top / "tmp"),
                                                                                 "XDG_CACHE_HOME": str(top / "cache")})
                    rec(f"a {name} in a directory above the checkout of {kind} (TMPDIR below it): no package "
                        "manager it runs reads it, tagged", rc == 0, f"rc={rc} {res.get('missing')}")
        # A Python-only project whose test_command runs yarn, which reads every parent's .npmrc: refused.
        yarn_cfg = {".gitignore": "cov/\n", ".conductor/rc-gate.json": json.dumps({
            "test_command": ["sh", "-c", "yarn vitest run"], "coverage_report": "cov/lcov.info"})}
        expect_refused(env, "a .npmrc above the checkout of a Python project whose test_command runs yarn",
                       make_project(env, "ancpyyarn", extra=yarn_cfg), "tests",
                       str((env.base / "anc-npmrc" / ".npmrc").resolve()),
                       {"TMPDIR": str(env.base / "anc-npmrc" / "tmp"),
                        "XDG_CACHE_HOME": str(env.base / "anc-npmrc" / "cache")})
        # A test that creates one of them above the checkout: refused after the test run.
        mkanc = ("import os\n\n\ndef test_mkanc():\n    os.makedirs(os.path.join(os.path.dirname(__file__), '..', "
                 "'..', 'node_modules', 'rcg-anc-zz9'))\n")
        expect_refused(env, "a test that creates a node_modules above the checkout", make_project(
            env, "mkanc", extra={"tests/test_mkanc.py": mkanc}), "clean_tree", "created")
        # The checkout's files get the modes a git checkout gives them (0o777/0o666 less the umask), and a source
        # archive the build makes from them records those modes.
        modes = {".gitignore": "cov/\ndist/\n", "run.sh": "#!/bin/sh\necho ok\n", "data.txt": "data\n",
                 "check.py": (
                     "import os, sys\nm = {p: oct(os.stat(p).st_mode & 0o777) for p in ('run.sh', 'data.txt')}\n"
                     "os.makedirs('cov', exist_ok=True)\nopen('cov/lcov.info', 'w').write("
                     "'TN:\\nSF:app.py\\nLF:4\\nLH:4\\nend_of_record\\n')\n"
                     "if m != {'run.sh': '0o755', 'data.txt': '0o644'}:\n    print('modes', m)\n    sys.exit(1)\n"
                     "print('1 passed in 0.01s')\n"),
                 ".conductor/rc-gate.json": json.dumps({
                     "test_command": ["python3", "check.py"], "coverage_report": "cov/lcov.info",
                     "build_command": ["python3", "-c", "import os, tarfile; os.makedirs('dist', exist_ok=True); "
                                       "t = tarfile.open('dist/src.tar.gz', 'w:gz'); t.add('run.sh'); "
                                       "t.add('data.txt'); t.close()"],
                     "artifacts": ["dist/src.tar.gz"]})}
        p = make_project(env, "modes", tests=False, extra=modes)
        (p / "run.sh").chmod(0o755)
        git(env, p, "add", "run.sh")
        git(env, p, "commit", "-qm", "run.sh is executable")
        old_umask = os.umask(0o022)
        try:
            rc, res = gate(env, p)
        finally:
            os.umask(old_umask)
        import tarfile
        art = p / ".conductor" / "rc" / "v1.2.3-rc.1" / "artifacts" / "src.tar.gz"
        arch = {}
        if art.is_file():
            with tarfile.open(art) as tf:
                arch = {m.name: oct(m.mode & 0o777) for m in tf.getmembers()}
        rec("under umask 022 a committed 100755 file is 0o755 and a 100644 file 0o644 in the checkout, and the "
            "build's source archive records them: tagged", rc == 0 and arch == {"run.sh": "0o755", "data.txt": "0o644"},
            f"rc={rc} {res.get('missing')} archive={arch}")
        expect_refused(env, "an extra_tools name starting with '-'", make_project(
            env, "jqdash", tests=False, extra=jqcfg(["-rf"])), "config", "extra_tools must be", jqpath,
            also=("tests", "hardening_findings"))  # of a refused file the gate reads nothing, no_scan neither
        # A virtualenv on PATH but not activated (no VIRTUAL_ENV): its executables are refused as a test_command.
        shg = {**bare, ".conductor/rc-gate.json": json.dumps({
            "test_command": [f"{opv}/bin/pytest", "-q", "-p", "no:cacheprovider"], "coverage_report": "cov/lcov.info"})}
        expect_refused(env, "a test_command in a virtualenv that is on PATH but not activated", make_project(
            env, "pathonlyvenv", tests=False, extra=shg), "tests", "resolves to",
            {"PATH": f"{opv}/bin:{env.fakebin}:{env.sysbin}", **depok_t})
        # A tool (uv) in an environment directory is never picked: the next one on PATH is, or the gate refuses.
        opuv = env.base / "operator-tool-venv"
        (opuv / "bin").mkdir(parents=True)
        (opuv / "pyvenv.cfg").write_text("home = /usr/bin\n")
        (opuv / "bin" / "uv").write_text("#!/bin/sh\necho 'operator uv used' >&2\nexit 7\n")
        (opuv / "bin" / "uv").chmod(0o755)
        rc, res = gate(env, make_project(env, "tooluvskip"), {"PATH": f"{opuv}/bin:{env.fakebin}:{env.sysbin}"})
        rec("uv in a virtualenv directory first on PATH is skipped for the next uv on PATH: tagged", rc == 0,
            f"rc={rc} {res.get('missing')}")
        onlybin = env.base / "only-tools"
        onlybin.mkdir()
        for tool in os.listdir(env.fakebin):
            if tool != "uv":
                (onlybin / tool).symlink_to(env.fakebin / tool)
        rc, res = gate(env, make_project(env, "tooluvonly"), {"PATH": f"{opuv}/bin:{onlybin}:{env.sysbin}"})
        detail = " ".join(m.get("detail", "") for m in res.get("missing", []) if m.get("item") == "tests")
        rec("uv found only in a virtualenv directory: refused under tests, naming where it was found",
            rc == 1 and "uv was found only at" in detail and str(opuv) in detail, f"rc={rc} {res.get('missing')}")
        # The gate run by a conda environment's python (a full installation: a virtualenv made from it with
        # --system-site-packages would inherit its site-packages) is refused; the same interpreter without
        # conda-meta, with $CONDA_PREFIX naming another directory, is not.
        fconda = env.base / "fake-conda-env"
        subprocess.run([sys.executable, "-m", "venv", "--system-site-packages", "--without-pip", str(fconda)],
                       check=True, env=env.environ())
        (fconda / "conda-meta").mkdir()
        depok = {"FAKE_UV_FILES": json.dumps({"depmod.py": "def ok():\n    return True\n"})}
        p = make_project(env, "condaenv", tests=False, extra=bare)
        rc, res = gate(env, p, depok, python=str(fconda / "bin" / "python"))
        detail = " ".join(m.get("detail", "") for m in res.get("missing", []))
        rec("the gate run by a conda environment's python (conda-meta in its prefix): refused under tests, naming "
            "conda deactivate", rc == 1 and [m.get("item") for m in res.get("missing", [])] == ["tests"]
            and "conda deactivate" in detail and not tags(env, p), f"rc={rc} {res.get('missing')}")
        (fconda / "conda-meta").rmdir()
        rc, res = gate(env, p, {**depok, "CONDA_PREFIX": str(fconda)}, python=str(fconda / "bin" / "python"))
        rec("the gate run by the python of the prefix $CONDA_PREFIX names (no conda-meta): refused",
            rc == 1 and "conda deactivate" in " ".join(m.get("detail", "") for m in res.get("missing", [])),
            f"rc={rc} {res.get('missing')}")
        rc, res = gate(env, p, {**depok, "CONDA_PREFIX": str(env.base / "elsewhere")}, python=str(fconda / "bin" / "python"))
        rec("control: the same interpreter without conda-meta, $CONDA_PREFIX naming another directory: tagged",
            rc == 0, f"rc={rc} {res.get('missing')}")
        # A file the test run leaves in the checkout, not in the commit and not ignored, is refused; one its
        # .gitignore ignores is not.
        expect_refused(env, "a test run that leaves an untracked file in the checkout", make_project(
            env, "untrackedout", extra={".conductor/rc-gate.json": json.dumps({
                "test_command": ["python3", "-c", write_cov + "open('planted.py', 'w').write('x = 1\\n'); "
                                 "print('1 passed in 0.01s')"],
                "coverage_report": "cov/lcov.info"})}), "clean_tree", "planted.py")
        p = make_project(env, "ignoredout", extra={".gitignore": "out/\n", ".conductor/rc-gate.json": json.dumps({
            "test_command": ["python3", "-c", write_cov + "import os; os.makedirs('out', exist_ok=True); "
                             "open('out/report.txt', 'w').write('ok\\n'); print('1 passed in 0.01s')"],
            "coverage_report": "cov/lcov.info"})})
        rc, res = gate(env, p)
        rec("a test run that writes only into a directory the commit's .gitignore ignores is tagged", rc == 0,
            f"rc={rc} missing={res.get('missing')}")
        # The local scanners run with the gate's own settings, so committed suppressions hide nothing.
        argv_log = env.base / "argv.jsonl"
        p = make_project(env, "suppressions", extra={".semgrepignore": "app.py\n", ".trivyignore": "CVE-2026-0001\n",
                                                     "lib.py": "x = eval('1')  # nosemgrep\n"})
        rc, res = gate(env, p, {"FAKE_ARGV_LOG": str(argv_log)})
        calls = {c["tool"]: c for c in (json.loads(line) for line in argv_log.read_text().splitlines())} \
            if argv_log.is_file() else {}
        sg, gl, tv = (calls.get(t, {}) for t in ("semgrep", "gitleaks", "trivy"))

        def flag_file(c: dict, flag: str) -> str | None:
            a = c.get("argv", [])
            return a[a.index(flag) + 1] if flag in a else None

        rec("semgrep runs with --disable-nosem, --x-ignore-semgrepignore-files and --max-target-bytes=0",
            {"--disable-nosem", "--x-ignore-semgrepignore-files", "--max-target-bytes=0"} <= set(sg.get("argv", [])),
            f"{sg}")
        rec("gitleaks runs with the gate's config, --ignore-gitleaks-allow and no .gitleaksignore, from an empty "
            "directory against the repository's history",
            "--ignore-gitleaks-allow" in gl.get("argv", [])
            and "id = \"generic-api-key\"" in gl.get("files", {}).get("--config", "")
            and "[allowlist]" not in gl.get("files", {}).get("--config", "x[allowlist]")
            and gl.get("cwd", "").endswith("gitleaks-source") and gl.get("git_dir") is not None
            and flag_file(gl, "--gitleaks-ignore-path") == gl.get("cwd"), f"{gl}")
        rec("trivy runs with an empty config and an empty ignore file of the gate's own",
            tv.get("files") == {"--config": "", "--ignorefile": ""}
            and not (flag_file(tv, "--config") or str(p)).startswith(str(p)), f"{tv}")
        found = res.get("checks", {}).get("suppressions", {}).get("found", {})
        rec("the committed suppressions are listed as not honoured (a note and checks.suppressions)",
            rc == 0 and found == {"sast": ["suppression:.semgrepignore", "suppression:lib.py:1"],
                                  "dependencies": ["suppression:.trivyignore"]}
            and any("not honoured" in n for n in res.get("notes", [])), f"rc={rc} found={found} {res.get('missing')}")
        # The real scanners, when installed: their committed suppressions do not hide a finding.
        real_gitleaks, real_semgrep = shutil.which("gitleaks"), shutil.which("semgrep")
        token = "ghp_" + "Ab3dEf6hIj9kLm2nOp5qRs8tUv1wXy4zAb7c"
        if real_gitleaks:
            for label, name, extra in (
                    ("an inline gitleaks:allow", "glallow", {"cfg.py": f'VALUE = "{token}"  # gitleaks:allow\n'}),
                    ("a committed .gitleaks.toml allowlisting every path", "gltoml",
                     {"cfg.py": f'VALUE = "{token}"\n', ".gitleaks.toml": "[allowlist]\npaths = ['.*']\n"})):
                env.fakes("semgrep", "trivy", "bpc")
                (env.fakebin / "gitleaks").symlink_to(real_gitleaks)
                expect_refused(env, f"real gitleaks: a GitHub token behind {label}", make_project(env, name, extra=extra),
                               "secret_findings", "sarif:gitleaks:github-pat@cfg.py:1")
            env.fakes("semgrep", "trivy", "bpc")
            (env.fakebin / "gitleaks").symlink_to(real_gitleaks)
            p = make_project(env, "glignore", extra={"cfg.py": f'VALUE = "{token}"\n'})
            first = git(env, p, "rev-parse", "HEAD").strip()
            (p / ".gitleaksignore").write_text(f"{first}:cfg.py:github-pat:1\n")
            git(env, p, "add", ".gitleaksignore")
            git(env, p, "commit", "-qm", "ignore it")
            expect_refused(env, "real gitleaks: a GitHub token listed in a committed .gitleaksignore", p,
                           "secret_findings", "sarif:gitleaks:github-pat@cfg.py:1")
            p = make_project(env, "glbuiltin", extra={"package-lock.json": f'{{"t": "{token}"}}\n',
                                                      "node_modules/x/index.js": f'var t = "{token}";\n',
                                                      "config/deploy.gitleaks.toml": f't = "{token}"\n',
                                                      "x/@octokit/auth-token/README.md": f't = "{token}"\n'})
            rc, res = gate(env, p)
            detail = json.dumps(res.get("missing"))
            rec("real gitleaks: a token in package-lock.json, tracked node_modules/ and *.gitleaks.toml (gitleaks' "
                "built-in allowlist) is found", rc == 1 and all(f in detail for f in (
                    "@package-lock.json:", "@node_modules/x/index.js:", "@config/deploy.gitleaks.toml:",
                    "@x/@octokit/auth-token/README.md:")),
                f"rc={rc} missing={res.get('missing')}")
            rc, res = gate(env, make_project(env, "glhealthy"))
            rec("real gitleaks: a project without a secret is tagged", rc == 0, f"rc={rc} missing={res.get('missing')}")
            for key, value in {"log.showRoot": "false", "core.bigFileThreshold": "1", "color.ui": "always",
                               "diff.orderFile": "/nonexistent", "info/attributes": "* -diff"}.items():
                p = make_project(env, "gl" + key.replace(".", "").replace("/", ""), extra={"cfg.py": f'VALUE = "{token}"\n'})
                if key == "info/attributes":
                    (p / ".git" / "info").mkdir(exist_ok=True)
                    (p / ".git" / "info" / "attributes").write_text(value + "\n")
                else:
                    git(env, p, "config", key, value)
                expect_refused(env, f"real gitleaks: a GitHub token with {key} {value} in the local .git", p,
                               "secret_findings", "sarif:gitleaks:github-pat@cfg.py:1")
        else:
            print("SKIP: real gitleaks is not installed; its suppression flags were not exercised")
        if real_semgrep:
            rule = env.base / "crit-rule.yaml"
            rule.write_text("rules:\n  - id: crit-eval\n    pattern: eval(...)\n    message: eval of input\n"
                            "    languages: [python]\n    severity: CRITICAL\n")
            env.fakes("gitleaks", "trivy", "bpc")
            (env.fakebin / "semgrep").symlink_to(real_semgrep)
            expect_refused(env, "real semgrep: a CRITICAL finding behind .semgrepignore and nosemgrep",
                           make_project(env, "sgsuppressed", extra={".semgrepignore": "bad.py\n",
                                                                    "bad.py": "x = eval(input())  # nosemgrep\n"}),
                           "critical_findings", "crit-eval@bad.py:1", {"CONDUCTOR_RC_SEMGREP_CONFIG": str(rule),
                                                                       # semgrep runs uname and security (macOS)
                                                                       "PATH": f"{env.fakebin}:{env.sysbin}:/usr/bin:/bin"})
            expect_refused(env, "real semgrep: a CRITICAL finding in a file over 1 MB",
                           make_project(env, "sgbig", extra={"big.py": "x = 1\n" * 200000 + "y = eval(input())\n"}),
                           "critical_findings", "crit-eval@big.py:200001", {
                               "CONDUCTOR_RC_SEMGREP_CONFIG": str(rule), "PATH": f"{env.fakebin}:{env.sysbin}:/usr/bin:/bin"})
        else:
            print("SKIP: real semgrep is not installed; its suppression flags were not exercised")
        # Node: the dependencies are installed fresh into the checkout by the package manager of the committed
        # lockfile; the operator's node_modules is never used.
        env.fakes(*ALL_FAKES, "npm")

        def node_ws(name: str, files: dict[str, str], pkg: dict | None = None) -> Path:
            pkg = pkg or {"name": "web", "version": "0.4.0", "private": True, "workspaces": ["packages/*"],
                          "scripts": {"test": "vitest run --coverage"}}
            n = make_project(env, name, api=False, api_doc=False, tests=False,
                             extra={"package.json": json.dumps(pkg), ".gitignore": "node_modules/\ndist/\n", **files})
            (n / "pyproject.toml").unlink()
            git(env, n, "rm", "-q", "--cached", "pyproject.toml", "uv.lock")
            (n / "uv.lock").unlink()
            git(env, n, "commit", "-qm", "node only")
            return n

        n = node_ws("nodews", {"package-lock.json": "{}\n",
                               "packages/lib/package.json": '{"name": "lib", "main": "dist/index.js"}',
                               "packages/lib/src/index.js": "exports.ok = () => false;\n"})
        (n / "node_modules").mkdir()
        (n / "node_modules" / "lib").symlink_to("../packages/lib", target_is_directory=True)
        (n / "packages" / "lib" / "dist").mkdir()
        (n / "packages" / "lib" / "dist" / "index.js").write_text("exports.ok = () => true;\n")
        expect_refused(env, "an npm workspace whose ignored dist/ (a stale build) is only in the working tree: npm ci "
                       "links the checkout's package", n, "tests", "npm test failed",
                       {"FAKE_NPM_NEEDS": "node_modules/lib/dist/index.js",
                        "FAKE_PM_LINKS": json.dumps({"node_modules/lib": "../packages/lib"})})
        n = node_ws("nodelive", {}, {"name": "web", "version": "0.4.0", "scripts": {"test": "vitest run"}})
        (n / "node_modules" / "x").mkdir(parents=True)
        (n / "node_modules" / "x" / "index.js").write_text("module.exports = 1;\n")
        expect_refused(env, "a module only in the operator's node_modules is not there for the tests", n, "tests",
                       "npm test failed", {"FAKE_NPM_NEEDS": "node_modules/x/index.js"})
        deps = {"name": "web", "version": "0.4.0", "scripts": {"test": "vitest run --coverage"},
                "devDependencies": {"vitest": "1.6.0"}}
        expect_refused(env, "a package.json with dependencies and no lockfile", node_ws("nodenolock", {}, deps),
                       "tests", "commit package-lock.json")
        expect_refused(env, "an npm ci that fails", node_ws("nodecifail", {"package-lock.json": "{}\n"}, deps), "tests",
                       "E404", {"FAKE_PM_INSTALL_FAIL": "1"})
        expect_refused(env, "two lockfiles and no packageManager", node_ws(
            "nodetwolocks", {"package-lock.json": "{}\n", "yarn.lock": "\n"}, deps), "tests", "more than one")
        for manager, lock, version, command in (
                ("npm", "package-lock.json", None, ["ci", "--no-audit", "--no-fund"]),
                ("pnpm", "pnpm-lock.yaml", None, ["install", "--frozen-lockfile"]),
                ("yarn", "yarn.lock", "4.5.0", ["install", "--immutable"]),
                ("yarn", "yarn.lock", "1.22.22", ["install", "--frozen-lockfile", "--non-interactive"])):
            env.fakes(*ALL_FAKES, manager)
            install_log.unlink(missing_ok=True)
            n = node_ws(f"node{manager}{version or ''}".replace(".", ""), {lock: "\n"}, deps)
            # Yarn 1 always writes node_modules/.yarn-integrity, with no dependencies too.
            rc, res = gate(env, n, {"FAKE_INSTALL_LOG": str(install_log), "CONDUCTOR_RC_CACHE_DIR": str(cache),
                                    **({"FAKE_YARN_VERSION": version} if version else {}),
                                    **({"FAKE_PM_FILES": json.dumps({"node_modules/.yarn-integrity": json.dumps(
                                        {"lockfileEntries": {}})})} if version == "1.22.22" else {})})
            calls = [json.loads(line) for line in install_log.read_text().splitlines()] if install_log.is_file() else []
            inst = [c for c in calls if c["argv"][:1] in (["ci"], ["install"])]
            suites = res.get("checks", {}).get("tests", [])
            want_cache = {"npm": ("npm_config_cache", "npm"), "pnpm": ("npm_config_store_dir", "pnpm-store"),
                          "yarn": ("YARN_CACHE_FOLDER", "yarn")}[manager]
            rec(f"{lock}{' (yarn ' + version + ')' if version else ''}: {manager} {' '.join(command)} in the checkout "
                f"with the gate's cache, then {manager} test: tagged",
                rc == 0 and len(inst) == 1 and inst[0]["argv"] == command and inst[0]["cwd"].endswith("/src")
                and inst[0]["env"].get(want_cache[0]) == str((cache / want_cache[1]).resolve())
                and suites and suites[0].get("runner") == f"{manager} test",
                f"rc={rc} {res.get('missing')} {calls} {suites}")
        # Yarn 1's --frozen-lockfile does not check a workspace's package.json against yarn.lock: what it
        # installed is checked against the lock's entries.
        env.fakes(*ALL_FAKES, "yarn")
        ylock = ('# yarn lockfile v1\n\n\nms@2.1.2:\n  version "2.1.2"\n  resolved "https://registry.example/ms"\n'
                 '\n"@s/p@^1.0.0", "@s/p@^1.1.0":\n  version "1.1.0"\n')
        same = json.dumps({"lockfileEntries": {"ms@2.1.2": "https://registry.example/ms"}})
        moved = json.dumps({"lockfileEntries": {"ms@2.1.2": "https://registry.example/ms",
                                                "ms@https://other.example/ms.tgz": "https://other.example/ms.tgz#a1"}})
        for label, ms, integrity, needle in (
                ("installs a version yarn.lock does not pin (workspace drift)", "2.1.3", same,
                 "ms@2.1.3 (packages/lib/node_modules/ms)"),
                ("installs only versions and sources yarn.lock pins", "2.1.2", same, None),
                ("installs the same name@version from a source yarn.lock does not name (workspace repointed)",
                 "2.1.2", moved, "ms@https://other.example/ms.tgz -> https://other.example/ms.tgz#a1"),
                ("writes no .yarn-integrity, so its sources cannot be checked", "2.1.2", None, "yarn-integrity")):
            n = node_ws(f"yarn1{ms.replace('.', '')}{len(integrity or '')}", {"yarn.lock": ylock}, deps)
            files = {"packages/lib/node_modules/ms/package.json": json.dumps({"name": "ms", "version": ms}),
                     "node_modules/@s/p/package.json": json.dumps({"name": "@s/p", "version": "1.1.0"}),
                     "node_modules/@s/p/lib/package.json": json.dumps({"type": "module"})}
            if integrity:
                files["node_modules/.yarn-integrity"] = integrity
            extra_y = {"FAKE_YARN_VERSION": "1.22.22", "FAKE_PM_FILES": json.dumps(files)}
            if needle is None:
                rc, res = gate(env, n, extra_y)
                rec(f"yarn 1 {label}: tagged", rc == 0, f"rc={rc} {res.get('missing')}")
            else:
                expect_refused(env, f"yarn 1 {label}", n, "tests", needle, extra_y)
        # A file: or link: entry has no resolved line in yarn.lock and "" in .yarn-integrity: it matches by its
        # pattern; a pattern the lock does not name still refuses.
        flock = ('# yarn lockfile v1\n\n\n"dep@file:libs/dep":\n  version "1.0.0"\n\n"lk@link:libs/lk":\n'
                 '  version "0.0.0"\n  uid ""\n')
        for label, entries, needle in (
                ("installs file: and link: dependencies as yarn.lock names them", {
                    "dep@file:libs/dep": "", "lk@link:libs/lk": ""}, None),
                ("installs a file: dependency from a path yarn.lock does not name (repointed)", {
                    "dep@file:libs/other": "", "lk@link:libs/lk": ""}, "dep@file:libs/other ->")):
            n = node_ws(f"yarn1file{len(needle or '')}", {"yarn.lock": flock}, deps)
            files = {"node_modules/dep/package.json": json.dumps({"name": "dep", "version": "1.0.0"}),
                     "node_modules/.yarn-integrity": json.dumps({"lockfileEntries": entries})}
            extra_y = {"FAKE_YARN_VERSION": "1.22.22", "FAKE_PM_FILES": json.dumps(files)}
            if needle is None:
                rc, res = gate(env, n, extra_y)
                rec(f"yarn 1 {label}: tagged", rc == 0, f"rc={rc} {res.get('missing')}")
            else:
                expect_refused(env, f"yarn 1 {label}", n, "tests", needle, extra_y)
        expect_refused(env, "yarn 1 writes no node_modules in the checkout (it installed somewhere else)", node_ws(
            "yarn1nonm", {"yarn.lock": flock}, deps), "tests", "in the checkout",
            {"FAKE_YARN_VERSION": "1.22.22", "FAKE_PM_FILES": "{}"})
        # An install that creates a file above the checkout: refused after the install.
        env.fakes(*ALL_FAKES, "npm")
        expect_refused(env, "an install that creates a node_modules above the checkout", node_ws(
            "npmmkanc", {"package-lock.json": "{}\n"}, deps), "tests", "the dependency install created",
            {"FAKE_PM_FILES": json.dumps({"../node_modules/rcg-anc-zz9/index.js": "module.exports = true;\n"})})
        # An ancestor workspace root (package.json with workspaces above the checkout) refuses for every package
        # manager, before any install.
        wsroot = env.base / "ws-root"
        (wsroot / "tmp").mkdir(parents=True)
        (wsroot / "tmp" / "package.json").write_text(json.dumps({"private": True, "workspaces": ["*/src"]}))
        for manager, lock in (("npm", "package-lock.json"), ("pnpm", "pnpm-lock.yaml"), ("yarn", "yarn.lock")):
            env.fakes(*ALL_FAKES, manager)
            install_log.unlink(missing_ok=True)
            expect_refused(env, f"{manager}: a workspace root package.json above the checkout", node_ws(
                f"wsroot{manager}", {lock: "\n"}, deps), "tests", str((wsroot / "tmp" / "package.json").resolve()),
                {"TMPDIR": str(wsroot / "tmp"), "XDG_CACHE_HOME": str(wsroot / "tmp" / "cache"),
                 "FAKE_INSTALL_LOG": str(install_log), "FAKE_YARN_VERSION": "1.22.22"})
            rec(f"{manager}: with a workspace root above the checkout, the package manager is never started",
                not install_log.is_file(), install_log.read_text() if install_log.is_file() else "")
        # Package-manager config above the checkout refuses only a project whose package manager reads it from a
        # parent directory: npm and pnpm read no parent .npmrc; pnpm takes a parent pnpm-workspace.yaml as its
        # workspace root; Yarn (1 or 2+, decided only when it starts) reads .npmrc, .yarnrc and .yarnrc.yml from
        # every parent. A manager the gate cannot tell (corepack, bun, an unreadable package.json), or another one
        # named besides the lockfile's, adds its files. XDG_CACHE_HOME is under the same directory, so the private
        # directory cannot hide a wrong refusal, and a tagged run must stay in TMPDIR (checkout_parent uses the
        # same rules).
        pm_body = {".npmrc": "registry=http://127.0.0.1:9/\n", ".yarnrc": 'registry "http://127.0.0.1:9/"\n',
                   ".yarnrc.yml": 'npmRegistryServer: "http://127.0.0.1:9/"\n',
                   "pnpm-workspace.yaml": "packages:\n  - '*'\n"}
        yarn_cfg = {".conductor/rc-gate.json": json.dumps({"test_command": ["yarn", "test"]})}
        bun_cfg = {".conductor/rc-gate.json": json.dumps({"test_command": ["bun", "test"]})}
        for i, (label, manager, files, pkg, ancestor, refused, version) in enumerate((
                ("npm (package-lock.json)", "npm", {"package-lock.json": "{}\n"}, deps, ".npmrc", False, None),
                ("pnpm (pnpm-lock.yaml)", "pnpm", {"pnpm-lock.yaml": "\n"}, deps, ".npmrc", False, None),
                ("pnpm (pnpm-lock.yaml)", "pnpm", {"pnpm-lock.yaml": "\n"}, deps, ".yarnrc.yml", False, None),
                ("Yarn 1 (yarn.lock)", "yarn", {"yarn.lock": "\n"}, deps, ".npmrc", True, "1.22.22"),
                ("Yarn 1 (yarn.lock)", "yarn", {"yarn.lock": "\n"}, deps, ".yarnrc", True, "1.22.22"),
                ("Yarn 4 (yarn.lock)", "yarn", {"yarn.lock": "\n"}, deps, ".yarnrc.yml", True, "4.5.0"),
                ("Yarn 4 (yarn.lock)", "yarn", {"yarn.lock": "\n"}, deps, ".npmrc", True, "4.5.0"),
                ("pnpm (pnpm-lock.yaml)", "pnpm", {"pnpm-lock.yaml": "\n"}, deps, "pnpm-workspace.yaml", True, None),
                ("npm (package-lock.json) whose test_command runs yarn", "npm",
                 {"package-lock.json": "{}\n", **yarn_cfg}, deps, ".npmrc", True, None),
                ("npm (package-lock.json) whose test script runs yarn", "npm", {"package-lock.json": "{}\n"},
                 {**deps, "scripts": {"test": "yarn vitest run --coverage"}}, ".npmrc", True, None),
                ("npm (package-lock.json) with a yarn devDependency", "npm", {"package-lock.json": "{}\n"},
                 {**deps, "devDependencies": {"vitest": "1.6.0", "yarn": "1.22.22"}}, ".npmrc", True, None),
                ("a package.json whose packageManager is yarn, no lockfile", "yarn", {},
                 {"name": "web", "version": "0.4.0", "packageManager": "yarn@1.22.22"}, ".npmrc", True, "1.22.22"),
                ("npm (package-lock.json) whose package.json names packageManager bun", "npm",
                 {"package-lock.json": "{}\n"}, {**deps, "packageManager": "bun@1.1.0"}, "pnpm-workspace.yaml", True,
                 None),
                ("npm (package-lock.json) whose test_command runs bun", "npm", {"package-lock.json": "{}\n", **bun_cfg},
                 deps, ".yarnrc", True, None))):
            env.fakes(*ALL_FAKES, manager)
            install_log.unlink(missing_ok=True)
            top = env.base / f"pm{i}"
            (top / "tmp").mkdir(parents=True)
            (top / ancestor).write_text(pm_body[ancestor])
            extra_t = {"TMPDIR": str(top / "tmp"), "XDG_CACHE_HOME": str(top / "cache"),
                       "FAKE_INSTALL_LOG": str(install_log), **({"FAKE_YARN_VERSION": version} if version else {})}
            what = f"{label}: a parent {ancestor}"
            if refused:
                expect_refused(env, f"{what} can reach the run", node_ws(f"pmanc{i}", files, pkg), "tests",
                               str((top / ancestor).resolve()), extra_t)
                rec(f"{what}: the package manager is never started", not install_log.is_file(),
                    install_log.read_text() if install_log.is_file() else "")
                continue
            rc, res = gate(env, node_ws(f"pmanc{i}", files, pkg), extra_t)
            calls = [json.loads(line) for line in install_log.read_text().splitlines()] if install_log.is_file() else []
            cwd = calls[0]["cwd"] if calls else ""
            rec(f"{what} is not read: tagged, the checkout in TMPDIR", rc == 0 and cwd.startswith(
                str((top / "tmp").resolve()) + os.sep + "rc-gate-checkout-"), f"rc={rc} {res.get('missing')} cwd={cwd}")
        # The package.json is not a JSON object: which manager runs cannot be told, so all of them count.
        env.fakes(*ALL_FAKES, "npm")
        top = env.base / "pm-badpkg"
        (top / "tmp").mkdir(parents=True)
        (top / ".npmrc").write_text(pm_body[".npmrc"])
        n = node_ws("pmancbad", {"package-lock.json": "{}\n"})
        (n / "package.json").write_text("[1]\n")
        git(env, n, "commit", "-qam", "package.json not an object")
        rc, res = gate(env, n, {"TMPDIR": str(top / "tmp"), "XDG_CACHE_HOME": str(top / "cache")},
                       "--version", "0.4.0")  # such a package.json has no version
        detail = " ".join(m.get("detail", "") for m in res.get("missing", []) if m.get("item") == "tests")
        rec("a package.json that is not a JSON object: a parent .npmrc is refused, naming it", rc == 1
            and [m.get("item") for m in res.get("missing", [])] == ["tests"]
            and str((top / ".npmrc").resolve()) in detail and tags(env, n) == [], f"rc={rc} {res.get('missing')}")
        # A Yarn project with a .npmrc above the temporary directory only: the checkout moves to the private
        # directory, noted (checkout_parent applies the same per-manager rules as the refusal).
        env.fakes(*ALL_FAKES, "yarn")
        install_log.unlink(missing_ok=True)
        top = env.base / "pm-move"
        (top / "tmp").mkdir(parents=True)
        (top / ".npmrc").write_text(pm_body[".npmrc"])
        xdg_m = env.base / "pm-move-xdg"
        rc, res = gate(env, node_ws("pmancmove", {"yarn.lock": "\n"}, deps), {
            "TMPDIR": str(top / "tmp"), "XDG_CACHE_HOME": str(xdg_m), "FAKE_INSTALL_LOG": str(install_log),
            "FAKE_YARN_VERSION": "4.5.0"})
        calls = [json.loads(line) for line in install_log.read_text().splitlines()] if install_log.is_file() else []
        cwd = calls[0]["cwd"] if calls else ""
        notes = " ".join(res.get("notes", []))
        rec("a Yarn project with a .npmrc above the temporary directory only: the checkout moves to the private "
            "directory, noted, tagged", rc == 0 and cwd.startswith(str((xdg_m / "conductor-rc-gate" / "checkouts")
                                                                      .resolve()) + os.sep)
            and str((top / ".npmrc").resolve()) in notes, f"rc={rc} {res.get('missing')} cwd={cwd} {notes}")
        # An npm project with a package.json above the temporary directory and a .npmrc (npm reads no parent one,
        # like the operator's ~/.npmrc) above the private directory: the checkout moves there, noted, tagged.
        env.fakes(*ALL_FAKES, "npm")
        install_log.unlink(missing_ok=True)
        top = env.base / "pm-move-npm"
        (top / "tmp").mkdir(parents=True)
        (top / "package.json").write_text("{}\n")
        xdg_n = env.base / "pm-move-npm-xdg"
        xdg_n.mkdir()
        (xdg_n / ".npmrc").write_text(pm_body[".npmrc"])
        rc, res = gate(env, node_ws("pmancmovenpm", {"package-lock.json": "{}\n"}, deps), {
            "TMPDIR": str(top / "tmp"), "XDG_CACHE_HOME": str(xdg_n / "c"), "FAKE_INSTALL_LOG": str(install_log)})
        calls = [json.loads(line) for line in install_log.read_text().splitlines()] if install_log.is_file() else []
        cwd = calls[0]["cwd"] if calls else ""
        notes = " ".join(res.get("notes", []))
        rec("an npm project with a package.json above the temporary directory and a .npmrc above the private one: "
            "the checkout moves to the private directory, noted, tagged", rc == 0 and cwd.startswith(
                str((xdg_n / "c" / "conductor-rc-gate" / "checkouts").resolve()) + os.sep)
            and str((top / "package.json").resolve()) in notes, f"rc={rc} {res.get('missing')} cwd={cwd} {notes}")
        # Where the fresh checkout is made (#29): the temporary directory, as before, unless a file that would reach
        # the run is above it; then a private directory of the operator's (mode 0700) under the cache directory, so a
        # file another local user puts in a shared /tmp no longer refuses every run. Refused only when both have one.
        env.fakes(*ALL_FAKES, "npm")
        lock = {"package-lock.json": "{}\n"}

        def placed(name: str, extra_t: dict[str, str]) -> tuple[int, dict, str]:
            """Gate a fresh npm project; (exit code, result, the directory npm ci ran in)."""
            install_log.unlink(missing_ok=True)
            rc, res = gate(env, node_ws(name, lock, deps), {"FAKE_INSTALL_LOG": str(install_log), **extra_t})
            calls = [json.loads(line) for line in install_log.read_text().splitlines()] if install_log.is_file() else []
            return rc, res, calls[0]["cwd"] if calls else ""

        def under(cwd: str, parent: Path) -> bool:
            return cwd.startswith(str(parent.resolve()) + os.sep + "rc-gate-checkout-")

        # (a) A clean temporary directory is used, the system's or TMPDIR's, never the cache directory.
        rc, res, cwd = placed("where-a", {})
        rec("a clean system temporary directory holds the fresh checkout, not ~/.cache: tagged", rc == 0 and cwd
            and not cwd.startswith(str(env.home.resolve())), f"rc={rc} {res.get('missing')} cwd={cwd}")
        (env.base / "t29a").mkdir()
        xdg_a = env.base / "xdg29a"
        rc, res, cwd = placed("where-a2", {"TMPDIR": str(env.base / "t29a"), "XDG_CACHE_HOME": str(xdg_a)})
        rec("a clean TMPDIR holds the fresh checkout, not $XDG_CACHE_HOME: tagged", rc == 0
            and under(cwd, env.base / "t29a") and not (xdg_a / "conductor-rc-gate" / "checkouts").exists(),
            f"rc={rc} {res.get('missing')} cwd={cwd}")
        # (b) A package.json planted above the temporary directory (the shared-/tmp attack): the checkout moves to
        # the private directory, with a note naming the file, and the run is tagged.
        top_b, xdg_b = env.base / "t29b", env.base / "xdg29b"
        (top_b / "tmp").mkdir(parents=True)
        (top_b / "package.json").write_text("{}\n")
        priv_b = xdg_b / "conductor-rc-gate" / "checkouts"
        priv_b.mkdir(parents=True)
        priv_b.chmod(0o755)  # an existing private directory others can read is made 0700
        rc, res, cwd = placed("where-b", {"TMPDIR": str(top_b / "tmp"), "XDG_CACHE_HOME": str(xdg_b)})
        notes = " ".join(res.get("notes", []))
        rec("a package.json above the temporary directory moves the checkout to the private directory (mode "
            "0700), noted: tagged", rc == 0 and under(cwd, priv_b) and priv_b.stat().st_mode & 0o777 == 0o700
            and str((top_b / "package.json").resolve()) in notes, f"rc={rc} {res.get('missing')} cwd={cwd} {notes}")
        # (c) Files above both: refused, naming the files above each.
        # (separate trees, so each file is above only one of the two directories)
        top_c, xdg_c = env.base / "t29c-tmp", env.base / "t29c-xdg"
        (top_c / "tmp").mkdir(parents=True)
        (top_c / "package.json").write_text("{}\n")
        xdg_c.mkdir()
        (xdg_c / ".pnp.cjs").write_text("\n")
        rc, res, cwd = placed("where-c", {"TMPDIR": str(top_c / "tmp"), "XDG_CACHE_HOME": str(xdg_c / "c")})
        detail = " ".join(m.get("detail", "") for m in res.get("missing", []) if m.get("item") == "tests")
        rec("files above both the temporary and the private directory: refused, naming each, before any install",
            rc == 1 and str((top_c / "package.json").resolve()) in detail
            and str((xdg_c / ".pnp.cjs").resolve()) in detail and not cwd, f"rc={rc} {detail!r} cwd={cwd}")
        # (d) The operator's ~/.npmrc is not above a clean temporary directory, so it refuses nothing (it would
        # be above the private directory under ~/.cache).
        (env.home / ".npmrc").write_text("registry=https://registry.example/\n")
        rc, res, cwd = placed("where-d", {})
        rec("a ~/.npmrc with a clean temporary directory: not refused, tagged", rc == 0 and cwd
            and not cwd.startswith(str(env.home.resolve())), f"rc={rc} {res.get('missing')} cwd={cwd}")
        (env.home / ".npmrc").unlink()
        # (e) The private directory cannot be made (its parent is a file) and a file is above the temporary
        # directory: refused naming that file, with a note that the private directory could not be used.
        (env.base / "xdg29e").write_text("not a directory\n")
        rc, res, cwd = placed("where-e", {"TMPDIR": str(top_b / "tmp"), "XDG_CACHE_HOME": str(env.base / "xdg29e")})
        detail = " ".join(m.get("detail", "") for m in res.get("missing", []) if m.get("item") == "tests")
        notes = " ".join(res.get("notes", []))
        rec("an unusable private directory and a package.json above the temporary directory: refused naming it, "
            "with a note", rc == 1 and str((top_b / "package.json").resolve()) in detail
            and "could not be used" in notes, f"rc={rc} {detail!r} notes={notes!r}")
        # Yarn 1 with a committed .yarnrc --modules-folder installs there and writes its .yarn-integrity there (#30):
        # it is read inside the checkout; a folder outside it (.., a symbolic link) is refused before the install.
        env.fakes(*ALL_FAKES, "yarn")
        mf_entries = json.dumps({"lockfileEntries": {"dep@file:libs/dep": "", "lk@link:libs/lk": ""}})
        mf_ignore = {".gitignore": "node_modules/\ndeps/\nvendor/\n"}
        for i, (label, yarnrc, folder, ver, needle) in enumerate((
                ("--modules-folder deps: .yarn-integrity read there", "--modules-folder deps\n", "deps", "1.0.0", None),
                ("a quoted --install.modules-folder over --modules-folder: .yarn-integrity read there",
                 '--modules-folder deps\n"--install.modules-folder" "./vendor/mods"\n', "vendor/mods", "1.0.0", None),
                ("--modules-folder deps, where a version yarn.lock does not pin is installed",
                 "--modules-folder deps\n", "deps", "1.0.1", "dep@1.0.1 (deps/dep)"),
                ("--modules-folder deps, with a .yarn-integrity only in node_modules", "--modules-folder deps\n",
                 "node_modules", "1.0.0", "no readable deps/.yarn-integrity"))):
            n = node_ws(f"yarn1mf{i}", {"yarn.lock": flock, ".yarnrc": yarnrc, **mf_ignore}, deps)
            extra_y = {"FAKE_YARN_VERSION": "1.22.22", "FAKE_PM_FILES": json.dumps({
                f"{folder}/dep/package.json": json.dumps({"name": "dep", "version": ver}),
                f"{folder}/.yarn-integrity": mf_entries})}
            if needle is None:
                rc, res = gate(env, n, extra_y)
                rec(f"yarn 1 {label}: tagged", rc == 0, f"rc={rc} {res.get('missing')}")
            else:
                expect_refused(env, f"yarn 1 {label}", n, "tests", needle, extra_y)
        for i, (label, yarnrc) in enumerate((("a .. path", "--modules-folder ../escaped\n"),
                                             ("a committed symbolic link", "--modules-folder mods\n"))):
            n = node_ws(f"yarn1mfout{i}", {"yarn.lock": flock, ".yarnrc": yarnrc}, deps)
            if "mods" in yarnrc:
                (n / "mods").symlink_to("..", target_is_directory=True)
                git(env, n, "add", "mods")
                git(env, n, "commit", "-qm", "link")
            install_log.unlink(missing_ok=True)
            expect_refused(env, f"yarn 1 --modules-folder outside the checkout through {label}", n, "tests",
                           "outside the checkout",
                           {"FAKE_YARN_VERSION": "1.22.22", "FAKE_INSTALL_LOG": str(install_log)})
            calls = [json.loads(line) for line in install_log.read_text().splitlines()] if install_log.is_file() else []
            rec(f"yarn 1 --modules-folder outside the checkout through {label}: yarn install never started",
                not [c for c in calls if c["argv"][:1] == ["install"]], f"{calls}")
        # The project's committed .npmrc and .yarnrc are its own config and still apply; the operator's user and
        # global config never do (HOME and npm's config files are the gate's empty ones, PREFIX is its home).
        env.fakes(*ALL_FAKES, "yarn")
        install_log.unlink(missing_ok=True)
        n = node_ws("yarn1rc", {"yarn.lock": flock, ".npmrc": "save-exact=true\n", ".yarnrc": "--install.check-files "
                                "true\n"}, deps)
        rc, res = gate(env, n, {"FAKE_YARN_VERSION": "1.22.22", "FAKE_INSTALL_LOG": str(install_log),
                                "PREFIX": str(env.base / "operator-prefix"), "FAKE_PM_FILES": json.dumps({
                                    "node_modules/.yarn-integrity": json.dumps({"lockfileEntries": {
                                        "dep@file:libs/dep": "", "lk@link:libs/lk": ""}})})})
        calls = [json.loads(line) for line in install_log.read_text().splitlines()] if install_log.is_file() else []
        home = calls[0]["env"].get("HOME") if calls else None
        rec("a committed .npmrc and .yarnrc in the project are accepted: tagged", rc == 0,
            f"rc={rc} {res.get('missing')}")
        rec("yarn runs with PREFIX, HOME and npm's user and global config all inside the gate's empty home",
            bool(calls) and all(c["env"].get("PREFIX") == home and str(c["env"].get("npm_config_userconfig")).startswith(
                str(home)) and str(c["env"].get("npm_config_globalconfig")).startswith(str(home)) for c in calls)
            and home != str(Path.home()), f"{calls}")
        env.fakes(*ALL_FAKES)
        real_npm, real_node = shutil.which("npm"), shutil.which("node")
        if real_npm and real_node:
            env.fakes(*ALL_FAKES)
            npath = {"PATH": f"{env.fakebin}:{env.sysbin}:{os.path.dirname(real_node)}:{os.path.dirname(real_npm)}"
                             ":/usr/bin:/bin"}
            node_test = ("node -e \"require('fs').mkdirSync('coverage',{recursive:true})\" && node --test "
                         "--experimental-test-coverage --test-reporter=spec --test-reporter-destination=stdout "
                         "--test-reporter=lcov --test-reporter-destination=coverage/lcov.info test/*.test.js")
            check = ("const test=require('node:test');const assert=require('node:assert');"
                     "const {ok}=require('%s');\ntest('ok',()=>assert.strictEqual(ok(),true));\n")
            for ok in (True, False):
                n = make_project(env, f"realnode{ok}", api=False, api_doc=False, tests=False, extra={
                    "package.json": json.dumps({"name": "rn", "version": "0.4.0", "scripts": {"test": node_test}}),
                    "index.js": f"exports.ok = () => {str(ok).lower()};\n", "test/index.test.js": check % "../index",
                    ".gitignore": "node_modules/\ncoverage/\n"})
                (n / "pyproject.toml").unlink()
                git(env, n, "commit", "-qam", "node only")
                if ok:
                    rc, res = gate(env, n, npath)
                    rec("real npm: a node --test project with correct code is tagged (npm accepts the gate's user "
                        "and global config)", rc == 0, f"rc={rc} {res.get('missing')}")
                else:
                    expect_refused(env, "real npm: a node --test project whose committed code fails", n, "tests",
                                   "npm test failed", npath)
            pkg = {"name": "root", "version": "1.2.3", "private": True, "workspaces": ["packages/*"],
                   "scripts": {"build": "npm run build -w lib", "test": "npm run build && " + node_test}}
            lib = {"name": "lib", "version": "1.0.0", "main": "dist/index.js", "scripts": {"build": (
                "node -e \"require('fs').mkdirSync('dist',{recursive:true});"
                "require('fs').copyFileSync('src/index.js','dist/index.js')\"")}}
            n = make_project(env, "realws", api=False, api_doc=False, tests=False, extra={
                "package.json": json.dumps(pkg), "packages/lib/package.json": json.dumps(lib),
                "packages/lib/src/index.js": "exports.ok = () => true;\n", "test/lib.test.js": check % "lib",
                ".gitignore": "node_modules/\ndist/\ncoverage/\n"})
            (n / "pyproject.toml").unlink()
            git(env, n, "commit", "-qam", "node only")
            subprocess.run([real_npm, "install", "--offline", "--no-audit", "--no-fund"], cwd=n,
                           env=env.environ(npath), check=True, stdout=subprocess.DEVNULL, stderr=subprocess.DEVNULL)
            git(env, n, "add", "package-lock.json")
            git(env, n, "commit", "-qm", "lock")
            subprocess.run([real_npm, "test"], cwd=n, env=env.environ(npath), stdout=subprocess.DEVNULL,
                           stderr=subprocess.DEVNULL)  # builds the working tree's packages/lib/dist
            rc, res = gate(env, n, npath)
            rec("real npm workspaces: correct code is tagged, the workspace built in the checkout",
                rc == 0 and (n / "packages" / "lib" / "dist").is_dir(), f"rc={rc} {res.get('missing')}")
            (n / "packages" / "lib" / "src" / "index.js").write_text("exports.ok = () => false;\n")
            git(env, n, "commit", "-qam", "regression in lib")
            rc, res = gate(env, n, npath)
            logs = [s.get("log") for s in res.get("checks", {}).get("tests", []) if s.get("log")]
            text = (n / logs[0]).read_text(errors="replace") if logs and (n / logs[0]).is_file() else ""
            rec("real npm workspaces: a committed regression with the working tree's stale dist/ is refused by the "
                "failing test", rc == 1 and "fail 1" in text and "double-loading" not in text,
                f"rc={rc} {res.get('missing')} log={text[-300:]!r}")
        else:
            print("SKIP: real npm or node is not installed; the npm config and workspace runs were not exercised")
        env.fakes(*ALL_FAKES)
        real_yarn = shutil.which("yarn")
        yver = subprocess.run([real_yarn, "--version"], cwd=env.base, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                              text=True, timeout=120).stdout.strip() if real_yarn and real_node else ""
        if yver.startswith("1."):
            ypath = {"PATH": f"{env.fakebin}:{env.sysbin}:{os.path.dirname(real_node)}:{os.path.dirname(real_yarn)}"
                             ":/usr/bin:/bin"}
            dep_test = ("const test=require('node:test');const assert=require('node:assert');"
                        "test('dep',()=>assert.ok(require('../index').ok()));\n")
            dep_index = "exports.ok = () => require('rcg-dep-zz9').ok();\n"
            head = "# THIS IS AN AUTOGENERATED FILE. DO NOT EDIT THIS FILE DIRECTLY.\n# yarn lockfile v1\n\n\n"
            for proto, entry in (("file", '"rcg-dep-zz9@file:libs/dep":\n  version "1.0.0"\n'),
                                 ("link", '"rcg-dep-zz9@link:libs/dep":\n  version "0.0.0"\n  uid ""\n')):
                for ok in (True, False):
                    n = make_project(env, f"ry{proto}{ok}", api=False, api_doc=False, tests=False, extra={
                        "package.json": json.dumps({"name": "ry", "version": "0.4.0", "private": True,
                                                    "scripts": {"test": node_test},
                                                    "dependencies": {"rcg-dep-zz9": f"{proto}:libs/dep"}}),
                        "libs/dep/package.json": json.dumps({"name": "rcg-dep-zz9", "version": "1.0.0"}),
                        "libs/dep/index.js": f"exports.ok = () => {str(ok).lower()};\n",
                        "test/dep.test.js": dep_test, "index.js": dep_index, "yarn.lock": head + entry,
                        ".gitignore": "node_modules/\ncoverage/\n"})
                    (n / "pyproject.toml").unlink()
                    git(env, n, "commit", "-qam", "node only")
                    if ok:
                        rc, res = gate(env, n, ypath)
                        rec(f"real yarn {yver}: correct code with a {proto}: dependency and its yarn.lock entry is "
                            "tagged", rc == 0, f"rc={rc} {res.get('missing')}")
                    else:
                        expect_refused(env, f"real yarn {yver}: a committed regression in a {proto}: dependency", n,
                                       "tests", "yarn test failed", ypath)
            # A committed .yarnrc --modules-folder: real Yarn 1 writes .yarn-integrity there, in the checkout (#30).
            n = make_project(env, "rymodules", api=False, api_doc=False, tests=False, extra={
                "package.json": json.dumps({"name": "ry", "version": "0.4.0", "private": True,
                                            "scripts": {"test": node_test},
                                            "dependencies": {"rcg-dep-zz9": "file:libs/dep"}}),
                "libs/dep/package.json": json.dumps({"name": "rcg-dep-zz9", "version": "1.0.0"}),
                "libs/dep/index.js": "exports.ok = () => true;\n", ".yarnrc": "--modules-folder deps\n",
                "test/dep.test.js": ("const test=require('node:test');const assert=require('node:assert');"
                                     "test('dep',()=>assert.ok(require('../deps/rcg-dep-zz9').ok()));\n"),
                "yarn.lock": head + '"rcg-dep-zz9@file:libs/dep":\n  version "1.0.0"\n',
                ".gitignore": "deps/\nnode_modules/\ncoverage/\n"})
            (n / "pyproject.toml").unlink()
            git(env, n, "commit", "-qam", "node only")
            rc, res = gate(env, n, ypath)
            rec(f"real yarn {yver}: a committed .yarnrc --modules-folder inside the project is tagged", rc == 0,
                f"rc={rc} {res.get('missing')}")
            n = make_project(env, "ryrepoint", api=False, api_doc=False, tests=False, extra={
                "package.json": json.dumps({"name": "ry", "version": "0.4.0", "private": True,
                                            "workspaces": ["packages/*"], "scripts": {"test": node_test}}),
                "packages/a/package.json": json.dumps({"name": "a", "version": "1.0.0",
                                                       "dependencies": {"rcg-dep-zz9": "file:../../libs/other"}}),
                "libs/dep/package.json": json.dumps({"name": "rcg-dep-zz9", "version": "1.0.0"}),
                "libs/dep/index.js": "exports.ok = () => true;\n",
                "libs/other/package.json": json.dumps({"name": "rcg-dep-zz9", "version": "1.0.0"}),
                "libs/other/index.js": "exports.ok = () => true;\n", "test/dep.test.js": dep_test, "index.js": dep_index,
                "yarn.lock": head + '"rcg-dep-zz9@file:../../libs/dep":\n  version "1.0.0"\n',
                ".gitignore": "node_modules/\ncoverage/\n"})
            (n / "pyproject.toml").unlink()
            git(env, n, "commit", "-qam", "node only")
            expect_refused(env, f"real yarn {yver}: a workspace's file: dependency repointed from what yarn.lock names",
                           n, "tests", "does not name", ypath)
            # YT: a Yarn 1 workspace root above the checkout would make yarn install there, ignoring yarn.lock.
            stale = env.base / "ry-stale"
            stale.mkdir()
            (stale / "package.json").write_text(json.dumps({"name": "rcg-dep-zz9", "version": "1.0.0"}))
            (stale / "index.js").write_text("exports.ok = () => true;\n")
            yt = env.base / "ry-wsroot"
            (yt / "tmp").mkdir(parents=True)
            (yt / "tmp" / "package.json").write_text(json.dumps({
                "private": True, "workspaces": ["*/src"], "dependencies": {"rcg-dep-zz9": f"file:{stale}"}}))
            n = make_project(env, "ryyt", api=False, api_doc=False, tests=False, extra={
                "package.json": json.dumps({"name": "ry", "version": "0.4.0", "private": True,
                                            "scripts": {"test": node_test}}),
                "test/dep.test.js": dep_test, "index.js": dep_index, "yarn.lock": head,
                ".gitignore": "node_modules/\ncoverage/\n"})
            (n / "pyproject.toml").unlink()
            git(env, n, "commit", "-qam", "node only")
            expect_refused(env, f"real yarn {yver}: a workspace root above the checkout supplying an undeclared "
                           "dependency", n, "tests", str((yt / "tmp" / "package.json").resolve()),
                           {**ypath, "TMPDIR": str(yt / "tmp"),
                            "XDG_CACHE_HOME": str(yt / "tmp" / "cache")})
            rec(f"real yarn {yver}: nothing was installed above the checkout",
                not (yt / "tmp" / "node_modules").exists(), f"{list((yt / 'tmp').iterdir())}")
        else:
            print(f"SKIP: real Yarn 1 or node is not installed (yarn --version: {yver!r}); the Yarn 1 file:/link: and "
                  "workspace-root runs were not exercised")
        # A signal during the test run: the checkout and its worktree registration are removed, nothing is tagged, and
        # what the tests started ends too.
        import signal as _signal
        import time as _time
        for sig in (_signal.SIGTERM, _signal.SIGQUIT):
            child = env.base / f"child-{sig.name}"
            p = make_project(env, sig.name.lower(), extra={".conductor/rc-gate.json": json.dumps({
                "test_command": ["python3", "-c", "import subprocess, time; c = subprocess.Popen(['sleep', '120']); "
                                 f"open({str(child)!r}, 'w').write(str(c.pid)); time.sleep(60)"]})})
            (env.fakebin / "control.json").write_text("{}")
            proc = subprocess.Popen([sys.executable, str(GATE), "--project", str(p), "--format", "json"],
                                    env=env.environ(), stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
            checkout = None
            for _ in range(1200):
                if proc.poll() is not None:
                    break
                lines = [ln[9:] for ln in git(env, p, "worktree", "list", "--porcelain").splitlines()
                         if ln.startswith("worktree ") and "rc-gate-checkout" in ln]
                if lines and child.is_file() and child.read_text():
                    checkout = Path(lines[0])
                    break
                _time.sleep(0.1)
            proc.send_signal(sig)
            try:
                proc.communicate(timeout=60)
            except subprocess.TimeoutExpired:
                proc.kill()
                proc.communicate()
            left = git(env, p, "worktree", "list", "--porcelain").count("worktree ")
            rec(f"{sig.name} during the test run: exit {128 + sig}, the checkout and its worktree registration are removed",
                checkout is not None and proc.returncode == 128 + sig and left == 1 and not checkout.parent.exists()
                and tags(env, p) == [], f"checkout={checkout} rc={proc.returncode} worktrees={left}")
            _time.sleep(0.5)
            state = subprocess.run(["ps", "-o", "stat=", "-p", child.read_text() if child.is_file() else "0"],
                                   capture_output=True, text=True).stdout.strip()
            rec(f"{sig.name} during the test run: a process that the tests started ends too",
                child.is_file() and (not state or state.startswith("Z")), f"state={state!r}")
        # Review budget: only what the review budget writes closes an item.
        p = make_project(env, "rbresolvedstatus")
        (p / "conductor-state.json").write_text(json.dumps({"review_budget": {"open_items": [
            {"id": "X", "severity": "CRITICAL", "status": "resolved"}]}}))
        git(env, p, "commit", "-qam", "state")
        expect_refused(env, "an open item marked 'resolved' that its gate's history does not show resolved", p,
                       "critical_findings", "open_item:X", also=("review_budget",))
        p = make_project(env, "rbbogusstatus")
        (p / "conductor-state.json").write_text(json.dumps({"review_budget": {"open_items": [
            {"id": "X", "severity": "LOW", "status": "closed"}]}}))
        git(env, p, "commit", "-qam", "state")
        expect_refused(env, "an open item with a status the review budget never writes ('closed')", p,
                       "review_budget", "never writes")
        # An extra round the operator authorized (kernel 0.2.16): a reopened item is still open, and the
        # kernel's "resolved" status closes it only together with the resolved history the round writes.
        p = make_project(env, "rbreopened", state={"review_budget": {
            "open_items": [{"id": "C-1", "severity": "CRITICAL", "status": "reopened", "phase": "3", "gate": "post_qa"}],
            "gates": {"3:post_qa": {"findings": [{"id": "C-1", "severity": "CRITICAL", "resolved": False}]}}}})
        expect_refused(env, "a reopened CRITICAL open item (an authorized extra round not yet passed) is still open",
                       p, "critical_findings", "open_item:3:post_qa:C-1")
        p = make_project(env, "rbresolvedkernel", state={"review_budget": {
            "open_items": [{"id": "C-1", "severity": "CRITICAL", "status": "resolved", "resolved_round": 4,
                            "phase": "3", "gate": "post_qa"}],
            "gates": {"3:post_qa": {"findings": [{"id": "C-1", "severity": "CRITICAL", "resolved": True}]}}}})
        rc, res = gate(env, p)
        rec("an item the authorized round resolved (status 'resolved' and a resolved history) is closed: tagged",
            rc == 0, f"rc={rc} missing={res.get('missing')}")
        # A must-fix (kernel 0.5.0): the run went on, the release waits for a closing review. States of the real kernel script.
        def budget(name: str) -> dict:
            return json.loads((ROOT / "tests/fixtures/review-budget" / f"kernel-{name}.json").read_text())["review_budget"]
        must = "open item S-1 (HIGH) blocks the run"
        waive = {".conductor/rc-gate.json": json.dumps({"exceptions": [{"finding": "open_item:2:post_ciso:S-1", "reason": "later", "confirmed_by": "A. Person"}]})}
        for name, extra in (("0.5.0-repair-round", {}), ("0.5.0-must-fix", {}), ("0.5.0-must-fix", waive)):
            p = make_project(env, f"rb{name}{len(extra)}", state={"review_budget": budget(name)}, extra=extra)
            expect_refused(env, f"a must-fix ({name}{', with an exception' if extra else ''})", p, "review_budget", must)
        said = json.loads((p / "conductor-state.json").read_text())["review_budget"]
        for f in said["gates"]["2:post_ciso"]["findings"]:
            f.update(resolved=True, resolved_round=3)
        p = make_project(env, "rbmustfixhistory", state={"review_budget": said})
        expect_refused(env, "an open must-fix whose gate history is all resolved", p, "review_budget", "round --closing")
        for name in ("0.5.0-closed", "0.5.0-third-review", "0.4.0-resolved"):
            rc, res = gate(env, make_project(env, f"rb{name}", state={"review_budget": budget(name)}))
            rec(f"a finding that a review closed ({name}): tagged", rc == 0, f"rc={rc} missing={res.get('missing')}")
        # The same finding reported again after that round: the resolved item stays closed (its round's history
        # entry says so) and the recurrence is a new open item of its own.
        p = make_project(env, "rbrecurred", state={"review_budget": {
            "open_items": [{"id": "C-1", "severity": "CRITICAL", "status": "resolved", "resolved_round": 4,
                            "phase": "3", "gate": "post_qa"},
                           {"id": "C-1", "severity": "CRITICAL", "status": "open", "phase": "3", "gate": "post_qa"}],
            "gates": {"3:post_qa": {"findings": [
                {"id": "C-1", "severity": "CRITICAL", "resolved": True, "resolved_round": 4},
                {"id": "C-1", "severity": "CRITICAL", "resolved": False, "round": 5}]}}}})
        expect_refused(env, "a finding reported again after the authorized round resolved it is open once, with no "
                       "history problem", p, "critical_findings", "open_item:3:post_qa:C-1")
        p = make_project(env, "rbdoubleclaim", state={"review_budget": {
            "open_items": [{"id": "C-1", "severity": "CRITICAL", "status": "resolved", "resolved_round": 4,
                            "phase": "3", "gate": "post_qa"},
                           {"id": "C-1", "severity": "CRITICAL", "status": "resolved", "resolved_round": 4,
                            "phase": "3", "gate": "post_qa"}],
            "gates": {"3:post_qa": {"findings": [
                {"id": "C-1", "severity": "CRITICAL", "resolved": True, "resolved_round": 4},
                {"id": "C-1", "severity": "CRITICAL", "resolved": False, "round": 5}]}}}})
        expect_refused(env, "a recurrence marked resolved with the round that closed the earlier occurrence", p,
                       "critical_findings", "open_item:3:post_qa:C-1", also=("review_budget",))
        p = make_project(env, "rbresolvedwronground", state={"review_budget": {
            "open_items": [{"id": "C-1", "severity": "CRITICAL", "status": "resolved", "resolved_round": 3,
                            "phase": "3", "gate": "post_qa"}],
            "gates": {"3:post_qa": {"findings": [
                {"id": "C-1", "severity": "CRITICAL", "resolved": True, "resolved_round": 4},
                {"id": "C-1", "severity": "CRITICAL", "resolved": False, "round": 5}]}}}})
        expect_refused(env, "a 'resolved' item whose round's history does not resolve it", p,
                       "critical_findings", "open_item:3:post_qa:C-1", also=("review_budget",))
        p = make_project(env, "rbhistory", state={"review_budget": {
            "open_items": [{"id": "C-1", "severity": "CRITICAL", "status": "open", "phase": "4", "gate": "post_build"}],
            "gates": {"4:post_build": {"findings": [{"id": "C-1", "severity": "CRITICAL", "resolved": True}]}}}})
        rc, res = gate(env, p)
        rec("an open item that a later round resolved (its gate's findings history) is closed: tagged",
            rc == 0, f"rc={rc} missing={res.get('missing')}")

        # A finding of a review round that no later round resolved. The review budget makes it an open item only when the
        # rounds are used up; before that it is only in its gate's history. The entries are as conductor-kernel 0.2.17 writes them.
        def entry(fid: str, severity: str, resolved: bool, **more: object) -> dict:
            return {"id": fid, "id_digest": hashlib.sha256(fid.encode()).hexdigest(), "severity": severity, "category": "", "title": "made up",
                    "source": "", "security": False, "stop_level": severity == "CRITICAL", "round": 1, "resolved": resolved,
                    **({"resolved_round": 2} if resolved else {}), **more}

        def rounds(name: str, *entries: dict, used: int = 1, items: tuple = (), config: dict | None = None) -> Path:
            return make_project(env, name, state={"workflow_id": "made-up", "review_budget": {"open_items": list(items), "cap_hits": [], "gates": {
                "3:security_impl": {"phase": "3", "gate": "security_impl", "rounds_used": used, "findings": list(entries)}}}}, **({"extra": {".conductor/rc-gate.json": json.dumps(config)}} if config else {}))

        expect_refused(env, "a CRITICAL finding of a first review round (REVISE), never resolved", rounds("hrevise", entry("F-1", "CRITICAL", False)),
                       "critical_findings", "open_item:3:security_impl:F-1")
        expect_refused(env, "an unresolved finding whose severity nobody knows", rounds("hodd", entry("F-1", "urgent", False)), "critical_findings", "open_item:3:security_impl:F-1")
        expect_refused(env, "an unresolved finding with 'resolved' as a word", rounds("hword", {**entry("F-1", "CRITICAL", False), "resolved": "yes"}),
                       "critical_findings", "open_item:3:security_impl:F-1")
        rc, res = gate(env, rounds("hpass", entry("F-1", "CRITICAL", True), entry("F-2", "HIGH", True), used=2))
        rec("REVISE and then PASS, as the review budget writes it (all listed under resolved): tagged, without a note on findings",
            rc == 0 and not any("unresolved HIGH" in n for n in res["notes"]), f"rc={rc} {res.get('missing')} {res.get('notes')}")
        rc, res = gate(env, rounds("hhigh", entry("F-1", "CRITICAL", True), entry("F-2", "HIGH", False), entry("F-3\nx", "HIGH", False), entry("F-4", "LOW", False), used=2))
        said = next((n for n in res["notes"] if "unresolved HIGH" in n), "")
        rec("unresolved HIGH findings of review rounds do not refuse: a note has their number and ids",
            rc == 0 and said.startswith("2 unresolved HIGH") and "F-2" in said and "F-3" in said and "\n" not in said and "F-4" not in said, f"rc={rc} {said}")
        both = {"id": "F-1", "severity": "CRITICAL", "status": "open", "phase": "3", "gate": "security_impl"}
        rc, res = gate(env, rounds("honce", entry("F-1", "CRITICAL", False), items=(both,), config={"exceptions": [{"finding": "open_item:F-1", "reason": "made up", "confirmed_by": "A. Person"}]}))
        rec("a finding that is an open item and in the history counts once: one exception is enough", rc == 0, f"rc={rc} {res.get('missing')}")
        rc, res = gate(env, rounds("hexcept", entry("F-1", "CRITICAL", False), config={"exceptions": [{"finding": "open_item:F-1", "reason": "made up", "confirmed_by": "A. Person"}]}))
        rec("a finding that is only in the history can be excepted by its short key, as in exceptions written before", rc == 0, f"rc={rc} {res.get('missing')}")
        # The key that the refusal prints is the one to enter; with the same id at two gates only that one is taken.
        gates = {g: {"phase": g[0], "gate": g[2:], "rounds_used": 1, "findings": [entry("F-1", "CRITICAL", False)]} for g in ("3:security_impl", "4:post_build")}
        def twice(name: str, *keys: str) -> tuple[int, dict]:
            return gate(env, make_project(env, name, state={"workflow_id": "made-up", "review_budget": {"open_items": [], "cap_hits": [], "gates": gates}},
                                          extra={".conductor/rc-gate.json": json.dumps({"exceptions": [{"finding": k, "reason": "made up", "confirmed_by": "A. Person"} for k in keys]})}))
        rc, res = twice("htwo")
        said = json.dumps(res.get("missing"))
        full = [k for k in ("open_item:3:security_impl:F-1", "open_item:4:post_build:F-1") if k in said]
        rec("the same id at two gates: two findings, and the refusal prints a key for each", rc == 1 and len(full) == 2 and "2 open CRITICAL" in said, f"rc={rc} {said}")
        rc, res = twice("hshort", "open_item:F-1")
        said = json.dumps(res.get("missing"))
        rec("the short key waives neither of them, and the refusal names the whole keys", rc == 1 and "can mean 2 findings" in said and "2 open CRITICAL" in said, f"rc={rc} {said}")
        rc, res = twice("hshorttwice", "open_item:F-1", "open_item:F-1")
        rec("the short key listed twice waives neither of them", rc == 1 and "2 open CRITICAL" in json.dumps(res.get("missing")), f"rc={rc} {res.get('missing')}")
        rc, res = twice("hone", *full[:1])
        said = json.dumps(res.get("missing"))
        rec("the whole key of one waives only that one", rc == 1 and "1 open CRITICAL" in said and "open_item:4:post_build:F-1" in said, f"rc={rc} {said}")
        rc, res = twice("hboth", *full)
        rec("the printed keys, entered as they are, waive both", rc == 0 and len(full) == 2, f"rc={rc} {res.get('missing')}")

        # An open item without a gate (written by hand) stands for its finding in one gate, not for the same id in several.
        def loose_item(name: str, where: dict, *keys: str) -> tuple[int, str]:
            rc, res = gate(env, make_project(env, name, state={"workflow_id": "made-up", "review_budget": {"open_items": [{"id": "F-1", "severity": "CRITICAL", "status": "open"}], "cap_hits": [], "gates": where}},
                                             extra={".conductor/rc-gate.json": json.dumps({"exceptions": [{"finding": k, "reason": "made up", "confirmed_by": "A. Person"} for k in keys]})}))
            return rc, json.dumps(res.get("missing"))
        rc, said = loose_item("hnogate", gates, "open_item:F-1")
        rec("one exception for an open item without a gate does not waive the same id at two gates", rc == 1 and all(k in said for k in full) and "2 open CRITICAL" in said, f"rc={rc} {said}")
        rc, said = loose_item("hnogateone", {"3:security_impl": gates["3:security_impl"]}, "open_item:F-1")
        rec("with the id at one gate only, it is that finding: one exception is enough", rc == 0, f"rc={rc} {said}")
        # Reviewers choose the ids. The key that the refusal prints has to be one that the config takes.
        for n, fid in enumerate(("app/[id]/page.tsx:3", "why? *", "a: b")):
            key = f"open_item:3:security_impl:{fid}"
            expect_refused(env, f"an unresolved CRITICAL finding with the id {fid}", rounds(f"hodd{n}", entry(fid, "CRITICAL", False)), "critical_findings", key)
            rc, res = gate(env, rounds(f"hoddkey{n}", entry(fid, "CRITICAL", False), config={"exceptions": [{"finding": key, "reason": "made up", "confirmed_by": "A. Person"}]}))
            rec(f"its whole key waives it ({fid})", rc == 0, f"rc={rc} {res.get('missing')}")
            rc, res = gate(env, rounds(f"hoddother{n}", entry(fid, "CRITICAL", False), entry("F-9", "CRITICAL", False), config={"exceptions": [{"finding": key, "reason": "made up", "confirmed_by": "A. Person"}]}))
            said = json.dumps(res.get("missing"))
            rec(f"and no other finding ({fid})", rc == 1 and "1 open CRITICAL" in said and "open_item:3:security_impl:F-9" in said, f"rc={rc} {said}")
        for n, key in enumerate(("open_item:*", "open_item:3:*:F-1", "open_item:*:security_impl:F-1", "open_item:3:security_impl:*")):
            rc, res = gate(env, rounds(f"hwild{n}", entry("F-1", "CRITICAL", False), config={"exceptions": [{"finding": key, "reason": "made up", "confirmed_by": "A. Person"}]}))
            rec(f"a wildcard for review findings is still bad config ({key})", rc == 1 and {"config", "critical_findings"} <= {m["item"] for m in res["missing"]}, f"rc={rc} {res.get('missing')}")
        rc, res = gate(env, make_project(env, "hunnamed", state={"workflow_id": "made-up", "review_budget": {"open_items": [{"id": "a[1]", "severity": "CRITICAL", "status": "open"}], "cap_hits": [], "gates": {}}}))
        rec("a CRITICAL finding that no exception can name is said to be one", rc == 1 and "no exception can name open_item:a[1]" in json.dumps(res["missing"]), f"rc={rc} {res.get('missing')}")
        closes = 'until a later round of that review lists its id under "resolved"'
        rc, res = gate(env, rounds("hcloses", entry("F-1", "CRITICAL", False)))
        rec("the refusal says how a review finding is closed", closes in " ".join(m["detail"] for m in res["missing"]), f"{res.get('missing')}")
        rc, res = gate(env, rounds("hshortnote", entry("F-1", "CRITICAL", False), config={"exceptions": [{"finding": "open_item:F-1", "reason": "made up", "confirmed_by": "A. Person"}]}))
        rec("a short key that is used is noted, with the whole key to replace it", rc == 0 and any("'open_item:F-1'" in n and "open_item:3:security_impl:F-1" in n and "replace" in n for n in res["notes"]), f"rc={rc} {res.get('notes')}")
        rc, res = gate(env, rounds("hwholenote", entry("F-1", "CRITICAL", False), config={"exceptions": [{"finding": "open_item:3:security_impl:F-1", "reason": "made up", "confirmed_by": "A. Person"}]}))
        rec("a whole key is not", rc == 0 and not any("replace" in n for n in res["notes"]), f"rc={rc} {res.get('notes')}")

        # ---- unit checks: credential scrubbing and malformed coverage ----
        spec = importlib.util.spec_from_file_location("rc_gate", GATE)
        mod = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(mod)
        # The gate's own texts, whether these cases have printed them or not.
        texts = [node.value for node in ast.walk(ast.parse(GATE.read_text(encoding="utf-8"))) if isinstance(node, ast.Constant) and isinstance(node.value, str)
                 and not node.value.lstrip().startswith(("Refuse", "Every", "How many"))]
        inline = [text[:120] for text in texts if re.search(r"\brun `?(?:git|yarn|conda|uv|npm|pnpm|python3|record-run\.py) |`(?:git|record-run\.py) [a-z-]+ -|\(git [a-z-]+ -|: git (?!is |of )[a-z]+ -", text) and "\n" not in text]
        rec("no command inside a sentence in the gate's source", not inline, str(inline))
        alone = env.home / "gate-alone"
        alone.mkdir()
        shutil.copy(GATE, alone / "rc-gate.py")
        lone = importlib.util.spec_from_file_location("rc_gate_alone", alone / "rc-gate.py")
        other = importlib.util.module_from_spec(lone)
        lone.loader.exec_module(other)
        try:
            said = other.Gate.stopped_checkpoints(types.SimpleNamespace(root=ROOT))
        except OSError as why:
            said = repr(why)
        rec("the checkpoint script is missing beside the gate: a reason, no traceback", said.endswith("install the plugin again"), said)
        # A new file in .conductor-cache/ has to be added to CONDUCTOR_CACHE, too, or it stops every release.
        for what, root in (("this plugin", ROOT), ("conductor-kernel", os.environ.get("CONDUCTOR_KERNEL_ROOT"))):
            if not root:
                print(f"SKIP the names of {what}'s cache files: set CONDUCTOR_KERNEL_ROOT to a kernel checkout")
                continue
            names = cache_names(Path(root))
            unknown = {name: place for name, place in names.items() if not mod.exempt(f".conductor-cache/{name}") and f".conductor-cache/{name}" != mod.ROUND_FINDINGS}
            rec(f"every file that {what} leaves in .conductor-cache/ is on the gate's list ({len(names)} names)", len(names) > 5 and not unknown, str(unknown))
        cases = {
            "https://user:p@ss@example.invalid/org/r.git?token=abc#x": "https://example.invalid/org/r.git",
            "https://example.invalid/org/r.git?access_token=abc": "https://example.invalid/org/r.git",
            "ssh://git@example.invalid:22/org/r.git": "ssh://example.invalid:22/org/r.git",
            "git@example.invalid:org/r.git": "git@example.invalid:org/r.git",
        }
        rec_state = {"review_budget": {
            "open_items": [{"id": "C-1", "severity": "CRITICAL", "status": "resolved", "resolved_round": 4,
                            "phase": "3", "gate": "post_qa"},
                           {"id": "C-1", "severity": "CRITICAL", "status": "open", "phase": "3", "gate": "post_qa"}],
            "gates": {"3:post_qa": {"findings": [
                {"id": "C-1", "severity": "CRITICAL", "resolved": True, "resolved_round": 4},
                {"id": "C-1", "severity": "CRITICAL", "resolved": False, "round": 5}]}}}}
        rb_out, rb_problems = mod.review_budget_items(rec_state)
        rec("review_budget_items: a finding reported again after the authorized round resolved it is open exactly "
            "once, with no problem", rb_out == [{"key": "open_item:3:post_qa:C-1", "short": "open_item:C-1", "critical": True}] and rb_problems == [],
            f"out={rb_out} problems={rb_problems}")
        rec_state["review_budget"]["open_items"][1].update(status="resolved", resolved_round=4)
        rb_out, rb_problems = mod.review_budget_items(rec_state)
        rec("review_budget_items: one resolved history entry closes one item, not the recurrence too",
            rb_out == [{"key": "open_item:3:post_qa:C-1", "short": "open_item:C-1", "critical": True}] and len(rb_problems) == 1,
            f"out={rb_out} problems={rb_problems}")
        rec_state["review_budget"]["open_items"][1]["phase"] = 3
        rb_out, rb_problems = mod.review_budget_items(rec_state)
        rec("review_budget_items: the same gate named by phase \"3\" and 3 still gives one claim per history entry",
            rb_out == [{"key": "open_item:3:post_qa:C-1", "short": "open_item:C-1", "critical": True}] and len(rb_problems) == 1,
            f"out={rb_out} problems={rb_problems}")
        for bad in ([], {"r": 4}, "4", True):
            rec_state["review_budget"]["open_items"][1].update(phase="3", resolved_round=bad)
            try:
                rb_out, rb_problems = mod.review_budget_items(rec_state)
                ok = rb_out == [{"key": "open_item:3:post_qa:C-1", "short": "open_item:C-1", "critical": True}] and len(rb_problems) == 1
            except Exception as exc:  # a crash is the failure this pins
                ok, rb_out, rb_problems = False, repr(exc), []
            rec(f"review_budget_items: resolved_round {bad!r} is a refusal, not a crash", ok,
                f"out={rb_out} problems={rb_problems}")
        eq = {"review_budget": {
            "open_items": [{"id": 1, "severity": "CRITICAL", "status": "resolved", "resolved_round": 4,
                            "phase": "3", "gate": "post_qa"},
                           {"id": 1.0, "severity": "CRITICAL", "status": "resolved", "resolved_round": 4,
                            "phase": "3", "gate": "post_qa"}],
            "gates": {"3:post_qa": {"findings": [
                {"id": 1, "severity": "CRITICAL", "resolved": True, "resolved_round": 4},
                {"id": 1, "severity": "CRITICAL", "resolved": False, "round": 5}]}}}}
        rb_out, rb_problems = mod.review_budget_items(eq)
        rec("review_budget_items: numerically equal non-string ids (1, 1.0) never share one resolution",
            len(rb_out) == 2 and len(rb_problems) == 2, f"out={rb_out} problems={rb_problems}")
        two = {"review_budget": {"open_items": [{"id": "C-1", "severity": "CRITICAL", "phase": "3", "gate": "a"}, {"id": "C-2", "severity": "CRITICAL"}], "gates": {
            "3:a": {"findings": [{"id": "C-1", "severity": "critical ", "resolved": False}, {"id": "C-2", "severity": "CRITICAL", "resolved": False}]},
            "4:b": {"findings": [{"id": "C-1", "severity": "CRITICAL", "resolved": False}, {"severity": "CRITICAL", "resolved": False}]}}}}
        rb_out, rb_problems = mod.review_budget_items(two)
        rec("review_budget_items: the same id at two gates is two findings, an item without a gate covers its id, and an entry without an id is a problem",
            [i["key"] for i in rb_out] == ["open_item:3:a:C-1", "open_item:C-2", "open_item:4:b:C-1"] and len(rb_problems) == 1 and "without an id" in rb_problems[0], f"out={rb_out} problems={rb_problems}")
        rec_state["review_budget"]["open_items"][1].update(id=["C-1"], resolved_round=4)
        try:
            rb_out, rb_problems = mod.review_budget_items(rec_state)
            ok = len(rb_problems) == 1
        except Exception as exc:
            ok, rb_out, rb_problems = False, repr(exc), []
        rec("review_budget_items: a list-valued id on a resolved item is a refusal, not a crash", ok,
            f"out={rb_out} problems={rb_problems}")
        got = {u: mod.scrub_url(u) for u in cases}
        rec("scrub_url drops userinfo (even with '@' in a password), query and fragment", got == cases, f"{got}")
        bad_lcov = env.base / "bad.info"
        bad_lcov.write_text("TN:\nSF:a\nLF:ten\nLH:3\n")
        rec("a malformed LCOV report is no coverage figure, not a crash", mod.coverage_percent(bad_lcov) is None, "")
        samples = {
            "Test Suites: 1 passed, 1 total\nTests:       1 skipped, 2 passed, 3 total": (2, "jest/vitest"),
            " Test Files  1 passed (1)\n      Tests  1 failed | 4 passed (5)": (4, "jest/vitest"),
            "Tests:       2 skipped, 2 total": (0, "jest/vitest"),
            "\x1b[32m  3 passing\x1b[39m (12ms)": (3, "mocha"),
            "# tests 5\n# pass 5\n# fail 0": (5, "node --test/TAP"),
            "\u2139 tests 2\n\u2139 pass 2": (2, "node --test/TAP"),
            "  6 tests passed": (6, "ava"),
            "4 specs, 1 failure, 1 pending spec": (2, "jasmine/rspec"),
            "5 examples, 0 failures": (5, "jasmine/rspec"),
            "test result: ok. 7 passed; 0 failed; 0 ignored; 0 measured; 0 filtered out; finished in 0.00s":
                (7, "cargo test"),
            "Ran 4 tests in 0.002s\n\nOK (skipped=1)": (3, "unittest"),
            "--- PASS: TestA (0.00s)\n--- PASS: TestB (0.00s)\nok  \tpkg\t0.01s": (2, "go test -v"),
            "==== 3 passed, 1 skipped in 0.12s ====": (3, "pytest"),
            "no tests ran in 0.01s": (0, "pytest"),
            "==== 2 skipped in 0.01s ====\nTests:       3 passed, 3 total": (0, "jest/vitest+pytest"),
            "No tests found, exiting with code 0": (None, None),
            "ok\nall good": (None, None),
        }
        crit = env.base / "crit.sarif"
        crit.write_text(json.dumps({"runs": [{"tool": {"driver": {"name": "trivy", "rules": [
            {"id": "R1", "properties": {"tags": ["vulnerability", "CRITICAL"]}},
            {"id": "R2", "properties": {"security-severity": "7.5"}}]}},
            "results": [{"ruleId": "R1", "locations": [{"physicalLocation": {"artifactLocation": {"uri": "a"},
                                                                               "region": {"startLine": 3}}}],
                         "partialFingerprints": {"primaryLocationLineHash": "abc123"}},
                        {"ruleIndex": 1, "level": "error"}]}]}))
        got_f = mod.sarif_findings(crit, "trivy")
        rec("sarif_findings: a CRITICAL tag on the rule makes a result CRITICAL; level error with 7.5 is HIGH",
            [(f["key"], f["critical"], f.get("high")) for f in got_f]
            == [("sarif:trivy:R1@a:3#e3b0c44298fc1c14", True, False),
                ("sarif:trivy:R2@:0#e3b0c44298fc1c14", False, True)], f"{got_f}")
        ranks = [({"security-severity": "6.9"}, "MEDIUM"), ({"security-severity": "4.0"}, "MEDIUM"), ({"security-severity": "3.9"}, ""), ({"tags": ["MEDIUM"]}, "MEDIUM"),
                 ({"severity": "moderate"}, "MEDIUM"), ({"tags": ["LOW"]}, ""), ({"tags": ["LOW"], "security-severity": "5.0"}, "MEDIUM"),
                 ({"tags": ["MEDIUM"], "security-severity": "7.5"}, "HIGH"), ({"tags": ["MEDIUM CONFIDENCE"], "severity": "INFO"}, ""),
                 *(({"security-severity": x}, "CRITICAL") for x in ("nan", "-1", "10.1", "inf", "-inf", True, False, float("nan"), -0.1, 11, 10 ** 400, "high", None)),
                 *(({"security-severity": x, "severity": "LOW"}, "CRITICAL") for x in ("10.1", 11, "11", "inf", float("inf"), "1e999", 10 ** 400)),
                 *(({"security-severity": x, "severity": "LOW"}, "") for x in ("nan", "-1", True, "-inf", -(10 ** 400))), ({"security-severity": "nan", "tags": ["HIGH"]}, "HIGH"),
                 ({"security-severity": 0}, ""), ({"security-severity": "10"}, "CRITICAL"), ({"security-severity": 10.0}, "CRITICAL")]
        levels = env.base / "levels.sarif"
        levels.write_text(json.dumps({"runs": [{"results": [{"ruleId": "R", "properties": props} for props, _ in ranks]}]}))
        got_l = [next((k.upper() for k in ("critical", "high", "medium") if f.get(k)), "") for f in mod.sarif_findings(levels, "trivy")]
        rec("sarif_findings: MEDIUM is a score from 4.0 to 6.9 or the word, and the higher of several sources wins", got_l == [want for _, want in ranks], str(got_l))
        bare = env.base / "bare.sarif"
        bare.write_text(json.dumps({"runs": [{"results": [
            {"ruleId": "R3", "locations": [{"physicalLocation": {"artifactLocation": {"uri": "b"},
                                                                  "region": {"startLine": 4, "startColumn": 7}}}],
             "partialFingerprints": {"commitSha": "c0ffee"}}]}]}))
        got_b = mod.sarif_findings(bare, "gitleaks", unknown_is_critical=False) + mod.sarif_findings(bare, "trivy")
        rec("sarif_findings: column and commit join the key; unknown severity is CRITICAL unless a secrets scan",
            [(f["key"], f["critical"]) for f in got_b]
            == [("sarif:gitleaks:R3@b:4:7@c0ffee#e3b0c44298fc1c14", False), ("sarif:trivy:R3@b:4:7@c0ffee#e3b0c44298fc1c14", True)],
            f"{got_b}")
        chf = mod.codehardener_findings([{"id": "f9", "severity": "critical", "scanner": "gitleaks"},
                                         {"id": "f8", "severity": "high", "scanner": "opengrep"}])
        rec("codehardener_findings: severity critical, severity high and a secrets scanner are read",
            [(f["key"], f["critical"], f.get("high"), f["secrets"]) for f in chf]
            == [("codehardener:f9", True, False, True), ("codehardener:f8", False, True, False)], f"{chf}")
        chu = mod.codehardener_findings([{"id": "u1", "scanner": "opengrep"},
                                         {"id": "u2", "severity": "bogus", "scanner": "opengrep", "status": "fixed"}])
        rec("codehardener_findings: a missing or unknown severity is CRITICAL; the status is kept",
            [(f["key"], f["critical"], f["unknown"], f["status"]) for f in chu]
            == [("codehardener:u1", True, True, "open"), ("codehardener:u2", True, True, "fixed")], f"{chu}")
        rq = env.base / "reqproj"
        (rq / "libs" / "helper").mkdir(parents=True)
        cases = {"pinned.txt": ("rich==13.7.1 \\\n    --hash=sha256:ab\n# comment\n--index-url https://example.invalid\n"
                                "idna==3.7 ; python_version >= '3.8'\n-e ./libs/helper\n", True),
                 "range.txt": ("rich>=13\n", False), "star.txt": ("rich==13.*\n", False),
                 "include.txt": ("-r pinned.txt\npytest==8.0.0\n", True), "badinclude.txt": ("-r range.txt\n", False),
                 "outside.txt": ("-e /elsewhere/pkg\n", False), "url.txt": ("x @ https://example.invalid/x.whl\n", False),
                 "urlhash.txt": ("x @ https://example.invalid/x.whl#sha256=ab\n", True),
                 "findabs.txt": ("--find-links /srv/wheels\nx==1\n", False),
                 "findrel.txt": ("--find-links ./libs\nx==1\n", True),
                 "findout.txt": ("-f ../elsewhere\nx==1\n", False),
                 "idxfile.txt": ("--extra-index-url file:///srv/simple\nx==1\n", False),
                 "idxurl.txt": ("-i https://example.invalid/simple\nx==1\n", True),
                 "absinside.txt": (f"-e {rq.resolve()}/libs/helper\n", False),
                 "fileurl.txt": (f"x @ file://{rq.resolve()}/libs/x.whl#sha256=ab\n", False)}
        for f, (body, _) in cases.items():
            (rq / f).write_text(body)
        got_rq = {f: mod.requirements_pinned(rq / f, rq) for f in cases}
        rec("requirements_pinned: == pins (markers, hashes, options), pinned includes, hashed URLs and paths in the "
            "checkout count; ranges, wildcards, unhashed URLs and paths outside do not",
            got_rq == {f: want for f, (_, want) in cases.items()}, f"{got_rq}")
        npm_out = ("npm warn config x\nnpm error code EUSAGE\nnpm error\nnpm error `npm ci` can only install packages when "
                   "your package.json and package-lock.json are in sync.\nnpm error\nnpm error Missing: lib@1.0.0 "
                   "from lock file\nnpm error\nnpm error Clean install a project\nnpm error\nnpm error Usage:\n"
                   "npm error npm ci\nnpm error Run \"npm help ci\" for more info\n")
        tail = mod.error_tail(npm_out)
        rec("error_tail quotes npm's cause (lock out of sync, Missing: ...), not its help text",
            "Missing: lib@1.0.0 from lock file" in tail and "in sync" in tail and "npm help ci" not in tail
            and "Clean install" not in tail, tail)
        envs = env.base / "envunits"
        (envs / "venv" / "bin").mkdir(parents=True)
        (envs / "venv" / "pyvenv.cfg").write_text("home = /usr/bin\n")
        (envs / "conda" / "conda-meta").mkdir(parents=True)
        (envs / "conda" / "bin").mkdir()
        (envs / "plain" / "bin").mkdir(parents=True)
        real = str(envs.resolve())
        got_env = [mod.environment_of(str(envs / d / "bin"), []) for d in ("venv", "conda", "plain")]
        rec("environment_of: a virtualenv's and a conda environment's bin belong to them, a plain bin to none",
            got_env == [f"{real}/venv", f"{real}/conda", None], f"{got_env}")
        rec("environment_of: a directory inside an excluded prefix belongs to it",
            mod.environment_of(str(envs / "plain" / "bin"), [f"{real}/plain"]) == f"{real}/plain")
        saved = {k: os.environ.get(k) for k in ("VIRTUAL_ENV", "CONDA_PREFIX", "CONDA_PREFIX_1", "CONDA_PREFIX_2",
                                                 "PYENV_VIRTUAL_ENV")}
        try:
            for k in saved:
                os.environ.pop(k, None)
            os.environ.update({"CONDA_PREFIX": f"{real}/conda", "CONDA_PREFIX_1": f"{real}/plain",
                               "CONDA_PREFIX_2": f"{real}/venv"})
            pref = mod.operator_env_prefixes()
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        rec("operator_env_prefixes includes every stacked CONDA_PREFIX_<n>",
            pref == [f"{real}/conda", f"{real}/plain", f"{real}/venv"], f"{pref}")
        yr = mod.yarn_lock_resolved('ms@2.1.2:\n  version "2.1.2"\n  resolved "https://r.example/ms#ab"\n\n'
                                    '"@b/c@^7.0.0", "@b/c@^7.1.0":\n  version "7.1.0"\n  resolved "https://r/c#cd"\n')
        rec("yarn_lock_resolved maps every pattern of an entry to its resolved source",
            yr == {"ms@2.1.2": "https://r.example/ms#ab", "@b/c@^7.0.0": "https://r/c#cd",
                   "@b/c@^7.1.0": "https://r/c#cd"}, f"{yr}")
        yr = mod.yarn_lock_resolved('"d@file:libs/d":\n  version "1.0.0"\n\n"l@link:x":\n  version "0.0.0"\n  uid ""\n')
        rec("yarn_lock_resolved records a file: or link: entry (no resolved line) as \"\"",
            yr == {"d@file:libs/d": "", "l@link:x": ""}, f"{yr}")
        yl = mod.yarn_lock_versions('# yarn lockfile v1\n\n"@b/c@^7.0.0", "@b/c@^7.1.0":\n  version "7.1.0"\n\n'
                                    'ms@2.1.2:\n  version "2.1.2"\n\n"al@npm:real@1.0.0":\n  version "1.0.0"\n')
        rec("yarn_lock_versions reads scoped, plain and alias entries",
            yl == {("@b/c", "7.1.0"), ("ms", "2.1.2"), ("al", "1.0.0")}, f"{yl}")
        old_ve = os.environ.get("VIRTUAL_ENV")
        os.environ["VIRTUAL_ENV"] = "/opt/opvenv"
        try:
            refs = [mod.active_env_reference(a) is not None for a in (
                ["sh", "-c", "/opt/opvenv/bin/pytest -q"], ["sh", "-c", "cd x && '/opt/opvenv/bin/python' -m t"],
                ["sh", "-c", "/opt/opvenv2/bin/pytest"], ["pytest", "-q"])]
        finally:
            if old_ve is None:
                os.environ.pop("VIRTUAL_ENV", None)
            else:
                os.environ["VIRTUAL_ENV"] = old_ve
        rec("active_env_reference refuses an activated environment's path anywhere in the command, not a sibling "
            "prefix", refs == [True, True, False, False], f"{refs}")
        dp = env.base / "declproj"
        dp.mkdir()
        (dp / "pyproject.toml").write_text('[project]\nname = "x"\ndependencies = []\n[dependency-groups]\n'
                                           'dev = ["pytest"]\n[tool.poetry.dependencies]\npython = "^3.9"\n')
        (dp / "setup.py").write_text("from setuptools import setup\nsetup(name='x')\n")
        rec("python_declared_dependencies: [dependency-groups] counts; an empty dependency list, Poetry's python and a "
            "setup.py without install_requires do not", mod.python_declared_dependencies(dp) == ["[dependency-groups]"],
            f"{mod.python_declared_dependencies(dp)}")
        di = env.base / "acme_foo-1.0.dist-info"
        di.mkdir()
        (di / "RECORD").write_text("acme/foo/__init__.py,,\nacme/baz/__init__.py,,\nacme/util.py,,\n"
                                   "acme_foo-1.0.dist-info/METADATA,,\n")
        rec("distribution_modules: a namespace package's installed subpackages and modules are named",
            mod.distribution_modules(di) == {"acme", "acme.foo", "acme.baz", "acme.util"},
            f"{mod.distribution_modules(di)}")
        got = {k: mod.runner_passed(k) for k in samples}
        rec("runner_passed reads the passed count from each known runner's summary, and None from anything else",
            got == samples, f"{ {k: v for k, v in got.items() if v != samples[k]} }")
        probe = [sys.executable, "-c", "import os; print(sorted(k for k in os.environ if k in "
                 "('CONDUCTOR_RC_SIGNING_KEY_PASSPHRASE', 'CODEHARDENER_API_KEY')))"]
        saved = {k: os.environ.get(k) for k in mod.GATE_SECRETS}
        try:
            for k in mod.GATE_SECRETS:
                os.environ[k] = "probe-value"
            _, hidden = mod.run(probe, env.base)
            _, shown = mod.run(probe, env.base, secrets=True)
        finally:
            for k, v in saved.items():
                if v is None:
                    os.environ.pop(k, None)
                else:
                    os.environ[k] = v
        rec("the project's tests, build and scanners never see the gate's credentials",
            hidden.strip() == "[]" and shown.strip() == str(sorted(mod.GATE_SECRETS)), f"{hidden!r} {shown!r}")

        # ---- text output lists what is missing ----
        env.fakes("semgrep", "gitleaks", "trivy")
        txt = subprocess.run([sys.executable, str(GATE), "--project", str(make_project(env, "textout", readme=None))],
                             env=env.environ(), capture_output=True, text=True)
        rec("text output: REFUSED with one line per missing item",
            txt.returncode == 1 and txt.stdout.startswith("REFUSED: release candidate v1.2.3-rc.1 not tagged")
            and "  - readme: " in txt.stdout and "  - compliance_report: " in txt.stdout, txt.stdout)
    # ---- the conductor runs the gate by default ----
    conduct = (ROOT / "commands" / "conduct.md").read_text()
    conductor = (ROOT / "agents" / "conductor.md").read_text()
    phase7 = conductor.split("### Phase 7:", 1)[-1].split("\n### ", 1)[0]
    rec("agents/conductor.md: Phase 7 runs the Release Candidate Gate, mandatory for STANDARD/MAJOR",
        "Release Candidate Gate (MANDATORY for STANDARD/MAJOR" in phase7 and "scripts/rc-gate.py" in phase7, "")
    rec("commands/conduct.md: documents the gate and routes `/conduct rc` to the script",
        "## Release Candidate Gate (STANDARD + MAJOR tiers, on by default)" in conduct
        and '### If `$ARGUMENTS` starts with "rc":' in conduct and conduct.count("scripts/rc-gate.py") >= 3, "")
    # A commit of a state file counts as a run, so one that names none (step 4 of the candidate scan makes it) stays out.
    steps = {"after /conduct rc": "3. If the run's state file exists", "step 1 of the candidate scan": "1. Commit everything the run still owes",
             "after a refusal": "1. Write `state_patch.release_candidate` (status `refused`", "after a tag": "**On success:** write `state_patch.release_candidate`"}
    for name, begin in steps.items():
        line = next((x for x in conduct.split("\n") if x.startswith(begin)), "")
        rec(f"commands/conduct.md: {name}, a state file that names no run is never committed", "a state file that names no run is never committed" in line, line[:300])
    reset = conduct.split('### If `$ARGUMENTS` is "reset":', 1)[-1].split("\n### ", 1)[0]
    rec("commands/conduct.md: `/conduct reset` says that the deletion is committed before the exception, which it would end",
        "commit its deletion before you add an exception" in reset, reset[:600])
    rec("commands/conduct.md: a refusal never becomes a question or a pass",
        "never a question" in conduct and "never record a refused gate as a pass" in conduct, "")

    # ---- the Code Hardener scan the gate reads is of the candidate commit (#33) ----
    # The gate counts a Code Hardener scan only for the commit it tags (HEAD). The hardening loop scans before the
    # CISO fixes, reviews, docs and state commits, so the conductor scans HEAD again after its last commit, waits,
    # records the id, commits nothing more, and only then runs the gate. Pinned by order, not by mere presence.
    def order(text: str, *needles: str) -> tuple[bool, str]:
        at, pos = 0, []
        for n in needles:
            i = text.find(n, at)
            if i < 0:
                return False, f"{n!r} missing or out of order after offset {at}"
            pos.append(i)
            at = i + len(n)
        return True, str(pos)

    rcsec = conduct.split("## Release Candidate Gate (STANDARD + MAJOR tiers, on by default)", 1)[-1]
    cand = rcsec.split("```bash", 1)[0]
    good, why = order(cand, "**Candidate scan (before every gate run, when Code Hardener answers the health probe or a scan is recorded).**",
                      "1. Commit everything the run still owes", "commit nothing",
                      "3. Start the scan", "COMMIT=$(git rev-parse HEAD)", "**wait**", "GET /api/v1/scans/$SCAN_ID",
                      "4. Record the scan's id as `hardening.lastScanId`", "Do not commit this write",
                      "5. Check that `git rev-parse HEAD` still prints `$COMMIT`", "then run the gate")
    rec("commands/conduct.md: the candidate scan commits first, then scans HEAD, waits, records lastScanId "
        "uncommitted, and precedes the gate command", good and "scripts/rc-gate.py" in rcsec.split("```bash", 1)[1]
        and "scripts/rc-gate.py" not in cand.split("**Candidate scan", 1)[-1], why)
    for name in ("commands/conduct.md", "agents/conductor.md"):
        prose = (GATE.parent.parent / name).read_text()
        rec(f"{name}: the candidate scan does not wait for CODEHARDENER_URL, and a release without a scan says so",
            "When `CODEHARDENER_URL` is set, then run" not in prose and "no Code Hardener scan took place" in prose, "")
    rec("commands/conduct.md: a later start or a skip keeps the recorded scan id and verdict, where a skip and where the loop's result is recorded",
        conduct.count("never overwrite or remove `lastScanId`, `scanHistory` or `verdict`") == 2, "")
    refusal = rcsec.split("**On refusal", 1)[-1].split("**On success", 1)[0]
    rec("commands/conduct.md: every re-run after a refusal scans the candidate again first",
        "re-running the candidate scan and then the gate" in refusal, "")
    rec("commands/conduct.md: after a refusal the state file stays uncommitted, and an exception needs no new scan",
        "leave it uncommitted" in refusal and "commit it" not in refusal and "without a new scan" in refusal, refusal[:900])
    rec("commands/conduct.md: the candidate scan is left out when only the exceptions file was committed since",
        order(cand, "**Leave this scan out**", "`hardening.lastScanId` completed", "changed nothing but `.conductor/rc-gate.json`", "git log -m --name-only --format=",
              "the gate has not said that the scan does not count", "In every other case", "(for a commit of only `.conductor/rc-gate.json`, run the gate)")[0], cand[-900:])
    ending = conductor.split("## CONDUCTOR SESSION END PROTOCOL (MANDATORY)", 1)[-1].split("\n## ", 1)[0]
    summary = conductor.split("## SUMMARY.MD HISTORICAL RECORD", 1)[-1].split("\n## ", 1)[0]
    stop = next((x for x in conductor.split("\n") if x.startswith("- `hard_stop`")), "")
    rec("agents/conductor.md: the end of a session commits nothing after a refused gate",
        order(ending, "**Commit State Files**", "**Not after the release candidate gate refused:** commit nothing", "`SUMMARY.md` and `BRD-tracker.json`")[0]
        and "not after a refused release candidate gate" in summary and "not after a refused release candidate gate" in stop, ending)
    report = next((x for x in conductor.split("\n") if x.startswith("**Open-items report.**")), "")
    unattended = next((x for x in (ROOT / "docs" / "UNATTENDED.md").read_text().split("\n") if x.startswith("- **hard_stop**")), "")
    rec("the open-items report and docs/UNATTENDED.md: nothing is committed after a refused gate",
        "not after a refused release candidate gate" in report and "not after a refused release candidate gate" in unattended, f"{report} {unattended}")
    rec("commands/conduct.md: the scan's id goes into the file that the gate reads", "`hardening.lastScanId` in the run's state file" in cand, "")
    rcsub = conduct.split('### If `$ARGUMENTS` starts with "rc":', 1)[-1].split("\n### ", 1)[0]
    rec("commands/conduct.md: `/conduct rc` leaves the state file uncommitted after a refusal, and does not scan again for an exception",
        "after a refusal leave it uncommitted" in rcsub and "unless only `.conductor/rc-gate.json` was committed since the last one that completed" in rcsub, rcsub[:900])
    good, why = order(rcsub, "**Candidate scan**", "scripts/rc-gate.py")
    rec("commands/conduct.md: `/conduct rc` runs the candidate scan before the gate", good, why)
    step4 = phase7.split("4. **Release Candidate Gate", 1)[-1].split("\n5. ", 1)[0]
    good, why = order(step4, "**Candidate scan**", "commit everything still owed", "scan `HEAD`", "wait",
                      "`hardening.lastScanId`", "commit nothing more", "scripts/rc-gate.py")
    rec("agents/conductor.md: Phase 7 scans the candidate commit before it runs the gate", good, why)
    rec("agents/conductor.md: Phase 7 does not scan again for an exception", "unless only `.conductor/rc-gate.json` was committed since" in step4, "")
    rec(f"every command that the gate printed stands alone on its line ({len(PRINTED)} lines)", all(OWN_LINE.fullmatch(line) for line in PRINTED),
        str([line for line in PRINTED if not OWN_LINE.fullmatch(line)][:5]))
    print(f"\nRESULT: {PASS} passed, {FAIL} failed")
    return 0 if FAIL == 0 else 1


if __name__ == "__main__":
    sys.exit(main())
