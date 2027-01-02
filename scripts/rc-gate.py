#!/usr/bin/env python3
"""rc-gate.py — the release-candidate gate at the end of a conductor build.

    python3 rc-gate.py [--project DIR] [--version X.Y.Z] [--format text|json]

Run in (or pointed at) the project the conductor built. The gate tags the
project's HEAD as `vX.Y.Z-rc.N` (a local annotated tag, never pushed) only when
all of these are present:

  tests              the test suite ran and passed;
  coverage           a coverage figure was recorded by that run, or a note says why neither the gate nor the
                     project could measure all tests (refused when min_coverage is set);
  scan_sast          a SAST scan ran and its results are attached;
  scan_secrets       a secrets scan ran and its results are attached;
  scan_dependencies  a dependency scan ran and its results are attached;
  secret_findings    no secrets finding, unless excepted;
  critical_findings  no open CRITICAL, HIGH or MEDIUM finding and no open CRITICAL review item, unless excepted;
  hardening_findings no open MEDIUM finding of Code Hardener, none about the whole repository and no unconfirmed reason;
  second_review      no validated step of a STANDARD or MAJOR run whose independent validation ended without a verdict;
  review_budget      the review budget in conductor-state.json, if any, is readable, did not stop the run and holds
                     every review round the kernel recorded for the run (.conductor/runs/review-rounds.json);
  token_cap          the run is not paused at its token cap;
  approved_sources   the commit holds the approved PRD and design the run was started from, if it was
                     started with their hashes (docs/APPROVED-SOURCES.md);
  readme             a README with real content;
  api_docs           API docs, when the project is an API;
  compliance_report  `bpc report` (bulletproof-compliance) produced its report.

Before any of that it needs a git repository with a commit, a clean working
tree (the gate's own output and the conductor's state files excepted; ignored
files count where they can still reach the run; no index entry may be flagged
skip-worktree or assume-unchanged; no replace ref, graft, local filter or
textconv driver, or submodule), checked again after the tests and the build, and a
version (`[project].version` in pyproject.toml, `version` in package.json, or
--version). When anything is missing the gate refuses: no tag, no provenance,
exit 1, and every missing item is listed by the ids above. A scanner that is
not installed, a Code Hardener that is not configured and a missing `bpc` are
recorded as gaps; none of them is ever a silent pass.

When nothing is missing the gate writes an in-toto statement with a SLSA v1
provenance predicate (the commit, the build inputs and the digest of every
artifact) as a DSSE envelope to compliance-evidence/attestations/<tag>.intoto.jsonl,
runs `bpc report` so the compliance report sees that provenance, writes
rc-manifest.json listing every evidence file with its sha256, and creates the
annotated tag, whose message carries the summary and the manifest digest.

SLSA level, stated honestly: this gate reaches SLSA Build L1 (provenance exists
and describes the build). The envelope is signed when CONDUCTOR_RC_SIGNING_KEY
names an Ed25519 or ECDSA private key (PEM); otherwise it is unsigned. Build L2
needs the provenance to be generated and signed by a hosted build platform,
which a key held by the operator is not, so the gate never claims L2.

Sources of scan results, in order: Code Hardener, when CODEHARDENER_URL is set
and conductor-state.json records the hardening loop's scan (hardening.lastScanId), counted
only when that scan is completed and records the commit being tagged, or an earlier one when
every commit since then changed nothing but .conductor/rc-gate.json (gitleaks then reads that file);
then, for each category that scan did not cover, the local scanner: semgrep
(SAST), gitleaks (secrets), trivy (dependencies). Its scan covers dependencies
when its trivy succeeded, and another category when one scanner of it
succeeded and none gave up. A scanner whose entries contradict each other
counts as one that gave up.

Optional project settings, .conductor/rc-gate.json:
  {"test_command": ["argv", ...], "coverage_report": "relative/path",
   "min_coverage": 80, "api": true, "build_command": ["argv", ...],
   "artifacts": ["dist/*.whl", ...], "extra_tools": ["jq", "make", ...]}
and the exceptions (EXCEPTION_KEY below), proposed_exceptions, reasons that wait for a person, and
  "no_scan": {"version": "X.Y.Z", "reason": "...", "confirmed_by": "<name>"}
the person who releases exactly this version of a STANDARD or MAJOR run, or of one whose record is missing, without a
Code Hardener scan, and why.
The tests, the scans and the build run in a fresh checkout of the commit being
tagged (a git worktree outside the project, every file written from the raw
committed object so no filter runs, removed afterwards and on SIGTERM, SIGINT or
SIGHUP, and on SIGQUIT), with an empty HOME and empty npm config. The project's dependencies
are installed fresh into that checkout from its committed lockfile (npm ci,
pnpm install --frozen-lockfile, yarn install --immutable, uv sync --locked,
poetry install, pinned requirements), never taken from the operator's .venv/,
venv/ or node_modules/ (Gate.install_dependencies). The settings file is read
from that commit (git show), never from the working tree. Committed scanner suppressions are not
honoured (SUPPRESSION_FILES).

Threat model: in scope are committed content, agent mistakes, environment
leakage and scanner suppressions. Out of scope is a person who can edit
.git/config, the refs, the base interpreter's site-packages or the package
managers' caches locally (they can run `git tag` themselves); the cheap
mitigations still apply to them: replace refs, grafts and local filter/textconv
drivers are refused, git runs with GIT_NO_REPLACE_OBJECTS=1, and a Python
project's modules must import from the checkout or its fresh environment
(Gate.import_origin_problem).
Without test_command the gate runs pytest under coverage.py for a Python
project and `npm test` for a package.json project with a test script. A run
that exits 0 counts as passed only when its output shows at least one passing
test (KNOWN_RUNNERS lists the summaries read for npm test and test_command).

Evidence goes to .conductor/rc/<tag>/ in the project; gate-result.json there is
the machine-readable outcome, and `--format json` prints the same document.
Exit codes: 0 tagged, 1 refused, 2 usage error.
"""

from __future__ import annotations

import argparse
import ast
import base64
import contextlib
import fnmatch
import functools
import glob
import hashlib
import importlib.util
import json
import math
import os
import re
import runpy
import shlex
import shutil
import signal
import stat
import subprocess
import sys
import tempfile
import threading
import time
import uuid
from collections import Counter
from datetime import datetime, timezone
from pathlib import Path
from typing import Any, NamedTuple
from urllib.parse import unquote, urlparse
from xml.etree import ElementTree

PLUGIN_ROOT = Path(__file__).resolve().parent.parent
RESULT_SCHEMA = "conductor-dev.rc-gate-result/v1"
MANIFEST_SCHEMA = "conductor-dev.rc-manifest/v1"
BUILD_TYPE = "https://bulletproofsoftware.ai/conductor-dev/rc-gate/v1"
IN_TOTO_PAYLOAD = "application/vnd.in-toto+json"
STATE_FILE = "conductor-state.json"
STATE_FILES = (STATE_FILE, "workflow-state.json")  # in the order the kernel reads them
SKIPPED = ("skipped_unavailable", "skipped_operator_override")  # hardening.status of a loop that did not run
ROUNDS_FILE = ".conductor/runs/review-rounds.json"  # the review rounds as conductor-kernel (0.6.0 or later) last recorded them
# What only a Conductor run leaves behind. Not the change log, which the plugin's hook writes on every edit, nor a recorded
# check, .conductor/rc-gate.json or .conductor/checks.json: a project that uses only the gate can have those.
RUN_TRACES = (".conductor/design.json", ".conductor/runs/design-*.json", ".conductor/runs/gate-status.json",
              ".conductor/runs/must-fix.json", ROUNDS_FILE, ".conductor-cache/conductor_run_phase", ".conductor-cache/conductor_last_phase", ".conductor-cache/two_runs",
              ".conductor-cache/phase_entered_*", ".conductor-cache/prior_state.json", ".conductor-cache/audit-outbox.json",
              ".conductor-cache/review-budget.lock", ".conductor-phase-not-saved", ".conductor-audit-outbox.json", "docs/OPEN-ITEMS.md")
OPEN_ITEMS_HEAD = b"## Open items carried forward by the review budget"  # a line of the review-budget.py report; else the project's own list
STATE_MISSING = "run_state:missing"
# The three answers to: did this repository ever have a Conductor run? Only NEVER_RUN lets the gate go on without a state file.
HAD_RUN, NEVER_RUN, UNKNOWN_RUN = "had a run", "never had one", "could not find out"
HISTORY_LIMIT = 120  # seconds for each git command that looks for it
# A state file that names a run has one of these. What the refusal's next step writes (release_candidate) is none, nor is
# started_at or created_at, which another tool's workflow-state.json can have.
RUN_KEYS = ("workflow_id", "initiated_at", "session_started_at", "current_phase", "tier", "review_budget")
CONFIG_FILE = ".conductor/rc-gate.json"
EVIDENCE_ROOT = ".conductor/rc"
ATTESTATIONS = "compliance-evidence/attestations"

# Paths the clean-tree check ignores: the gate's own output and the files the
# conductor rewrites while it works: what the phase-gate ratchet ignores, plus the two
# directories this gate writes into, without the audit emitter's files beside the state
# file (.conductor-audit-outbox.*). Those are there only when .conductor-cache/ could not
# be written, and hold events that may not have been sent: refused until somebody has looked.
# Nothing else under .conductor/ is ignored: an uncommitted .conductor/rc-gate.json would
# change what the gate checks.
IGNORED_FILES = {*STATE_FILES, "claude_progress.txt", ".conductor/change-log.jsonl", ".conductor-phase-not-saved"}
# In these directories only the files named by GATE_OUTPUT and CONDUCTOR_CACHE are ignored, never the
# directory as a whole: `bpc report` reads the project's working tree, so any other file there, ignored or
# not, could change the compliance report. No name below is source code.
IGNORED_DIRS = (EVIDENCE_ROOT + "/", ".conductor-cache/", ATTESTATIONS + "/")
_TAG_NAME = r"v(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)\.(?:0|[1-9]\d*)-rc\.[1-9]\d*"
# The files this gate writes: the provenance, and the evidence of a run in .conductor/rc/<tag>/.
GATE_OUTPUT = re.compile(
    rf"^(?:{re.escape(ATTESTATIONS)}/{_TAG_NAME}\.intoto\.jsonl"
    rf"|{re.escape(EVIDENCE_ROOT)}/(?:{_TAG_NAME}|unversioned)/(?:gate-result\.json|rc-manifest\.json|\.coverage"
    r"|tests-(?:python|node|configured)\.log|install-(?:python|node)\.log|coverage-python\.json"
    r"|coverage-(?:node|configured)(?:\.(?:json|info|lcov|xml|txt))?|build\.log|compliance-report\.(?:json|md|log)"
    rf"|provenance-signing-key\.pub\.pem|scans/semgrep\.json|[A-Za-z0-9._-]+-{_TAG_NAME}\.src\.tar|artifacts/[A-Za-z0-9._+-]+"
    r"|conductor-state\.json|junit/[A-Za-z0-9._-]+\.xml|scans/(?:semgrep|gitleaks|trivy)\.(?:sarif|log)|scans/codehardener-(?:scan|findings)\.json))$")
# The files the conductor's hooks keep in .conductor-cache/ (hooks/scripts/post-state-write.sh and
# hooks/scripts/lib/audit_emitter.py), including their temporary and set-aside forms, and what a review round leaves there
# (agents/conductor.md, the kernel's review-budget.py and its audit events), and its list of law entries. bpc does not read this
# folder.
CONDUCTOR_CACHE = re.compile(
    r"^\.conductor-cache/(?:prior_state\.json|audit-outbox\.(?:json|lock)|audit-spill-[0-9a-f]{32}\.json"
    r"|TOKEN-CAP-PAUSED\.txt"
    r"|audit-sink-migration-noticed|escalation-(?:words|question)\.txt|backlog-evidence\.txt|gdpr-2016-679\.txt|review-budget\.lock|audit-events\.jsonl"
    r"|conductor_run_phase|conductor_last_phase|two_runs|cold_start_count|phase_entered_[0-9]+|\.phase\.[A-Za-z0-9]{6,}"
    r"|(?:prior_state|audit-outbox|audit-spill-[0-9a-f]{32})\.json\.(?:[a-z0-9_]{8}\.tmp|corrupt-[0-9]+-[0-9]+))$")

# What the audit emitter (hooks/scripts/lib/audit_emitter.py) keeps beside the state file while it cannot write
# .conductor-cache/ begins with this: its queue, its spill files and its lock. Never "commit them".
OUTBOX_BESIDE = ".conductor-audit-outbox."

# Findings of a review round on their way into the state file: agents/conductor.md deletes the file once they are recorded.
ROUND_FINDINGS = ".conductor-cache/round-findings.json"

# The tests, scanners and build run in the checkout, with dependencies installed there from the committed
# lockfile, so an ignored file of the working tree (its .venv/, venv/ and node_modules/ included) reaches them
# only through `bpc report`, which reads .conductor/ and compliance-evidence/ of the working tree: an ignored
# path there is refused (Gate.reachable_ignored); any other is not.
# Working-tree directories that `bpc report` reads.
BPC_INPUTS = (".conductor/", "compliance-evidence/")
# Set for every project process the gate starts, so a gate run leaves no bytecode for the next run to refuse.
NO_BYTECODE = {"PYTHONDONTWRITEBYTECODE": "1"}
# The only environment variables the project's tests, coverage, build and scanners receive (plus LC_*), so
# an inherited PYTEST_ADDOPTS, PYTEST_PLUGINS, PYTHONPATH, COVERAGE_*, NODE_OPTIONS, NODE_PATH, npm_config_*,
# LD_*/DYLD_* or GOFLAGS cannot change what runs. Proxy and CA settings stay so scanners can fetch their rules
# and databases; the toolchain homes stay so a configured test_command finds its compiler and caches.
PROJECT_ENV = frozenset({
    "PATH", "HOME", "USER", "LOGNAME", "SHELL", "LANG", "TZ", "TMPDIR", "TEMP", "TMP", "TERM", "CI",
    "HTTP_PROXY", "HTTPS_PROXY", "NO_PROXY", "http_proxy", "https_proxy", "no_proxy", "SSL_CERT_FILE",
    "SSL_CERT_DIR", "XDG_CACHE_HOME", "SYSTEMROOT", "COMSPEC", "PATHEXT", "WINDIR", "JAVA_HOME", "GOPATH",
    "GOROOT", "GOCACHE", "GOMODCACHE", "CARGO_HOME", "RUSTUP_HOME"})
# The start of every Python process the gate runs itself. PYTHONPATH carries the checkout's import roots
# (Gate.import_roots). With RC_GATE_LIVE_TREE set, every sys.path entry in the project's working tree (what a
# .pth of the base interpreter could add) is dropped, so nothing of the working tree is importable.
PY_PRELUDE = """\
import os, sys
R = [p for p in os.environ.get('PYTHONPATH', '').split(os.pathsep) if p]
L = os.environ.get('RC_GATE_LIVE_TREE', '')
def live(p):
    if not L:
        return False
    r = os.path.realpath(p or '.')
    return r == L or r.startswith(L + os.sep)
"""
# Notes every start of a coverage.Coverage: while a second one runs, the first misses what the tests run. Notes, too, when
# anything but pytest-cov or coverage.py stops or erases the one that runs, or loads other data into it. In the gate's own
# test process both are listed for measured(). In a pytest-xdist worker once pytest-cov measures there, either leaves the
# file `flag`; so does a start of any other in a process that this one forked (a child may stop its measurement to save it
# before it ends).
COV_WATCH = """\
import coverage, os, sys
def watch(flag, worker):
    starts, stops, here, begin = [], [], os.getpid(), coverage.Coverage.start
    def caller(by):  # is it pytest-cov, and is it neither that nor coverage.py itself?
        name = by.f_globals.get('__name__') or ''
        plugin = name.startswith('pytest_cov.')
        return plugin, not plugin and (not name.startswith('coverage.') or by.f_code.co_name == 'collect')
    def start(self):
        plugin, foreign = caller(sys._getframe(1))
        if os.getpid() != here:
            other = foreign
        else:
            if (plugin or not worker) and self not in (starts if worker else ()):
                starts.append(self)
            other = worker and starts and (not plugin or len(starts) > 2)  # pytest-cov itself starts two in a worker
        if other:
            open(flag, 'w').close()
        return begin(self)
    def ending(end):
        def ended(self, *args, **kwargs):
            runs = coverage.Coverage.current()
            if caller(sys._getframe(1))[1] and (self is runs or self is getattr(runs, '_data', None)) and os.getpid() == here:
                stops.append(runs)
                if worker and starts:
                    open(flag, 'w').close()
            return end(self, *args, **kwargs)
        return ended
    coverage.Coverage.start = start
    for owner, name in ((coverage.Coverage, 'stop'), (coverage.Coverage, 'erase'), (coverage.Coverage, 'load'),
                        (coverage.CoverageData, 'erase')):
        setattr(owner, name, ending(getattr(owner, name)))
    return starts, stops
"""
# Runs coverage.py with the project directory and the import roots off sys.path until coverage and pytest (and
# their dependencies) are imported, so no project file can stand in for them; then the import roots go first.
# `pytest` does what `coverage run -m pytest` does; anything else is a command of coverage.py.
# A project can measure coverage itself (pytest-cov, or a coverage.Coverage in a conftest.py). coverage.py measures
# only for the instance started last, so the gate's own data then lacks the tests. Rcov therefore notes which instance
# measures when the collection starts and in each test, COV_WATCH which others started and what was stopped, and
# RC_GATE_COVERAGE/measured.json says whose data has every test: "gate", "project" (with its data files), or null with the
# reason, and the settings file it used, for the report.
# The two never share a data file: COVERAGE_FILE names the gate's until its measurement has started, then the project's.
# Only while a multiprocessing child starts under the gate's measurement does it name the gate's again (the child reads
# it when it starts to measure).
PY_BOOT = PY_PRELUDE + f"WATCH = {COV_WATCH!r}\n" + """\
sys.path[:] = [p for p in sys.path if p not in ('', '.', os.getcwd()) and p not in R and not live(p)]
import coverage, pytest
sys.path[:0] = R
if sys.argv[1] != 'pytest':
    from coverage.cmdline import main
    sys.exit(main(sys.argv[1:]))
import glob, json, time
from multiprocessing.process import BaseProcess
D = os.environ.pop('RC_GATE_COVERAGE')
FLAG = os.path.join(D, 'another-measurement')
class Rcov:
    controller, ours, tests, stopped = None, None, [], []
    @pytest.hookimpl(tryfirst=True)
    def pytest_collection(self, session):
        found = getattr(session.config.pluginmanager.getplugin('_cov'), 'cov_controller', None)
        if getattr(found, 'cov', None) is not None:  # pytest-cov, which also gathers what pytest-xdist's workers measured
            self.controller = found
        self.ours = found.cov if self.controller else coverage.Coverage.current()
    @pytest.hookimpl(hookwrapper=True, trylast=True)
    def pytest_runtestloop(self):  # innermost: the project may stop its own measurement as soon as the last test has ended
        yield
        self.stopped = list(stops)
    def note(self, item):
        if not (self.controller and (item.get_closest_marker('no_cover') or 'no_cover' in getattr(item, 'fixturenames', ()))):
            self.tests.append(coverage.Coverage.current())
    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_call(self, item):
        self.note(item)
    @pytest.hookimpl(tryfirst=True)
    def pytest_runtest_teardown(self, item):
        self.note(item)
    @pytest.hookimpl(optionalhook=True)
    def pytest_configure_node(self, node):  # a worker of pytest-xdist, before it does anything
        try:
            if not node.gateway.spec.popen:
                raise OSError('a worker on another machine')
            node.gateway.remote_exec(WATCH + f'watch({FLAG!r}, True)').waitclose(60)
        except Exception:  # whatever it is, nobody watches this worker
            open(FLAG, 'w').close()
def settings(cov):
    return getattr(cov.config, 'config_file', None) or os.devnull
def repeatable(cov):
    # Would a report made with only the settings file leave out what this measurement's own report leaves out?
    fresh = coverage.Coverage(data_file=None, config_file=settings(cov))
    fresh.get_data()  # loads the plugins, which can add exclusions
    def has(c, name):
        return set(getattr(c.config, name, None) or ())
    if any(has(cov, n) != has(fresh, n) for n in ('exclude_list', 'exclude_also', 'partial_list', 'partial_also', 'partial_always_list')):
        return False
    # omit= and include= in code set both the measurement's list and the report's: then the data already lacks those files.
    return all(has(cov, 'report_' + n) == has(fresh, 'report_' + n)
               or not has(fresh, 'report_' + n) and has(cov, 'report_' + n) == has(cov, 'run_' + n) for n in ('omit', 'include'))
def measured(probe, gate, starts, began):
    ours = probe.ours
    if not probe.controller and not probe.tests:
        return {'by': None, 'why': 'the tests ran in other processes (pytest-xdist, for example), which the gate does '
                                   'not measure; measure them with pytest-cov (--cov in addopts)'}
    since = starts[starts.index(ours):] if ours in starts else []
    # pytest-cov itself stops and starts its measurement for a test marked no_cover
    if (not since or any(c is not ours for c in [*probe.tests, *since]) or os.path.exists(FLAG)
            or len(since) > 1 and not probe.controller or any(c is ours for c in probe.stopped)):
        return {'by': None, 'why': 'a second coverage measurement ran, or the first one was stopped, for a part of the tests, '
                                   'so none measured all of them; start only one, before the collection, and stop it in '
                                   'pytest_sessionfinish (pytest-cov does both)'}
    if ours is gate:
        return {'by': 'gate', 'settings': settings(gate)}
    theirs = probe.controller.cov if probe.controller else ours  # pytest-cov has put the data of all processes into one file
    try:
        data = os.path.abspath(theirs.get_data().data_filename())
        if os.stat(data).st_mtime >= began:
            if not repeatable(theirs):
                return {'by': None, 'why': "the project's own coverage measurement leaves out lines or files that it sets in "
                                           'its code, which a report cannot repeat; set them in its settings file'}
            files = {data}
            if not probe.controller and ('multiprocessing' in (theirs.get_option('run:concurrency') or ())
                                         or getattr(theirs.config, 'patch', None)):
                for base in (os.path.abspath(theirs.get_option('run:data_file')), os.path.join(D, 'project', '.coverage')):
                    files.update(f for f in glob.glob(glob.escape(base) + '.*') if os.stat(f).st_mtime >= began)
            return {'by': 'project', 'data': sorted(files), 'settings': settings(theirs)}
    except (coverage.CoverageException, OSError, TypeError):
        pass
    return {'by': None, 'why': "the project measured the coverage of the tests itself and left no data file"}
sys.argv[:] = [os.path.join(os.path.dirname(pytest.__file__), '__main__.py')] + sys.argv[2:]
__file__ = sys.argv[0]
os.environ['COVERAGE_RUN'] = 'true'
exec(WATCH)
starts, stops = watch(FLAG, False)
probe, gate, began = Rcov(), coverage.Coverage(), int(time.time())
gate.start()
os.environ['COVERAGE_FILE'] = os.path.join(D, 'project', '.coverage')
def start(self, begin=BaseProcess.start):
    if coverage.Coverage.current() is not gate:
        return begin(self)
    before = os.environ.get('COVERAGE_FILE', '')
    os.environ['COVERAGE_FILE'] = os.path.join(D, 'gate', '.coverage')
    try:
        return begin(self)
    finally:
        os.environ['COVERAGE_FILE'] = before
BaseProcess.start = start
code = int(pytest.main(plugins=[probe]))
try:
    gate.stop()
    gate.save()
    said = measured(probe, gate, starts, began)
except Exception as e:  # the tests' result stands, whatever the project did to the measurement
    said = {'by': None, 'why': f'the measurement could not be read ({type(e).__name__}: {e})'}
with open(os.path.join(D, 'measured.json'), 'w') as f:
    json.dump(said, f)
sys.exit(code)
"""
# Where each named module resolves, as the tests would import it (sys.path as PY_BOOT leaves it, with the
# checkout first): {name: {"locs": [origin and package directories], "ns": namespace package}}, locs [] when it
# is not importable. find_spec runs no project code: a dotted name imports only its parent, a namespace package.
PY_ORIGIN = PY_PRELUDE + """\
import importlib.util, json
sys.path[:] = [p for p in sys.path if p not in R and not live(p)]
sys.path[:0] = R
out = {}
for n in sys.argv[1:]:
    try:
        spec = importlib.util.find_spec(n)
    except (ImportError, ValueError):
        spec = None
    locs = [] if spec is None else [x for x in [spec.origin] + list(spec.submodule_search_locations or [])
                                    if x and x not in ('built-in', 'frozen', 'namespace')]
    ns = spec is not None and spec.submodule_search_locations is not None and spec.origin in (None, 'namespace')
    out[n] = {"locs": locs, "ns": ns}
print(json.dumps(out))
"""
# sys.path of the fresh environment's interpreter, with its prefix and base prefix: the site-packages
# directories the project's distributions are looked up in, and the check that the environment's own
# site-packages come before the base interpreter's (Gate.import_origin_problem).
PY_SITE = PY_PRELUDE + """\
import json
sys.path[:] = [p for p in sys.path if p not in R and not live(p)]
print(json.dumps({"path": sys.path, "prefix": sys.prefix, "base": sys.base_prefix}))
"""
# The lockfiles the gate installs a Node project from, and the package manager each one belongs to.
NODE_LOCKS = {"package-lock.json": "npm", "npm-shrinkwrap.json": "npm", "pnpm-lock.yaml": "pnpm",
              "yarn.lock": "yarn"}
# Where the package managers keep their caches between gate runs: CONDUCTOR_RC_CACHE_DIR, else
# $XDG_CACHE_HOME/conductor-rc-gate, else ~/.cache/conductor-rc-gate; "none" gives each run an empty cache of its
# own. npm checks every package against the lockfile's integrity hash; pip checks downloads against the
# index's or the requirements file's hashes; uv checks downloads against uv.lock but trusts what is already
# unpacked in its cache, so whoever can write the cache directory is trusted like the base interpreter.
CACHE_ENV = "CONDUCTOR_RC_CACHE_DIR"
# An activated environment of the operator never reaches a project process: VIRTUAL_ENV, CONDA_PREFIX (and the
# stacked CONDA_PREFIX_<n>), CONDA_DEFAULT_ENV, PYENV_VIRTUAL_ENV, POETRY_ACTIVE, PIPENV_ACTIVE and the like are not
# in PROJECT_ENV (VIRTUAL_ENV is set to the fresh virtualenv instead), and PATH (PROJECT_HOME) is an allowlist,
# nothing else of the operator's PATH: the fresh virtualenv's bin, the checkout's node_modules/.bin, the gate's own
# tool directory (a link to each tool the gate resolved, Gate.find_tool) and SYSTEM_PATH.
ACTIVE_ENV_VARS = ("VIRTUAL_ENV", "CONDA_PREFIX", "PYENV_VIRTUAL_ENV")
# A name in .conductor/rc-gate.json's extra_tools: a bare command, no path. Each one is resolved like the gate's
# own tools (Gate.find_tool) and linked into its tool directory, so a test or build script can call it by name.
TOOL_NAME = re.compile(r"[A-Za-z0-9._+][A-Za-z0-9._+-]*")
# Files in a directory above the gate's fresh checkout that node or a package manager would use: node's require()
# and npm's script PATH look in every parent's node_modules; a parent package.json can be a Yarn workspace root
# (Yarn 1 then installs there, ignoring the committed yarn.lock), name a packageManager or set "type" for .js
# files; pnpm takes a parent pnpm-workspace.yaml as its workspace root; Yarn reads .yarnrc (yarn-path),
# .yarnrc.yml and .npmrc from every parent directory (PM_ANCESTOR_FILES); .pnp.cjs/.pnp.js are Plug'n'Play
# resolvers.
ANCESTOR_NODE_FILES = ("node_modules", "package.json", "pnpm-workspace.yaml", ".npmrc", ".yarnrc", ".yarnrc.yml",
                       ".pnp.cjs", ".pnp.js")
# The ANCESTOR_NODE_FILES only a package manager reads, not node itself: above a project they refuse only when a
# package manager it runs (Gate.node_managers) reads them (PM_ANCESTOR_FILES). The others reach any process that
# starts node, which is on every project process's PATH.
ANCESTOR_PM_FILES = ("pnpm-workspace.yaml", ".npmrc", ".yarnrc", ".yarnrc.yml")
# The ANCESTOR_PM_FILES each package manager reads from a parent directory of the project (checked with npm 11,
# pnpm 10, Yarn 1.22 and Yarn 4): npm reads only the project's .npmrc and the user and global ones; pnpm takes the
# nearest parent pnpm-workspace.yaml as its workspace root (and then reads the .npmrc beside it), but no parent
# .npmrc otherwise; Yarn 1 reads .npmrc and .yarnrc from every parent and follows a parent .yarnrc's yarn-path or
# .yarnrc.yml's yarnPath; Yarn 2 and later read .yarnrc.yml from every parent. Which Yarn runs is decided only
# when it starts (the yarn found, packageManager, those files), so a yarn project is refused all three. A package
# manager the gate cannot tell (corepack, bun) is refused all of ANCESTOR_PM_FILES.
PM_ANCESTOR_FILES = {"npm": (), "pnpm": ("pnpm-workspace.yaml",), "yarn": (".npmrc", ".yarnrc", ".yarnrc.yml")}
# A Node package manager named in a test_command, build_command or extra_tools entry, or a package.json script or
# dependency: a word of the argument (of a `sh -c` string too) or the last part of a path. The group is the name;
# PM_OF_WORD maps it to its PM_ANCESTOR_FILES key, and a name it lacks (corepack, bun, bunx) is one that cannot be
# told.
NODE_PM_WORD = re.compile(r"(?:^|[\s/;&|(`'\"])(npm|npx|pnpm|pnpx|yarn|yarnpkg|corepack|bun|bunx)(?=$|[\s;&|)`'\"])")
PM_OF_WORD = {"npm": "npm", "npx": "npm", "pnpm": "pnpm", "pnpx": "pnpm", "yarn": "yarn", "yarnpkg": "yarn"}
# Where the fresh checkout is made (Gate.checkout_parent): in the temporary directory (TMPDIR, TEMP or TMP, else
# the system's) when none of ANCESTOR_NODE_FILES that would reach the run (Gate.blocking_ancestors) is above it;
# else in $XDG_CACHE_HOME/conductor-rc-gate/checkouts or ~/.cache/conductor-rc-gate/checkouts, a directory of the
# operator's with mode 0700, so a file another local user puts in a shared /tmp cannot refuse every run. The
# private directory is only the second choice: above it is the operator's home, where a ~/.npmrc or ~/.yarnrc is
# common. The ancestor check walks up to the root wherever the checkout is: node's require() and Yarn's config and
# workspace-root lookups do not stop at a private directory either.
CHECKOUT_SUBDIR = ("conductor-rc-gate", "checkouts")
# The fixed system directories at the end of every project process's PATH.
SYSTEM_PATH = ((os.path.join(os.environ.get("SystemRoot", r"C:\Windows"), "System32"),) if os.name == "nt"
               else ("/usr/bin", "/bin", "/usr/sbin", "/sbin"))
# Entry points of the base interpreter's toolchain that get a shim in the fresh virtualenv's bin, so a bare
# `pytest` or `coverage` in a test_command or build_command runs the fresh interpreter (`python -m <module>`)
# and sees the packages installed from the lock.
TOOLCHAIN_SHIMS = {"pytest": "pytest", "py.test": "pytest", "coverage": "coverage"}
# HOME and npm's user and global config for project processes: an empty directory of the gate's own (set by
# Gate.make_checkout), so ~/.npmrc (node-options), user site-packages, ~/.config files and the like never
# reach the tests, coverage, build or scanners. PREFIX is that directory too: Yarn 1 ignores
# npm_config_globalconfig and reads <PREFIX, else node's install prefix>/etc/npmrc.
PROJECT_HOME: dict[str, str] = {}
# The process umask, read once at start-up (before any thread): the checkout's files get the modes a git
# checkout gives them, 0o777 (100755) or 0o666 less the umask.
PROCESS_UMASK = os.umask(0o077)
os.umask(PROCESS_UMASK)
# Set for every git command the gate runs and every project process: replace refs (git replace) never swap
# the commit, tree or blobs the gate reads, checks out or scans for others.
GIT_SAFE = {"GIT_NO_REPLACE_OBJECTS": "1"}
# The git of every command of the gate: check_repo puts in the path of the operator's own, found outside the project.
GIT = "git"
# Local git config that changes what git shows of the tracked files: a filter's clean side can make git status
# report a locally edited file as unchanged, and a diff textconv rewrites what `git log -p` (the secrets scan of
# the history) sees. Refused when it applies to a tracked path.
LOCAL_DRIVERS = r"^(filter\..+\.(smudge|clean|process)|diff\..+\.textconv)$"  # git config takes an ERE
# Credentials the gate itself uses. They are removed from the environment of the
# project's tests, build and scanners, which run the project's own code.
GATE_SECRETS = ("CONDUCTOR_RC_SIGNING_KEY_PASSPHRASE", "CODEHARDENER_API_KEY")

ITEMS = ("git", "clean_tree", "version", "config", "tests", "coverage", "scan_sast", "scan_secrets",
         "scan_dependencies", "secret_findings", "critical_findings", "hardening_findings", "second_review", "review_budget", "token_cap", "approved_sources", "design", "readme", "api_docs",
         "compliance_report", "artifacts", "provenance", "tag")
# Findings the gate refuses on unless the tracked .conductor/rc-gate.json lists an exception for each one:
# every secrets finding, every open CRITICAL, HIGH or MEDIUM finding, every open CRITICAL review item. Each finding has one key, printed in
# the refusal, built from a stable identity of its source:
#   sarif:<tool>:<ruleId>@<path>:<line>[:<column>][@<commit>]#<content>  a local scanner's SARIF result: the
#       rule and the exact position identify it in the tagged tree; <commit> (gitleaks' commitSha) tells copies
#       of a secret in different commits apart; <content> is the first 16 hex digits of the sha256 of the flagged
#       source lines (startLine..endLine, trailing whitespace dropped, stripped) read from the git objects of the
#       tagged commit (or of <commit>), else of the result's snippet, else of its message. So an exception
#       reviewed for one finding stops matching when different code or a different secret is flagged at the
#       same position. The hash covers only the flagged lines (at most 50): a change elsewhere, such as a taint
#       source above a flagged sink, keeps the exception; an edit above the finding moves its line and so stops
#       the exception matching (it fails closed). Fingerprint values are never used: real scanners fill them with shared values (an
#       author, an e-mail, "requires login") that would match many findings.
#   codehardener:<finding id>  a Code Hardener finding (ids are unique);
#   codehardener-group:<scanner>:<rule>:<severity>:<count>#<hash>  all Code Hardener findings of one scanner, rule and severity
#       (scripts/hardening-verdict.py, which also writes proposals for them). The hash covers their files, titles, lines and code, so it
#       holds in a later scan while they stay the same, and not for one finding more. It never waives a secret;
#   open_item:<phase>:<gate>:<id>  a review-budget open item in the run's state file, or a CRITICAL finding of a review
#       round that no later round resolved. The short form open_item:<id> works while only one of them has that id.
#   run_state:missing@<id>  no state file although the project shows a run: that one run was dropped on purpose. The
#       refusal names the id; a later run has another. Its tier is unknown then, so a scan that counts or no_scan is needed, too.
# An exception names one key, never a pattern, and gives a reason. For a critical, high or medium finding, a secret, or a run whose
# record is missing, it also needs "confirmed_by", the name of the person who decided it; without it it waives nothing. An exception whose key matches more than one
# finding is refused as bad config (it could not waive just one), unless it is no secret and the key is listed once for
# each of them (one CVE in two packages of one file; the key does not name the package); one that matches none is a note.
#   suppression:<path>[:<line>]  a scanner suppression committed in the tagged tree (SUPPRESSION_FILES,
#       SUPPRESSION_MARKS), needed only when Code Hardener, whose scanners may honour it, covers its category.
CH_GROUP = "codehardener-group:"
EXCEPTION_KEY = re.compile(r"^(?:sarif|open_item|suppression):[^*?\[\]]+$|^run_state:missing@[0-9a-f]{12}$|^codehardener:[A-Za-z0-9_.:-]+$"
                           r"|^codehardener-group:[A-Za-z0-9_.%~-]+:[A-Za-z0-9_.%~-]*:[a-z0-9_.%~-]+:[1-9][0-9]*#[0-9a-f]{16}$"
                           r"|^sarif:[^\n]+#[0-9a-f]{16}$"  # complete, so *, ? and [ are part of a file's name
                           r"|^open_item:[^:*?\[\]\n]+:[^:*?\[\]\n]+:(?![*?]+$)[^\n]+$")  # complete, too: part of the reviewer's id
# Committed scanner suppressions, by the category they hide findings in. The gate's local scans never honour
# them: gitleaks runs with the gate's own config (gitleaks' default rules without their global allowlist, which
# skips files such as *.gitleaks.toml, lock files and node_modules/), --ignore-gitleaks-allow and no
# .gitleaksignore; semgrep with --disable-nosem and --x-ignore-semgrepignore-files; trivy with an empty config
# and an empty ignore file. Code Hardener's scanners run elsewhere and may honour them, so a category Code
# Hardener covers counts only when every suppression of that category is listed as an exception; otherwise
# the local scanner runs for it.
SUPPRESSION_FILES = {"secrets": (".gitleaks.toml", ".gitleaksignore"), "sast": (".semgrepignore",),
                     "dependencies": (".trivyignore", ".trivyignore.yaml", "trivy.yaml")}
SUPPRESSION_MARKS = {"secrets": re.compile(rb"gitleaks:allow"),
                     "sast": re.compile(rb"\bnosem(?:grep)?\b", re.IGNORECASE)}
# gitleaks' default config as its binary embeds it (gitleaks_rules_config): it starts with this line.
GITLEAKS_DEFAULT_TITLE = b'title = "gitleaks config"'
# A SARIF result is CRITICAL when its security-severity (the higher one of the result's and its rule's; the CVSS-style
# score GitHub code scanning reads) is 9.0 or more, when a `severity` property or a tag says CRITICAL, or when
# semgrep's own JSON output (extra.severity, which its SARIF drops) says CRITICAL. The SARIF `level` alone
# never decides: "error" is not a severity. HIGH is found the same way: a security-severity of 7.0 or more, or the
# word HIGH, or ERROR, which is semgrep's older word for it. So is MEDIUM: 4.0 or more, the word MEDIUM or MODERATE,
# or semgrep's WARNING. A security-severity that is no number, or a negative one, states nothing; more than 10 is CRITICAL. A SAST or dependency result whose severity none of these states
# counts as CRITICAL (fail-safe); a secrets result is refused as a secret anyway.
SECURITY_SEVERITY = {"CRITICAL": 9.0, "HIGH": 7.0, "MEDIUM": 4.0}
LEVEL_OF_WORD = {"CRITICAL": "CRITICAL", "HIGH": "HIGH", "ERROR": "HIGH", "MEDIUM": "MEDIUM", "MODERATE": "MEDIUM", "WARNING": "MEDIUM"}
# The review_budget.open_items statuses the review budget writes (conductor-kernel scripts/review-budget.py;
# "reopened" and "resolved" since 0.2.16, for an extra round the operator authorized). None of them closes an
# item by itself: an item is closed only when its gate's per-finding history (review_budget.gates
# ["<phase>:<gate>"].findings) lists it resolved, and a "resolved" status without that history is refused, as is
# any other status. Since 0.5.0 blocks_run is also a must-fix of a run that went on: a closing review turns it into "resolved".
OPEN_ITEM_STATUSES = ("open", "blocks_run", "reopened")
KNOWN_OPEN_ITEM_STATUSES = OPEN_ITEM_STATUSES + ("resolved",)
# The review budget's severities (conductor-kernel scripts/review-budget.py); any other value counts as CRITICAL.
REVIEW_SEVERITIES = ("CRITICAL", "HIGH", "MEDIUM", "LOW", "INFO")
SEVERITY_WORDS = {"CRITICAL", "HIGH", "MEDIUM", "MODERATE", "LOW", "INFO", "NOTE", "WARNING", "ERROR"}
# Code Hardener findings are read page by page; every page must agree on the total. The page size is the
# server's maximum (limit 5000), so up to 5000 findings come in one page. Its API offers no stable order (pages
# are sorted by severity, then created_at, with LIMIT/OFFSET): with more findings, rows with equal timestamps
# can move between pages, the pages then do not add up, and the gate refuses (fail-safe) until a re-run reads
# them consistently.
CH_PAGE_SIZE = 5000

CATEGORY_LABEL = {"sast": "SAST", "secrets": "secrets", "dependencies": "dependency"}
# semgrep's errors for lines that it could not parse, and the percentage that may stay unread when a rule could refuse.
SEMGREP_PARSE_ERRORS = {"PartialParsing", "Syntax error", "Other syntax error"}
SEMGREP_MAX_UNREAD = 10
TAG_LIST_MAX = 50  # files that the tag message lists for one scanner; gate-result.json has them all
SEMGREP_NOT_FOR_IT = {"wrong_language", "irrelevant_rule"}  # its reasons for a skipped file that no rule is for
# What gitleaks scans: every commit of every branch and tag, and of a merge what it adds to its first parent.
GITLEAKS_LOG_OPTS = ("--full-history", "--all", "--diff-merges=first-parent")
# Files that semgrep has to have scanned at least one of, when the commit holds any.
SOURCE_FILE = re.compile(r"\.(py|[cm]?[jt]sx?|vue|go|rb|java|kt|php|cs|c|cc|cpp|rs|scala|swift)$")
# Dependency files by format, matched on the end of the path without regard to case (README lists them): those trivy reads
# versions from, and requirements files of any name, which the gate installs from and trivy does not read.
LOCK_FILES = {
    "json": (r"package-lock\.json|npm-shrinkwrap\.json|pipfile\.lock|composer\.lock|packages\.lock\.json|.*\.deps\.json"
                       r"|build\.sbt\.lock|package\.resolved|conan\.lock"),
    "toml": (r"poetry\.lock|uv\.lock|cargo\.lock|pylock(\..+)?\.toml|manifest\.toml"),
    "xml": (r"pom\.xml|packages\.config|(directory\.)?packages\.props"),
    "text": (r"requirements.*\.txt|go\.mod|yarn\.lock|pnpm-lock\.yaml|bun\.lock|gemfile\.lock|.*gradle\.lockfile"
                       r"|pubspec\.lock|mix\.lock|podfile\.lock|environment\.ya?ml")}
# How a lock file, or the manifest beside it, marks development packages.
DEV_PACKAGES = re.compile(rb'"devDependencies"|"develop":\s*\{\s*"|"dev":\s*true|\bdev: true|\bdev-dependencies\b|group\.dev\b|"packages-dev":\s*\[\s*\{')
# Code Hardener's own reasons for a scanner that had nothing to scan (NOT_APPLICABLE_REASONS in its quality-score.ts).
# Any other reason, a status other than success, or a scanner without a name proves nothing about its category.
CH_NOT_APPLICABLE = {
    "no_python_project", "no_java_project", "no_c_project", "no_rust_project", "no_matching_files", "no_web_endpoints", "no_git_repo",
    "no_llm_integration", "no_property_tests", "no_mock_files", "no_pact_contracts", "no_postman_collection", "no_policy_dir",
    "no_k8s_manifests", "no_ci_config", "no_config_files", "no_package_manifest", "no_test_config", "no_verifiable_findings"}
LOCAL_SCANNER = {"sast": "semgrep", "secrets": "gitleaks", "dependencies": "trivy"}
# Code Hardener scanner names (its scan's scannerResults[].scanner) by category: which of them prove that a category was scanned.
# The dependencies category rests on trivy alone: see _codehardener.
# Which findings are secrets is another question, and hardening-verdict.py's is_secret answers it, for more scanners than these.
CH_CATEGORY = {
    "sast": {"opengrep", "semgrep", "bandit", "gosec", "eslint-security", "pmd", "codeql", "njsscan", "brakeman"},
    "secrets": {"gitleaks", "trufflehog", "detect-secrets"},
    "dependencies": {"trivy", "grype", "osv-scanner", "npm-audit", "pip-audit", "cargo-audit",
                     "dependency-check"},
}

PY_MARKERS = ("pyproject.toml", "setup.py", "setup.cfg", "pytest.ini", "tox.ini")
LOCKFILES = ("pyproject.toml", "uv.lock", "poetry.lock", "Pipfile.lock", "package.json", "package-lock.json",
             "npm-shrinkwrap.json", "pnpm-lock.yaml", "yarn.lock", "bun.lockb")
PY_API_FRAMEWORKS = ("fastapi", "flask", "django", "starlette", "aiohttp", "falcon", "sanic", "litestar",
                     "quart", "tornado", "pyramid", "bottle", "connexion")
JS_API_FRAMEWORKS = ("express", "fastify", "koa", "@nestjs/core", "@hapi/hapi", "hapi", "hono", "restify",
                     "@trpc/server", "apollo-server", "@apollo/server", "@adonisjs/core", "loopback")
API_SPEC_NAMES = ("openapi.json", "openapi.yaml", "openapi.yml", "swagger.json", "swagger.yaml", "swagger.yml")
API_SPEC_DIRS = ("", "docs/", "doc/", "api/", "docs/api/", "spec/")
API_DOC_FILES = ("API.md", "docs/API.md", "docs/api.md", "docs/api-reference.md", "docs/API-REFERENCE.md",
                 "docs/reference/api.md", "doc/api.md")
README_NAMES = ("README.md", "README.rst", "README.txt", "README", "readme.md", "Readme.md")
README_MIN_CHARS = 200
SEMVER = re.compile(r"^(0|[1-9]\d*)\.(0|[1-9]\d*)\.(0|[1-9]\d*)$")
SCAN_ID = re.compile(r"^[A-Za-z0-9_-]{1,128}$")
DEFAULT_TIMEOUT = 1800
# Time limits (seconds) the operator may set; a value that is not a whole number of seconds is refused.
TIMEOUT_VARS = {"CONDUCTOR_RC_TEST_TIMEOUT": DEFAULT_TIMEOUT, "CONDUCTOR_RC_SCAN_TIMEOUT": DEFAULT_TIMEOUT,
                "CONDUCTOR_RC_BUILD_TIMEOUT": DEFAULT_TIMEOUT, "CONDUCTOR_RC_BPC_TIMEOUT": 900,
                "CONDUCTOR_RC_INSTALL_TIMEOUT": DEFAULT_TIMEOUT,
                # For one semgrep rule in one file (its own default is 5): a rule that times out is no complete scan.
                "CONDUCTOR_RC_SEMGREP_RULE_TIMEOUT": 600}
# Test runners whose end-of-run summary gives the number of tests that passed (runner_passed).
KNOWN_RUNNERS = "pytest, unittest, jest, vitest, mocha, node --test, TAP, ava, jasmine, rspec, cargo test, go test -v"
ANSI = re.compile(r"\x1b\[[0-9;?]*[A-Za-z]")


class Usage(Exception):
    """A usage error: exit 2."""


class Interrupted(BaseException):
    """A termination signal arrived: exit 128 + its number, after the cleanup."""

    def __init__(self, signum: int):
        super().__init__(signum)
        self.signum = signum


def _interrupted(signum: int, _frame: Any) -> None:
    raise Interrupted(signum)


def now() -> str:
    return datetime.now(timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def sha256_file(path: Path) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as fh:
        for chunk in iter(lambda: fh.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def run(argv: list[str], cwd: Path, log: Path | None = None, env: dict[str, str] | None = None,
        timeout: int = DEFAULT_TIMEOUT, stdin: bytes | None = None,
        secrets: bool = False, project: bool = False) -> tuple[int | None, str]:
    """Run argv (never through a shell). Returns (exit code or None on timeout/not found, combined output).
    The output is also written to `log` when given. The gate's own credentials (GATE_SECRETS) are passed
    only when `secrets` is true, so the project's tests, build and scanners never see them. A `project`
    process (tests, coverage, build, scanners) gets only PROJECT_ENV from the environment, with HOME and
    npm's config replaced by PROJECT_HOME, plus `env`. It gets a session of its own, without a terminal, and a
    time limit or a signal that main() catches ends its process group: its own children would run on otherwise. A
    child in a session of its own is not reached, and nothing is when the gate itself gets SIGKILL."""
    if project:
        full_env = {k: v for k, v in os.environ.items() if k in PROJECT_ENV or k.startswith("LC_")}
        full_env.update(PROJECT_HOME)
    else:
        full_env = {k: v for k, v in os.environ.items() if secrets or k not in GATE_SECRETS}
    full_env.update(env or {})
    full_env.setdefault("GIT_TERMINAL_PROMPT", "0")
    full_env.update(GIT_SAFE)
    try:
        group = project and os.name != "nt"
        with subprocess.Popen(argv, cwd=str(cwd), env=full_env, start_new_session=group,
                              stdin=subprocess.DEVNULL if stdin is None else subprocess.PIPE,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT) as proc:
            try:
                out = proc.communicate(stdin, timeout=timeout)[0].decode("utf-8", "replace")
            except BaseException:
                if group:
                    with contextlib.suppress(ProcessLookupError, PermissionError):
                        os.killpg(proc.pid, signal.SIGKILL)
                proc.kill()
                raise
        rc: int | None = proc.returncode
    except subprocess.TimeoutExpired as exc:
        rc, out = None, (exc.stdout or b"").decode("utf-8", "replace") + f"\n[rc-gate] timed out after {timeout}s\n"
    except OSError as exc:
        rc, out = None, f"[rc-gate] could not run {argv[0]}: {exc}\n"
    if log is not None:
        log.write_text(f"$ {' '.join(argv)}\n{out}", encoding="utf-8")
    return rc, out


def git(root: Path, *args: str) -> tuple[int | None, str]:
    rc, out = run([GIT, "-c", "core.quotepath=off", *args], root, timeout=300)
    return rc, out


def own_line(command: str) -> str:
    """A command for the reader, on a line that holds nothing else (see tidy)."""
    return f"\n    {command}\n"


def git_line(root: Path, args: str) -> str:
    return own_line(f"git -C {shlex.quote(str(root))} {args}")


def tidy(text: str) -> str:
    """`text` without the punctuation that a sentence leaves around a command's own line."""
    return re.sub(r"(\n    [^\n]+\n)(?:[;,.)]+(?=\s|$))? *", r"\1", text).rstrip()


def git_out(root: Path, *args: str) -> str | None:
    """stdout of a git command, without stderr noise, or None on failure."""
    rc, out = git_io(root, *args)
    return out if rc == 0 else None


def git_io(root: Path, *args: str, stdin: bytes | None = None, errors: str = "replace") -> tuple[int | None, str]:
    """(exit code or None when git could not run, stdout) of a git command, with `stdin` as its input.
    `errors="surrogateescape"` keeps paths that are not UTF-8 byte-exact (os.fsencode undoes it)."""
    try:
        proc = subprocess.run([GIT, "-c", "core.quotepath=off", *args], cwd=str(root), input=stdin,
                              stdin=subprocess.DEVNULL if stdin is None else None,
                              stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, timeout=300,
                              env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **GIT_SAFE})
    except (OSError, subprocess.TimeoutExpired):
        return None, ""
    return proc.returncode, proc.stdout.decode("utf-8", errors)


def read_json(path: Path) -> Any:
    try:
        return json.loads(path.read_text(encoding="utf-8"))
    except (OSError, ValueError, UnicodeDecodeError):
        return None


def scrub_url(url: str) -> str:
    """A remote URL without credentials: the userinfo (everything before the last '@' of the authority),
    the query string and the fragment of a scheme URL are dropped. scp-style `user@host:path` remotes
    carry no secret and are returned as they are."""
    url = url.strip()
    m = re.match(r"^([a-zA-Z][a-zA-Z0-9+.-]*)://([^/?#]*)([^?#]*)", url)
    if not m:
        return url.split("?", 1)[0].split("#", 1)[0]
    scheme, authority, path = m.groups()
    return f"{scheme}://{authority.rsplit('@', 1)[-1]}{path}"


def rel(root: Path, path: Path) -> str:
    try:
        return path.relative_to(root).as_posix()
    except ValueError:
        return str(path)


# What conductor-kernel's record-run.py keeps in .conductor/runs/ (its .gitignore hides the folder from git).
NON_DEV_DOMAINS = ("soc", "clue", "clue-soc")  # conductor-kernel's gate-contract.json, known_non_dev_domains
RECORDED_RUNS = re.compile(r"^\.conductor/runs/(?:\.gitignore|design\.lock|[a-z][a-z0-9_-]{0,31}\.(?:json|out)|design-[0-9a-f]{16}\.out)$")


def kernel_script(name: str) -> Path | None:
    """scripts/<name> of the kernel CONDUCTOR_KERNEL_ROOT names, else of the installed one: a local copy first, then the
    newest version in the plugin cache (the order of the conductor's prompts)."""
    if root := os.environ.get("CONDUCTOR_KERNEL_ROOT"):
        return Path(root) / "scripts" / name
    plugins = Path(os.environ.get("CLAUDE_CONFIG_DIR") or os.path.expanduser("~/.claude")) / "plugins"

    def version(path: Path) -> list[int]:
        return [int(n) for n in re.match(r"[0-9.]*", path.parents[1].name).group().split(".") if n]
    cached = sorted(plugins.glob(f"cache/*/conductor-kernel/*/scripts/{name}"), key=version, reverse=True)
    return next((p for p in (plugins / "local" / "conductor-kernel" / "scripts" / name, *cached) if p.is_file()), None)


def load_script(name: str, path: Path) -> Any:
    """A script of the kernel as a module; no bytecode is written beside it."""
    written, sys.dont_write_bytecode = sys.dont_write_bytecode, True
    try:
        spec = importlib.util.spec_from_file_location(name, path)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        return module
    finally:
        sys.dont_write_bytecode = written


def exempt(path: str) -> bool:
    """True for a file the clean-tree check ignores: a state file, a file the gate writes, or a file of the
    conductor's cache, each by name. Any other file in IGNORED_DIRS counts like a file anywhere else."""
    return path in IGNORED_FILES or bool(GATE_OUTPUT.fullmatch(path) or CONDUCTOR_CACHE.fullmatch(path)
                                         or RECORDED_RUNS.fullmatch(path))


def inside(root: Path, path: Path) -> bool:
    """True when path is under root and no component between root and path is a symbolic link, so
    reading or writing it can never reach outside the project. The path itself need not exist."""
    try:
        parts = path.relative_to(root).parts
    except ValueError:
        return False
    cur = root
    for part in parts:
        if part in ("..", ""):
            return False
        cur = cur / part
        if cur.is_symlink():
            return False
    return True


def write_new(root: Path, path: Path, data: bytes) -> None:
    """Create path (it must not exist) under root without following a link anywhere on the way."""
    if not inside(root, path):
        raise OSError(f"{rel(root, path)} is not a plain path inside the project")
    fd = os.open(path, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0), 0o600)
    with os.fdopen(fd, "wb") as fh:
        fh.write(data)


# How a verdict of gemini_validations[] is named in the evidence; an ERROR is no validation.
VERDICTS = {"PASS": "PASS", "PARTIAL": "PARTIAL", "FAIL": "FAIL", "ERROR": "no verdict (ERROR)"}
STEP_KEYS = ("agent_validated", "phase", "step")  # a repeated validation has the same ones as the one it repeats
UNKNOWN_VERDICT = "unknown verdict"


def one_line(value: Any) -> str:
    """Foreign text for one line of a message: printable characters only, at most 200."""
    text = " ".join("".join(c if c.isprintable() else " " for c in str(value)).split())
    return text if len(text) <= 200 else text[:199] + "…"


def step_text(value: Any, numbers: bool) -> str:
    """A part of STEP_KEYS as text, so that 4 and "4" are the same phase; "" for what names none. So does a number with a
    decimal point: JSON reads step 4.10 as 4.1, which is another step."""
    if numbers and type(value) is int:
        return str(value)
    return value if isinstance(value, str) and value.strip() else ""


def shown(paths: list[str]) -> str:
    # A line break in a name must not start a line of its own, where a command is expected.
    return ", ".join(printable(p) for p in paths[:10]) + (f" (+{len(paths) - 10} more)" if len(paths) > 10 else "")


class Gate:
    def __init__(self, root: Path, version_arg: str | None):
        self.root = root
        self.version_arg = version_arg
        self.missing: list[dict[str, str]] = []
        self.notes: list[str] = []
        self.checks: dict[str, Any] = {}
        self.byproducts: list[Path] = []
        self.artifacts: list[Path] = []
        self.commit: str | None = None
        self.version: str | None = None
        self.tag: str | None = None
        self.out: Path | None = None
        self.started = now()
        # The run's state (RunState), read once in check_repo.
        self.state: dict[str, Any] | None = None
        self.state_file = STATE_FILE
        self.state_problem: str | None = None
        self.state_missing: str | None = None
        self.state_other: dict[str, Any] | None = None
        self.dropped: dict[str, Any] | None = None  # the exception that a person wrote for the run whose record is missing
        self.config: dict[str, Any] = {}
        self.unread_no_scan = False  # no_scan is there, and an error elsewhere in the settings keeps it from being read
        self.timeouts: dict[str, int] = {}
        self.tree_before: set[str] = set()
        # The fresh checkout of the commit being tagged, where the tests, scans and build run (make_checkout).
        self.work = root
        self.checkout_tmp: Path | None = None
        self.ancestors_before: set[str] = set()
        # The blocking ANCESTOR_NODE_FILES above the temporary directory when the checkout had to be made in the
        # private directory instead (checkout_parent), named again if that one has some too.
        self.ancestors_elsewhere: list[str] = []
        # Files at the top of the commit being tagged (make_checkout), for node_managers before the checkout exists.
        self.committed_top: set[str] = set()
        # path -> (mode, object id) of every file written into the checkout, for recheck_tree.
        self.materialised: dict[str, tuple[str, str]] = {}
        self.object_format = "sha1"
        # Paths in the checkout the run is expected to write: the coverage report the gate reads, the artifacts.
        self.expected_outputs: list[str] = []
        # Committed scanner suppressions by category (SUPPRESSION_FILES, SUPPRESSION_MARKS): exception keys.
        self.suppressions: dict[str, list[str]] = {c: [] for c in SUPPRESSION_FILES}
        self.suppression_findings: list[dict[str, Any]] = []
        self.git_common: Path | None = None
        # The fresh virtualenv a Python project's dependencies are installed into, its interpreter, and the
        # package manager (name, executable) a Node project's are installed and tested with (install_dependencies).
        self.venv: Path | None = None
        self.py: str | None = None
        self.node_pm: tuple[str, str] | None = None
        # The tools the gate resolved (find_tool), those found only inside an environment it does not use, and the
        # directory of links to them that is the only part of the operator's PATH project processes see.
        self.tools: dict[str, str | None] = {}
        self.tool_shadowed: dict[str, tuple[str, str]] = {}
        self.toolbin: Path | None = None
        self.tool_dirs: list[str] = []
        self._blobs: dict[tuple[str, str], list[str] | None] = {}

    def miss(self, item: str, detail: str) -> None:
        assert item in ITEMS, item
        self.missing.append({"item": item, "detail": tidy(detail)})

    # ---------- repository, version, evidence directory ----------

    def check_repo(self) -> bool:
        global GIT
        own = self.find_tool("git")
        if own is None:
            self.miss("git", self.tool_missing("git", "git was not found on PATH"))
            return False
        GIT = own
        top = git_out(self.root, "rev-parse", "--show-toplevel")
        if top is None:
            self.miss("git", f"{self.root} is not a git repository")
            return False
        if Path(top.strip()).resolve() != self.root:
            self.miss("git", f"{self.root} is not the top of its git repository ({top.strip()} is)")
            return False
        head = git_out(self.root, "rev-parse", "--verify", "HEAD^{commit}")
        if head is None:
            self.miss("git", "the repository has no commit to tag")
            return False
        self.commit = head.strip()
        # Not before GIT is the gate's own choice: git's history decides whether a run is missing.
        self.state, self.state_file, self.state_problem, self.state_missing, self.state_other = read_state(self.root, self.commit)
        if not names_run(self.state) and not self.state_problem:
            self.notes.append("no state file of a Conductor run found, so no review budget was checked. In a clone, this gate only sees what "
                              "git holds. Commit the state file, or run the gate where the run took place. A "
                              f"{STATE_FILES[1]} that an earlier commit had is not looked for, because other tools use that name")
        for name in STATE_FILES if not self.state_problem else ():
            if name != self.state_file and os.path.lexists(self.root / name):
                self.notes.append(f"{name} names no run ({', '.join(RUN_KEYS)}), so it was not judged")
        flags = git_out(self.root, "ls-files", "-v", "-z")
        if flags is None:
            self.miss("git", "git ls-files -v failed")
            return False
        # Lowercase tag: assume-unchanged; S: skip-worktree. Either makes git status ignore local edits.
        hidden = [e[2:] for e in flags.split("\0") if len(e) > 2 and (e[0].islower() or e[0] == "S")]
        if hidden:
            self.miss("clean_tree", f"index entries flagged skip-worktree or assume-unchanged hide local edits from "
                                    f"git status: {shown(hidden)}; commit or drop the edits after clearing the flags:"
                                    + git_line(self.root, "update-index --no-skip-worktree --no-assume-unchanged <file>"))
        if not self.check_local_git():
            return False
        tree = self._tree()
        if tree is None:
            self.miss("git", "git status or git ls-files failed")
            return False
        dirty, stray = tree
        self.tree_before = set(dirty) | set(stray)
        if os.path.lexists(self.root / ROUND_FINDINGS):
            self.miss("clean_tree", f"a review round was not recorded, or the review ended with a stop ({ROUND_FINDINGS} is there): record it, or delete the file if it was")
            dirty, stray = ([p for p in paths if p != ROUND_FINDINGS] for paths in tree)
        beside = [p for p in dirty if p.startswith(OUTBOX_BESIDE) and os.path.lexists(self.root / p)]
        dirty = [p for p in dirty if p not in beside]
        lock = OUTBOX_BESIDE + "lock"
        queues = [p for p in beside if p != lock]
        if queues:
            self.miss("clean_tree", f"the audit emitter left {shown(queues)} beside the state file, which it does when it cannot write .conductor-cache/: "
                                    "do not commit or delete it, because it can hold events that were not sent. Make .conductor-cache/ writable: the queue then "
                                    "goes by itself on the next write of the state file with the audit sink switched on. If it stays, tell the operator")
        if lock in beside:
            self.miss("clean_tree", f"the audit emitter left {lock} beside the state file, which it does when it cannot write .conductor-cache/: "
                                    "it holds no events. Make .conductor-cache/ writable, then delete it once no other " + OUTBOX_BESIDE + "* file is there")
        closed = ask_git(self.root, "ls-files", "--others", "--ignored", "--exclude-standard", "--", *IGNORED_DIRS, *BPC_INPUTS)[1]
        if closed:  # for a folder that it cannot open git only warns, and lists none of the files in it
            self.miss("clean_tree", f"the ignored files cannot all be listed: {closed}; a folder that is named there has to be readable")
        if dirty:
            states = " and ".join(p for p in dirty if p in STATE_FILES and not self.same_run(p))
            index = (git_out(self.root, "diff", "--cached", "--name-only", "--no-renames", "-z") or "").split("\0")
            unstage = " ".join(p for p in dirty if p in STATE_FILES and p in index and self.same_run(p))
            no_id = " and ".join(p for p in dirty if p in STATE_FILES and (self.root / p).is_file() and self.run_without_id(p))
            self.miss("clean_tree", f"uncommitted changes would not be in the tagged commit: {shown(dirty)}; commit them" + (
                f". The commit's run is not the one that {states} shows now, if it is there at all: commit the removal of {states}, or "
                "bring it back; the state file of a new run has to be committed" if states else "") + (
                f". But do not commit {unstage}, which would void a Code Hardener scan: run{git_line(self.root, f'restore --staged {unstage}')}Not staged, "
                "it may differ" if unstage else "") + (
                f". {no_id} of the commit has no id of its run ({', '.join(RUN_KEYS[:3])}), so nothing shows that the run is the same: "
                f"commit an `initiated_at` in {no_id} once, and scan again after that" if no_id else ""))
        if stray:
            self.miss("clean_tree", f"ignored files that are not in the tagged commit can still reach the run (bpc "
                                    f"report reads .conductor/ and compliance-evidence/): {shown(stray)}; delete them "
                                    "(or commit them)")
        stopped = self.stopped_checkpoints()
        if stopped is None:
            self.miss("git", "git rev-parse failed")
        elif stopped:
            self.miss("clean_tree", stopped)
        return True

    def stopped_checkpoints(self) -> str | None:
        """Why a checkpoint of the hardening loop (scripts/hardening-checkpoint.py) that did not end with a result holds up a
        release from this worktree; "" when there is none, None when git fails."""
        places = git_out(self.root, "rev-parse", "--absolute-git-dir", "--git-common-dir")
        if places is None:
            return None
        own, common = places.split("\n")[:2]
        script = Path(__file__).resolve().parent / "hardening-checkpoint.py"
        if not os.access(script, os.R_OK):
            return f"{script} is missing or cannot be read, so stopped checkpoints of the hardening loop cannot be looked for: install the plugin again"
        spec = importlib.util.spec_from_file_location("hardening_checkpoint", script)
        module = importlib.util.module_from_spec(spec)
        spec.loader.exec_module(module)
        log = module.Log(os.path.realpath(self.root / common), own)
        try:
            found = list(log.stopped())
        except module.NoRecord as why:
            found = [f"unknown, because {why}"]
        except (OSError, ValueError) as why:
            found = [f"unknown, because the list {log.path} cannot be used ({why})"]
        if not found:
            return ""
        return ("a checkpoint of the hardening loop was stopped, or is still at work, so uncommitted files may not be as they were: "
                f"{shown(found)}. Run" + own_line(f"python3 {shlex.quote(str(script))} {shlex.quote(str(self.root))} --before") + "It says what "
                "differs, how to get it back and how to go on; it also makes up for an interrupted index step")

    def check_local_git(self) -> bool:
        """Refuse replace refs and grafts (they swap the history git shows), and filter or textconv drivers in
        the repository's own config (.git/config, config.worktree) that apply to a tracked path. False when git
        cannot answer."""
        rc, refs = git_io(self.root, "for-each-ref", "--format=%(refname)", "refs/replace/")
        common = git_out(self.root, "rev-parse", "--git-common-dir")
        if rc != 0 or common is None:
            self.miss("git", "git for-each-ref or git rev-parse failed")
            return False
        replaced = refs.split()
        if replaced:
            self.miss("git", f"replace refs swap objects for others ({shown(replaced)}); the gate reads the real "
                             "objects, but refuses while they exist: delete them:" + git_line(self.root, "replace -d <object>"))
        self.git_common = (self.root / common.strip()).resolve()
        if (self.git_common / "info" / "grafts").exists():
            self.miss("git", "the repository has an info/grafts file, which rewrites the history git shows; "
                             "remove it")
        drivers: dict[tuple[str, str], str] = {}
        for scope in ("--local", "--worktree"):
            rc, out = git_io(self.root, "config", "--includes", scope, "--get-regexp", LOCAL_DRIVERS)
            if rc not in (0, 1):
                if scope == "--worktree":
                    continue  # older git without --worktree: --local already covered the file it reads
                self.miss("git", f"git config {scope} failed (exit {rc})")
                return False
            for line in out.splitlines():
                key = line.split(None, 1)[0]
                kind, rest = key.split(".", 1)
                drivers[(kind, rest.rsplit(".", 1)[0])] = key
        if not drivers:
            return True
        rc, tracked = git_io(self.root, "ls-files", "-z", errors="surrogateescape")
        rc2, attrs = git_io(self.root, "check-attr", "-z", "--stdin", "filter", "diff",
                            stdin=os.fsencode(tracked) if rc == 0 else b"", errors="surrogateescape")
        if rc != 0 or rc2 != 0:
            self.miss("git", "git ls-files or git check-attr failed")
            return False
        fields = attrs.split("\0")
        used: dict[str, list[str]] = {}
        for i in range(0, len(fields) - 2, 3):
            path, attr, value = fields[i:i + 3]
            if (attr, value) in drivers:
                used.setdefault(drivers[(attr, value)], []).append(path)
        if used:
            self.miss("git", "the repository's own git config sets drivers that change what git shows of tracked "
                             "files (a clean filter can hide local edits from git status; a diff textconv hides "
                             "content from the secrets scan of the history): "
                             + "; ".join(f"{k} for {shown(v)}" for k, v in sorted(used.items()))
                             + "; remove them from .git/config:" + git_line(self.root, "config --local --remove-section <section>"))
        return True

    def reachable_ignored(self, path: str) -> bool:
        """True for an ignored path (as `git ls-files --others --ignored --directory` prints it) that can still
        reach the run, so it is refused: one in the gate's own directories or bpc's inputs, unless exempt by
        name. The tests, scans and build use a fresh checkout with freshly installed dependencies, so no other
        ignored file of the working tree reaches them."""
        return not exempt(path) and path.startswith(IGNORED_DIRS + BPC_INPUTS)

    def same_run(self, name: str) -> bool:
        """Does the state file in the folder name the run that the commit's names? Each id that both have is equal, and there is one:
        a run can get another id later. Not when one of the files cannot be read."""
        held, why = ask_git(self.root, "cat-file", "blob", f"{self.commit}:{name}")
        try:
            here = run_ids(json.loads((look(self.root, name) or b"").decode("utf-8-sig")))
            there = run_ids(json.loads("\n".join(held).lstrip("\ufeff"), strict=False))  # splitlines also splits inside a text
        except (OSError, ValueError, AttributeError, RecursionError):
            return False
        both = here.keys() & there.keys()
        return not why and bool(both) and all(here[k] == there[k] for k in both)

    def run_without_id(self, name: str) -> bool:
        """Does the commit's state file name a run without any id? Only for the advice in a refusal."""
        held, why = ask_git(self.root, "cat-file", "blob", f"{self.commit}:{name}")
        try:
            state = json.loads("\n".join(held).lstrip("\ufeff"), strict=False)
        except (ValueError, RecursionError):
            return False
        return not why and names_run(state) and not run_ids(state)

    def _tree(self) -> tuple[list[str], list[str]] | None:
        """(uncommitted paths, ignored paths) the gate does not accept, or None when git fails."""
        status = git_out(self.root, "-c", "core.fsmonitor=false", "status", "--porcelain=v1", "-z", "--no-renames", "--untracked-files=all")
        if status is None:
            return None
        dirty: list[str] = []
        for code, path in ((e[:2], e[3:]) for e in status.split("\0") if len(e) > 3):
            # A state file that the commit has may only go on with its run: the tag is on the commit, whose findings count.
            held = path in STATE_FILES and code not in ("??", " A", "A ", "AM", "AD")
            if not exempt(path) or held and not (code == " M" and self.same_run(path)):
                dirty.append(path)
        ignored = git_out(self.root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--directory")
        # In IGNORED_DIRS and BPC_INPUTS every ignored file is listed on its own, so an ignored directory there is
        # never accepted whole for the files the gate writes into it.
        inner = git_out(self.root, "ls-files", "-z", "--others", "--ignored", "--exclude-standard", "--",
                        *IGNORED_DIRS, *BPC_INPUTS)
        if ignored is None or inner is None:
            return None
        listed = [p for p in ignored.split("\0") if p and not p.startswith(IGNORED_DIRS + BPC_INPUTS)]
        listed += [p for p in inner.split("\0") if p]
        return dirty, [p for p in listed if self.reachable_ignored(p)]

    def recheck_tree(self, after: str) -> None:
        """Refuse when the run so far moved HEAD, changed a tracked file of the project, changed or removed a
        file of the checkout, or left a new file in the project that the gate does not accept, or in the
        checkout that the commit's .gitignore does not ignore and the gate did not ask for: its evidence would
        not be of the tagged commit."""
        head = git_out(self.root, "rev-parse", "--verify", "HEAD^{commit}")
        if head is None or head.strip() != self.commit:
            self.miss("clean_tree", f"HEAD moved during the {after}; it is no longer {self.commit}")
            return
        tree = self._tree()
        if tree is None:
            self.miss("git", f"git status or git ls-files failed after the {after}")
            return
        if self.work != self.root:
            changes = self._checkout_changes()
            if changes is None:
                self.miss("git", f"git check-ignore failed while checking the checkout after the {after}")
                return
            edited, untracked = changes
            if edited:
                self.miss("clean_tree", f"the {after} changed or removed files of the checked-out commit, so the rest "
                                        f"of its evidence is not of that commit: {shown(edited)}")
            if untracked:
                self.miss("clean_tree", f"the {after} left files in the checkout that are not in the commit and that "
                                        f"its .gitignore does not ignore, so the rest of its evidence is not of that "
                                        f"commit: {shown(untracked)}")
        new = [p for p in tree[0] + tree[1] if p not in self.tree_before]
        if new:
            self.miss("clean_tree", f"the {after} changed the working tree, so its evidence is not of the tagged "
                                    f"commit: {shown(new)}")
        created = self.ancestors_created()
        if created:
            self.miss("clean_tree", f"the {after} created {shown(created)} in a directory above the gate's fresh "
                                    "checkout, where node and the package managers would use it")
            self.ancestors_before.update(created)

    def ancestors_created(self) -> list[str]:
        """ANCESTOR_NODE_FILES entries above the fresh checkout that were not there before the install."""
        if self.checkout_tmp is None or self.work is None or self.work == self.root:
            return []
        return [p for p in ancestor_node_files(self.work) if p not in self.ancestors_before]

    def _checkout_changes(self) -> tuple[list[str], list[str]] | None:
        """(files written into the checkout that no longer hold the committed bytes, new files that are neither
        ignored by the commit's .gitignore files nor expected outputs), or None when git fails."""
        edited = [path for path, (mode, oid) in sorted(self.materialised.items())
                  if self._blob_id(self.work / path, mode) != oid]
        # node_modules/ directories (at any depth: workspaces) are the package manager's install, trusted as
        # installed; a committed file inside one is still checked through self.materialised.
        new: list[str] = []
        for dirpath, dirnames, filenames in os.walk(self.work):
            here = Path(dirpath)
            top = here == self.work
            for name in filenames + [d for d in dirnames if (here / d).is_symlink() and d != "node_modules"]:
                path = (here / name).relative_to(self.work).as_posix()
                if not (top and name == ".git") and path not in self.materialised:
                    new.append(path)
            dirnames[:] = [d for d in dirnames if not (top and d == ".git") and d != "node_modules"
                           and not (here / d).is_symlink()]
        new = [p for p in new if not any(p == e or p.startswith(e.rstrip("/") + "/") for e in self.expected_outputs)]
        if not new:
            return edited, []
        # The commit's ignore rules: the project's .gitignore files (the clean tree holds the committed ones),
        # not the checkout's, which the run could have added to; no user-wide excludes file.
        rc, out = git_io(self.root, "-c", f"core.excludesFile={self.checkout_tmp / 'no-hooks' / 'none'}",
                         "check-ignore", "--no-index", "-z", "--stdin",
                         stdin=b"".join(os.fsencode(p) + b"\0" for p in new), errors="surrogateescape")
        if rc not in (0, 1):
            return None
        ignored = set(out.split("\0"))
        return edited, [p for p in new if p not in ignored]

    def _blob_id(self, p: Path, mode: str) -> str | None:
        """The git object id of the file at p as a blob (a link: its target), or None when it is gone or is not
        the kind of file the mode says."""
        try:
            if mode == "120000":
                data = os.fsencode(os.readlink(p))
            elif p.is_symlink() or not p.is_file():
                return None
            else:
                data = p.read_bytes()
        except OSError:
            return None
        return hashlib.new(self.object_format, b"blob %d\0" % len(data) + data).hexdigest()

    def checkout_parent(self) -> str | None:
        """The directory the fresh checkout is made in (CHECKOUT_SUBDIR): None, the temporary directory, when no
        blocking ancestor file is above it; else the private directory, when it can be used (private_checkout_dir)
        and has none above it. When both have some, the private one, and install_dependencies refuses naming the
        files above each. Each switch, and a private directory that cannot be used, is a note."""
        temp = tempfile.gettempdir()
        dirty = self.blocking_ancestors(ancestor_node_files(Path(temp) / "rc-gate-checkout-"))
        if not dirty:
            return None
        private = self.private_checkout_dir()
        if private is None:
            return None
        self.ancestors_elsewhere = dirty
        if not self.blocking_ancestors(ancestor_node_files(private / "rc-gate-checkout-")):
            self.notes.append(f"the fresh checkout was made in {private}, not the temporary directory {temp}: "
                              f"{shown(dirty)} is above it, where node or a package manager would read it")
        return str(private)

    def private_checkout_dir(self) -> Path | None:
        """$XDG_CACHE_HOME/conductor-rc-gate/checkouts or ~/.cache/conductor-rc-gate/checkouts, created with mode
        0700 and owned by this user; None, with a note, when it cannot be."""
        xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
        d = (Path(xdg) if xdg else Path.home() / ".cache").joinpath(*CHECKOUT_SUBDIR)
        try:
            if not hasattr(os, "getuid"):
                raise OSError("the owner of a directory cannot be checked on this system")
            d.mkdir(mode=0o700, parents=True, exist_ok=True)
            st = d.stat()
            if st.st_uid != os.getuid():
                raise OSError(f"it is owned by uid {st.st_uid}, not this user")
            if st.st_mode & 0o077:
                d.chmod(0o700)
        except OSError as e:
            self.notes.append(f"the private checkout directory {d} could not be used ({e}), so the fresh checkout "
                              "stays in the temporary directory")
            return None
        return Path(os.path.realpath(d))

    def make_checkout(self) -> bool:
        """Write the commit being tagged into a fresh worktree outside the project, where the tests, scans and
        build run: no local edit, index flag, ignored or untracked file of the project's working tree can reach
        them. The worktree is added without a checkout (repository hooks off), its index is read from the
        commit, and every file is written from the raw committed object (git cat-file), each hashed against its
        id: no smudge, clean or process filter, line-ending conversion or attribute runs, so the files are
        exactly the committed bytes, with their committed modes and links (a Git LFS file stays its pointer).
        A commit with submodules is refused: their content is not in the commit. Nothing of the operator's
        .venv/, venv/ or node_modules/ is used: install_dependencies installs into the checkout. Also creates
        the empty HOME of PROJECT_HOME."""
        assert self.commit is not None
        rc, listing = git_io(self.root, "ls-tree", "-r", "-z", "--full-tree", self.commit, errors="surrogateescape")
        fmt = (git_out(self.root, "rev-parse", "--show-object-format") or "sha1").strip()
        if rc != 0 or fmt not in ("sha1", "sha256"):
            self.miss("git", f"git ls-tree of {self.commit} failed")
            return False
        self.object_format = fmt
        entries: list[tuple[str, str, str]] = []
        gitlinks: list[str] = []
        for entry in listing.split("\0"):
            if not entry:
                continue
            meta, path = entry.split("\t", 1)
            mode, kind, oid = meta.split()
            if kind == "commit":
                gitlinks.append(path)
            elif kind == "blob":
                entries.append((mode, oid, path))
        if gitlinks or any(path == ".gitmodules" for _, _, path in entries):
            self.miss("git", f"the commit has git submodules ({shown(gitlinks or ['.gitmodules'])}): their content is "
                             "not in the commit, so the gate could neither test nor scan it; it refuses rather than "
                             "skip them. Vendor the code into the repository, or remove the submodules")
            return False
        self.committed_top = {path for _, _, path in entries if "/" not in path}
        tmp = Path(tempfile.mkdtemp(prefix="rc-gate-checkout-", dir=self.checkout_parent())).resolve()
        self.checkout_tmp = tmp
        (tmp / "no-hooks").mkdir()
        home = tmp / "home"
        home.mkdir()
        # Two files: npm refuses to load one file as both its user and its global config.
        for name in ("npmrc-user", "npmrc-global"):
            (home / name).write_text("", encoding="utf-8")
        PROJECT_HOME.clear()
        PROJECT_HOME.update({"HOME": str(home), "USERPROFILE": str(home), "XDG_CONFIG_HOME": str(home / ".config"),
                             "npm_config_userconfig": str(home / "npmrc-user"),
                             "npm_config_globalconfig": str(home / "npmrc-global"), "PREFIX": str(home),
                             "PYTHONNOUSERSITE": "1"})
        work = tmp / "src"
        hooks = f"core.hooksPath={tmp / 'no-hooks'}"
        rc, out = run([GIT, "-c", hooks, "-c", "core.fsmonitor=false", "worktree", "add", "--no-checkout",
                       "--detach", "--force", str(work), self.commit], self.root, timeout=600)
        if rc != 0:
            self.miss("git", f"could not add a fresh worktree for {self.commit} (exit {rc}): {out.strip()[-200:]}")
            return False
        self.work = work
        # PATH for project processes is an allowlist: the gate's tool directory gets a link to each tool it
        # resolves (find_tool), git and node now, and python3 for the interpreter the gate runs on (its base).
        self.toolbin = tmp / "tools"
        self.toolbin.mkdir()
        for tool, found in list(self.tools.items()):
            if found:
                self._link_tool(tool, found)
        for tool in ("git", "node"):
            self.find_tool(tool)
        base = os.path.realpath(getattr(sys, "_base_executable", None) or sys.executable or "")
        if base and os.path.isfile(base) and not environment_of(os.path.dirname(base), operator_env_prefixes()):
            for tool in ("python3", "python"):
                self._link_tool(tool, base)
        self._set_path()
        rc, out = run([GIT, "-c", hooks, "read-tree", self.commit], work, timeout=600)
        if rc != 0:
            self.miss("git", f"could not read {self.commit} into the fresh worktree's index (exit {rc}): "
                             f"{out.strip()[-200:]}")
            return False
        bad = self._materialise(work, entries)
        if bad is None or bad:
            self.miss("git", f"the committed objects of {self.commit} could not all be written into the fresh "
                             f"checkout" + (f": {shown(bad)}" if bad else " (git cat-file failed)"))
            return False
        found = {c: v for c, v in self.suppressions.items() if v}
        self.checks["checkout"] = {"commit": self.commit, "files": len(entries),
                                   "files_verified": "written from the committed objects, each hashed to its id"}
        self.checks["suppressions"] = {"honoured_by_local_scans": False, "found": found}
        if found:
            self.notes.append("committed scanner suppressions are not honoured by the gate's scans: "
                              + "; ".join(f"{CATEGORY_LABEL[c]}: {shown(v)}" for c, v in found.items()))
        return True

    def _materialise(self, work: Path, entries: list[tuple[str, str, str]]) -> list[str] | None:
        """Write each (mode, object id, path) from its raw object, read with one `git cat-file --batch`, and
        record the committed scanner suppressions found on the way. Returns the paths that could not be
        written or whose object did not hash to its id, or None when git cat-file failed."""
        assert self.checkout_tmp is not None
        ids = self.checkout_tmp / "objects.txt"
        ids.write_text("".join(oid + "\n" for _, oid, _ in entries), encoding="ascii")
        bad: list[str] = []
        with open(ids, "rb") as fin:
            proc = subprocess.Popen([GIT, "cat-file", "--batch"], cwd=str(self.root), stdin=fin,
                                    stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                    env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **GIT_SAFE})
            assert proc.stdout is not None
            try:
                for mode, oid, path in entries:
                    head = proc.stdout.readline().split()
                    if len(head) == 2 and head[1] == b"missing":
                        bad.append(path)
                        continue
                    if len(head) != 3 or head[0].decode("ascii", "replace") != oid or head[1] != b"blob":
                        return None
                    data = proc.stdout.read(int(head[2]))
                    proc.stdout.read(1)
                    if hashlib.new(self.object_format, b"blob %d\0" % len(data) + data).hexdigest() != oid:
                        bad.append(path)
                        continue
                    p = work / path
                    try:
                        if not inside(work, p) or os.path.lexists(p):
                            raise OSError("not a new plain path in the checkout")
                        p.parent.mkdir(parents=True, exist_ok=True)
                        if mode == "120000":
                            os.symlink(os.fsdecode(data), p)
                        else:
                            # The modes git checkout gives: git records only the x bit; the umask applies.
                            fd = os.open(p, os.O_WRONLY | os.O_CREAT | os.O_EXCL | getattr(os, "O_NOFOLLOW", 0),
                                         (0o777 if mode == "100755" else 0o666) & ~PROCESS_UMASK)
                            with os.fdopen(fd, "wb") as fh:
                                fh.write(data)
                    except (OSError, ValueError):
                        bad.append(path)
                        continue
                    self.materialised[path] = (mode, oid)
                    if mode != "120000":
                        self._note_suppressions(path, data)
            finally:
                proc.stdout.close()
                rc = proc.wait()
        return bad if rc == 0 else None

    def _note_suppressions(self, path: str, data: bytes) -> None:
        name = path.rsplit("/", 1)[-1]
        for cat, names in SUPPRESSION_FILES.items():
            if name in names:
                self.suppressions[cat].append(f"suppression:{path}")
        for cat, mark in SUPPRESSION_MARKS.items():
            if mark.search(data):
                lines = sorted({data.count(b"\n", 0, m.start()) + 1 for m in mark.finditer(data)})
                self.suppressions[cat] += [f"suppression:{path}:{n}" for n in lines]

    def remove_checkout(self) -> None:
        """Remove the fresh checkout, its fresh environment and its worktree registration (links are removed,
        never followed)."""
        if self.checkout_tmp is None:
            return
        work = self.checkout_tmp / "src"
        if work.exists():
            git_out(self.root, "worktree", "remove", "--force", str(work))
        shutil.rmtree(self.checkout_tmp, ignore_errors=True)
        git_out(self.root, "worktree", "prune")
        self.checkout_tmp = None
        PROJECT_HOME.clear()

    def read_timeouts(self) -> bool:
        """Read TIMEOUT_VARS from the environment (unset or empty: the default). False, with the bad values
        listed under `config`, when one is not a whole number of seconds from 1 up."""
        bad = []
        for name, default in TIMEOUT_VARS.items():
            raw = os.environ.get(name, "")
            if raw == "":
                self.timeouts[name] = default
            elif re.fullmatch(r"[1-9][0-9]{0,6}", raw):
                self.timeouts[name] = int(raw)
            else:
                bad.append(f"{name}={raw[:40]!r}")
        if bad:
            self.miss("config", f"not a whole number of seconds (1 to 9999999): {', '.join(bad)}; fix or unset it")
            return False
        return True

    def load_config(self) -> None:
        """Read .conductor/rc-gate.json from the commit being tagged (git show), never from the working tree."""
        if git_out(self.root, "cat-file", "-e", f"{self.commit}:{CONFIG_FILE}") is None:
            return
        raw = git_out(self.root, "show", f"{self.commit}:{CONFIG_FILE}")
        try:
            data = json.loads(raw) if raw is not None else None
        except ValueError:
            data = None
        if not isinstance(data, dict):
            self.miss("config", f"{CONFIG_FILE} is not a JSON object")
            return
        problems = []
        for key in ("test_command", "build_command"):
            v = data.get(key)
            if v is not None and not (isinstance(v, list) and v and all(isinstance(a, str) and a for a in v)):
                problems.append(f"{key} must be a non-empty list of strings (an argv, run without a shell)")
        for key in ("coverage_report",):
            v = data.get(key)
            if v is not None and not self._inside(v):
                problems.append(f"{key} must be a relative path inside the project")
        arts = data.get("artifacts")
        if arts is not None and not (isinstance(arts, list) and arts and all(self._inside(a) for a in arts)):
            problems.append("artifacts must be a non-empty list of relative paths or globs inside the project")
        exc = data.get("exceptions")
        if exc is not None and not isinstance(exc, list):
            problems.append("exceptions must be a list")
        for i, e in enumerate(exc if isinstance(exc, list) else []):
            if not (isinstance(e, dict) and set(e) - {"confirmed_by"} == {"finding", "reason"} and isinstance(e["finding"], str)
                    and EXCEPTION_KEY.match(e["finding"]) and hardening_rule().named(e["reason"])):
                problems.append(f"exceptions[{i}] must be {{\"finding\": one exact finding key (sarif:, codehardener: "
                                "or open_item:, no wildcard, or run_state:missing@<id>), \"reason\": a reason with at least one letter or digit}")
            elif ("confirmed_by" in e or e["finding"].startswith(CH_GROUP)) and not hardening_rule().named(e.get("confirmed_by")):
                problems.append(f"exceptions[{i}] needs \"confirmed_by\": the name of the person who confirmed the reason "
                                "(scripts/hardening-verdict.py confirm writes it)")
        proposed = data.get("proposed_exceptions")
        if proposed is not None and not (isinstance(proposed, list) and all(
                isinstance(e, dict) and set(e) == {"finding", "reason"} and all(hardening_rule().named(v) for v in e.values())
                for e in proposed)):
            problems.append("proposed_exceptions must be a list of {\"finding\", \"reason\"}, the reason with at least one letter or digit, as scripts/hardening-verdict.py propose writes it")
        skip, before = data.get("no_scan"), len(problems)
        if skip is not None and not (isinstance(skip, dict) and set(skip) == {"version", "reason", "confirmed_by"} and isinstance(skip["version"], str)
                                     and SEMVER.fullmatch(skip["version"]) and all(hardening_rule().named(skip[k]) for k in ("reason", "confirmed_by"))):
            problems.append("no_scan must be {\"version\": the exact release version X.Y.Z, \"reason\", \"confirmed_by\"}, the reason and the name with at least "
                            "one letter or digit, as scripts/hardening-verdict.py confirm --no-scan writes it")
        self.unread_no_scan = skip is not None and len(problems) == before
        mc = data.get("min_coverage")
        if mc is not None and (isinstance(mc, bool) or not isinstance(mc, (int, float)) or not 0 <= mc <= 100):
            problems.append("min_coverage must be a number from 0 to 100")
        if data.get("api") is not None and not isinstance(data.get("api"), bool):
            problems.append("api must be true or false")
        extra = data.get("extra_tools")
        if extra is not None and not (isinstance(extra, list) and all(
                isinstance(t, str) and TOOL_NAME.fullmatch(t) and t.strip(".") for t in extra)):
            problems.append("extra_tools must be a list of bare command names ([A-Za-z0-9._+-]+, not starting "
                            "with '-', no path or slash), each found on PATH like the gate's own tools")
        if problems:
            self.miss("config", f"{CONFIG_FILE}: " + "; ".join(problems))
            return
        self.config, self.unread_no_scan = data, False

    @staticmethod
    def _inside(value: Any) -> bool:
        return isinstance(value, str) and bool(value) and not value.startswith(("/", "\\")) \
            and ".." not in Path(value).parts and ":" not in value

    def determine_version(self) -> None:
        source = None
        version = None
        if self.version_arg:
            version, source = self.version_arg.lstrip("v"), "--version"
        else:
            pyproject = self.work / "pyproject.toml"
            if pyproject.is_file():
                version = pyproject_version(pyproject.read_text(encoding="utf-8", errors="replace"))
                source = "pyproject.toml" if version else None
            if version is None and (self.work / "package.json").is_file():
                pkg = read_json(self.work / "package.json")
                if isinstance(pkg, dict) and isinstance(pkg.get("version"), str):
                    version, source = pkg["version"], "package.json"
        if version is None:
            self.miss("version", "no version: set [project].version in pyproject.toml or version in package.json, "
                                 "or pass --version X.Y.Z")
            return
        if not SEMVER.match(version):
            self.miss("version", f"version {version!r} from {source} is not X.Y.Z")
            return
        self.version = version
        self.checks["version"] = {"version": version, "source": source}
        if self.commit is None:
            return
        if git_out(self.root, "rev-parse", "--verify", "--quiet", f"refs/tags/v{version}") is not None:
            self.miss("version", f"v{version} is already released (tag v{version} exists); raise the version")
            return
        tags = git_out(self.root, "tag", "--list", f"v{version}-rc.*") or ""
        numbers = [int(m.group(1)) for t in tags.split()
                   if (m := re.fullmatch(re.escape(f"v{version}-rc.") + r"([1-9]\d{0,5})", t))]
        self.tag = f"v{version}-rc.{max(numbers, default=0) + 1}"

    def prepare_evidence_dir(self) -> None:
        name = self.tag or "unversioned"
        base = self.root
        try:
            for part in (".conductor", "rc", name):
                base = base / part
                if base.is_symlink():  # in a folder that is closed, this raises up to Python 3.13
                    raise Usage(f"{rel(self.root, base)} is a symbolic link; the gate writes evidence only to real "
                                f"directories inside the project")
            if base.is_dir():
                shutil.rmtree(base)  # this tag's previous, refused attempt: never part of a tag
            base.mkdir(parents=True)
        except OSError as exc:
            self.miss("clean_tree", f"{rel(self.root, base)} cannot be written ({exc.strerror}); the gate keeps its evidence there")
            if self.state_problem:  # check_findings, which says it, is not reached
                self.miss("review_budget", self.state_problem)
            return
        self.out = base

    # ---------- tests and coverage ----------

    def check_tests(self) -> None:
        assert self.out is not None
        suites: list[dict[str, Any]] = []
        if not self.install_dependencies():
            self.checks["tests"] = []
            return
        if self.config.get("test_command"):
            suites.append(self._run_configured())
        else:
            if self._is_python():
                suites.append(self._run_python())
            pkg = read_json(self.work / "package.json") if (self.work / "package.json").is_file() else None
            test_script = (pkg.get("scripts") or {}).get("test") if isinstance(pkg, dict) and \
                isinstance(pkg.get("scripts"), dict) else None
            if isinstance(test_script, str) and "no test specified" not in test_script:
                suites.append(self._run_node(pkg))
        if not suites:
            self.miss("tests", "no test suite found: no Python project (pyproject.toml, setup.py, ...), no "
                               f"package.json test script and no test_command in {CONFIG_FILE}")
            self.checks["tests"] = []
            return
        self.checks["tests"] = suites
        min_cov = self.config.get("min_coverage")
        for s in suites:
            if not s["passed"]:
                self.miss("tests", f"{s['suite']}: {s['detail']}" + (f"; log {s['log']}" if s.get("log") else ""))
            elif s.get("coverage_unknown") and min_cov is None:
                self.notes.append(f"{s['suite']}: {s['coverage_detail']}. No coverage figure is recorded")
            elif s.get("coverage_percent") is None:
                self.miss("coverage", f"{s['suite']}: {s.get('coverage_detail') or 'no coverage recorded'}")
            elif min_cov is not None and s["coverage_percent"] < min_cov:
                self.miss("coverage", f"{s['suite']}: coverage {s['coverage_percent']:.2f}% is below min_coverage "
                                      f"{min_cov}")

    def node_managers(self) -> set[str | None]:
        """The Node package managers that can run on the checkout, read from the commit: those of the committed
        lockfiles at its top (NODE_LOCKS), the one package.json's packageManager names, npm for a package.json
        with neither (the gate's install and npm test), and each one a package.json script or dependency, the
        test_command, build_command or extra_tools names (NODE_PM_WORD). None stands for one the gate cannot tell:
        corepack or bun named, a packageManager other than npm, pnpm or yarn, or a package.json that is not a JSON
        object."""
        found: set[str | None] = {NODE_LOCKS[n] for n in NODE_LOCKS if n in self.committed_top}
        words = [t for t in self.config.get("extra_tools") or [] if isinstance(t, str)]
        for key in ("test_command", "build_command"):
            words += [a for a in self.config.get(key) or [] if isinstance(a, str)]
        if "package.json" in self.committed_top:
            raw = git_out(self.root, "show", f"{self.commit}:package.json")
            try:
                pkg = json.loads(raw) if raw is not None else None
            except ValueError:
                pkg = None
            if not isinstance(pkg, dict):
                return {None}
            field = pkg.get("packageManager")
            if field is not None:
                name = field.split("@", 1)[0].strip() if isinstance(field, str) else None
                found.add(name if name in PM_ANCESTOR_FILES else None)
            elif not found:
                found.add("npm")
            scripts = pkg.get("scripts")
            words += [s for s in (scripts.values() if isinstance(scripts, dict) else ()) if isinstance(s, str)]
            for key in ("dependencies", "devDependencies", "optionalDependencies"):
                deps = pkg.get(key)
                words += list(deps) if isinstance(deps, dict) else []
        found.update(PM_OF_WORD.get(name) for w in words for name in NODE_PM_WORD.findall(w))
        return found

    def blocking_ancestors(self, ancestors: list[str]) -> list[str]:
        """The ancestor files (ancestor_node_files) that would reach the run: those node itself reads (not
        ANCESTOR_PM_FILES) for every project, and those a package manager it runs (node_managers) reads from a
        parent directory (PM_ANCESTOR_FILES; all of ANCESTOR_PM_FILES for one the gate cannot tell)."""
        read: set[str] = set()
        for manager in self.node_managers():
            read.update(ANCESTOR_PM_FILES if manager is None else PM_ANCESTOR_FILES[manager])
        return [p for p in ancestors if os.path.basename(p) not in ANCESTOR_PM_FILES or os.path.basename(p) in read]

    def _is_python(self) -> bool:
        if any((self.work / m).is_file() for m in PY_MARKERS):
            return True
        if any(self.work.glob("requirements*.txt")):
            return True
        tracked = git_out(self.work, "ls-files", "-z", "--", "*.py") or ""
        return any(re.search(r"(^|/)(test_[^/]*|[^/]*_test)\.py$", p) for p in tracked.split("\0") if p)

    def _python(self) -> str:
        """The fresh environment's interpreter (install_dependencies), else the gate's own."""
        return self.py or sys.executable or "python3"

    # ---------- dependencies, installed fresh into the checkout ----------

    def cache_dir(self) -> Path:
        """Where the package managers keep their caches between runs (CACHE_ENV)."""
        assert self.checkout_tmp is not None
        value = os.environ.get(CACHE_ENV, "").strip()
        if value == "none":
            d = self.checkout_tmp / "cache"
        elif value:
            d = Path(value).expanduser()
        else:
            xdg = os.environ.get("XDG_CACHE_HOME", "").strip()
            d = (Path(xdg) if xdg else Path.home() / ".cache") / "conductor-rc-gate"
        d.mkdir(parents=True, exist_ok=True)
        return d.resolve()

    def cache_env(self) -> dict[str, str]:
        """The package managers' cache settings for the install and the project's processes (CACHE_ENV); with
        PIP_CONFIG_FILE and UV_NO_CONFIG no pip or uv config file of the operator applies."""
        c = self.cache_dir()
        # pnpm reads its store and cache settings from npm_config_*; npm warns about them, so only for pnpm.
        pnpm = {"npm_config_store_dir": str(c / "pnpm-store"), "npm_config_cache_dir": str(c / "pnpm")} \
            if self.node_pm and self.node_pm[0] == "pnpm" else {}
        return {"npm_config_cache": str(c / "npm"), **pnpm, "YARN_CACHE_FOLDER": str(c / "yarn"),
                "YARN_GLOBAL_FOLDER": str(c / "yarn-global"), "COREPACK_HOME": str(c / "corepack"),
                "COREPACK_ENABLE_DOWNLOAD_PROMPT": "0", "UV_CACHE_DIR": str(c / "uv"), "UV_NO_CONFIG": "1",
                "PIP_CACHE_DIR": str(c / "pip"), "PIP_CONFIG_FILE": os.devnull, "PIP_NO_INPUT": "1",
                "PIP_DISABLE_PIP_VERSION_CHECK": "1", "POETRY_CACHE_DIR": str(c / "poetry")}

    def install_dependencies(self) -> bool:
        """Install the project's dependencies fresh into the checkout from its committed lockfile, so the tests and
        the build use exactly what the commit pins and nothing of the operator's .venv/, venv/ or node_modules/:
        a Python project gets a new virtualenv (_install_python), a package.json project its package manager's
        install (_install_node). The installs run in the project's environment (allowlisted variables, empty
        HOME) with the cache settings of cache_env, and may use the network; lifecycle and build scripts they
        run are the commit's own content. A refusal (no lockfile where one is needed, a missing package
        manager, a failed install, an install that changes committed files) goes under `tests`. Files the
        install adds to the checkout count as expected outputs. False when the tests cannot run."""
        info: dict[str, Any] = {}
        self.checks["install"] = info
        problems: list[str] = []
        ancestors = ancestor_node_files(self.work)
        self.ancestors_before = set(ancestors)
        ancestors = self.blocking_ancestors(ancestors)
        if ancestors:
            tried = (f", and {shown(self.ancestors_elsewhere)} is above the temporary directory it tried first"
                     if self.ancestors_elsewhere else "")
            problems.append(f"{shown(ancestors)} is in a directory above the gate's fresh checkout ({self.work})"
                            f"{tried}; node and the package managers look in every parent directory (node_modules "
                            "for require() and scripts' PATH, a package.json as a workspace root, .npmrc/.yarnrc "
                            "config), so it would reach the install or the tests: remove it, or set TMPDIR to a "
                            f"directory with none of {', '.join(ANCESTOR_NODE_FILES)} above it")
        extra: dict[str, str] = {}
        for tool in self.config.get("extra_tools") or []:
            found = self.find_tool(tool)
            if found is None:
                problems.append(self.tool_missing(tool, f"{CONFIG_FILE}'s extra_tools names {tool!r}, which is not "
                                                        "on PATH; install it, or remove it from extra_tools"))
            else:
                extra[tool] = found
        if self._is_python() and not problems:
            problems += self._install_python(info)
        if not problems and (self.work / "package.json").is_file():
            problems += self._install_node(info)
        created = self.ancestors_created()
        if created:
            problems.append(f"the dependency install created {shown(created)} in a directory above the gate's fresh "
                            "checkout, so it did not install into the checkout alone")
            self.ancestors_before.update(created)
        if not problems and info:
            changes = self._checkout_changes()
            if changes is None:
                problems.append("could not check the checkout after the dependency install (git failed)")
            else:
                edited, new = changes
                if edited:
                    problems.append(f"the dependency install changed committed files of the checkout: {shown(edited)}")
                self.expected_outputs += new
                if new:
                    info["outputs"] = new[:50]
        if extra:
            info["extra_tools"] = extra
        for p in problems:
            self.miss("tests", p)
        return not problems

    def _install_log(self, name: str, argv: list[str], env: dict[str, str]) -> tuple[bool, str]:
        """Run one install step in the checkout, its output appended to install-<name>.log. (passed, the end of
        its output)."""
        assert self.out is not None
        log = self.out / f"install-{name}.log"
        rc, out = run(argv, self.work, env=env, timeout=self.timeouts["CONDUCTOR_RC_INSTALL_TIMEOUT"], project=True)
        with open(log, "a", encoding="utf-8") as fh:
            fh.write(f"$ {' '.join(argv)}\n{out}\n")
        if log not in self.byproducts:
            self.byproducts.append(log)
        tail = error_tail(out)
        return rc == 0, (f"timed out or could not start: {tail}" if rc is None else f"exit {rc}: {tail}")

    def _install_python(self, info: dict[str, Any]) -> list[str]:
        """A new virtualenv outside the checkout, made by the gate's own interpreter with --system-site-packages
        (the base interpreter's site-packages are the toolchain: pytest, coverage, build backends; the
        environment's own site-packages come first), then the committed lock: uv.lock (uv sync --locked),
        poetry.lock (poetry install --no-root), pylock.toml (uv pip install), or requirements*.txt files that pin
        every requirement; then the checkout itself (pip install --no-deps -e) when it declares a build system
        and uv did not install it. A project that declares no dependencies needs no lock. Returns the
        refusals."""
        assert self.checkout_tmp is not None
        work = self.work
        venv = self.checkout_tmp / "venv"
        base = sys.executable or "python3"
        conda = conda_prefix()
        if conda:
            return [f"the gate runs on the python of a conda environment ({conda}), whose site-packages a fresh "
                    "virtualenv made from it would inherit, so an activated environment of the operator would reach "
                    "the tests. Until no environment is active, run" + own_line("conda deactivate") + "or run the gate with a "
                    "python3 that is not a conda environment's"]
        name = "python"
        ok, why = self._install_log(name, [base, "-m", "venv", "--system-site-packages", "--without-pip", str(venv)],
                                    {})
        if not ok:
            return [f"could not create a fresh virtualenv with {base} ({why})"]
        self.venv = venv
        self.py = str(venv / ("Scripts/python.exe" if os.name == "nt" else "bin/python"))
        # From here on every project process (installs, tests, build, scanners) runs in the fresh virtualenv.
        bindir = venv / ("Scripts" if os.name == "nt" else "bin")
        PROJECT_HOME["VIRTUAL_ENV"] = str(venv)
        self._set_path()
        env = self.cache_env()
        info["python"] = {"base_interpreter": base, "virtualenv": "fresh, outside the checkout, with the base "
                                                                  "interpreter's site-packages as its toolchain"}
        declared = python_declared_dependencies(work)
        lock = next((n for n in ("uv.lock", "poetry.lock", "pylock.toml") if (work / n).is_file()), None)
        reqs = sorted(p for p in work.glob("requirements*.txt") if p.is_file())
        installed_project = False
        if lock == "uv.lock":
            uv = self.find_tool("uv", internal=True)
            if uv is None:
                return [self.tool_missing("uv", "uv.lock is committed but uv is not installed; install uv")]
            ok, why = self._install_log(name, [uv, "sync", "--locked", "--python", self.py],
                                        {**env, "UV_PROJECT_ENVIRONMENT": str(venv)})
            installed_project = True
        elif lock == "poetry.lock":
            poetry = self.find_tool("poetry", internal=True)
            if poetry is None:
                return [self.tool_missing("poetry", "poetry.lock is committed but poetry is not installed; install "
                                                    "poetry (or commit uv.lock or pinned requirements instead)")]
            ok, why = self._install_log(name, [poetry, "install", "--no-root", "--no-interaction"],
                                        {**env, "POETRY_VIRTUALENVS_CREATE": "false"})
        elif lock == "pylock.toml":
            uv = self.find_tool("uv", internal=True)
            if uv is None:
                return [self.tool_missing("uv", "pylock.toml is committed but uv, which installs it, is not "
                                                "installed; install uv")]
            ok, why = self._install_log(name, [uv, "pip", "install", "--python", self.py, "-r", "pylock.toml"], env)
        elif reqs:
            unpinned = [p.name for p in reqs if not requirements_pinned(p, work)]
            if unpinned:
                return [f"requirements files that do not pin every requirement are not a lock: {shown(unpinned)}; "
                        "pin each with == (pip-compile --generate-hashes or uv pip compile writes such a file), or "
                        "commit uv.lock; --find-links, --index-url, --extra-index-url, -e, path and file: targets "
                        "must be http(s) URLs or relative paths inside the checkout"]
            lock = ", ".join(p.name for p in reqs)
            argv = [self.py, "-m", "pip", "install"]
            for p in reqs:
                argv += ["-r", p.name]
            ok, why = self._pip(argv, env)
        elif declared:
            return [f"the project declares dependencies ({shown(declared)}) but commits no lockfile, so the gate "
                    "cannot install exactly what it pins: commit uv.lock, poetry.lock, pylock.toml or "
                    "requirements files pinning every package with == (ideally with --hash)"]
        else:
            ok, why = True, ""
        if not ok:
            return [f"the dependency install from {lock} failed ({why}); see the install log"]
        info["python"]["lock"] = lock or "none (no dependencies declared)"
        if not installed_project and python_build_system(work):
            argv = [self.py, "-m", "pip", "install", "--no-deps", "-e", str(work)]
            backend = python_build_system(work)
            rc, _ = run([self.py, "-c", f"import {backend}"], work, env={**NO_BYTECODE, **env}, timeout=120,
                        project=True)
            if rc == 0:
                argv.insert(4, "--no-build-isolation")
            ok, why = self._pip(argv, env)
            if not ok:
                return [f"installing the checked-out project (pip install --no-deps -e .) failed ({why}); see the "
                        "install log"]
            info["python"]["project"] = "pip install --no-deps -e ."
        shims = []
        for name_, module in TOOLCHAIN_SHIMS.items():
            target = bindir / name_
            if os.name != "nt" and not os.path.lexists(target):
                target.write_text(f'#!/bin/sh\nexec "{self.py}" -m {module} "$@"\n', encoding="utf-8")
                target.chmod(0o755)
                shims.append(name_)
        if shims:
            info["python"]["toolchain_shims"] = shims
        return []

    def _pip(self, argv: list[str], env: dict[str, str]) -> tuple[bool, str]:
        """pip in the fresh virtualenv (the base interpreter's pip through its site-packages, else ensurepip)."""
        assert self.py is not None
        rc, _ = run([self.py, "-m", "pip", "--version"], self.work, env=env, timeout=120, project=True)
        if rc != 0:
            ok, why = self._install_log("python", [self.py, "-m", "ensurepip", "--default-pip"], env)
            if not ok:
                return False, f"pip is not available to the fresh virtualenv ({why})"
        return self._install_log("python", argv, env)

    def _install_node(self, info: dict[str, Any]) -> list[str]:
        """The committed lockfile picks the package manager (or package.json's packageManager when there are
        several): package-lock.json or npm-shrinkwrap.json: npm ci; pnpm-lock.yaml: pnpm install
        --frozen-lockfile; yarn.lock: yarn install --immutable (Yarn 2 and later, Plug'n'Play included) or
        --frozen-lockfile (Yarn 1). A package.json that declares no dependencies and has no lockfile needs no
        install. Returns the refusals."""
        pkg = read_json(self.work / "package.json")
        pkg = pkg if isinstance(pkg, dict) else {}
        locks = [n for n in NODE_LOCKS if (self.work / n).is_file()]
        managers = sorted({NODE_LOCKS[n] for n in locks})
        field = pkg.get("packageManager")
        wanted = field.split("@", 1)[0].strip() if isinstance(field, str) else None
        needs = [k for k in ("dependencies", "devDependencies", "optionalDependencies", "peerDependencies",
                             "workspaces") if pkg.get(k)]
        if wanted in ("npm", "pnpm", "yarn") and (locks or needs):
            if wanted not in managers:
                return [f"package.json's packageManager is {field!r} but its lockfile is not committed"
                        + (f" (found {shown(locks)})" if locks else "")]
            manager = wanted
        elif len(managers) > 1:
            return [f"more than one package manager's lockfile is committed ({shown(locks)}) and package.json names "
                    "no packageManager; keep one"]
        elif managers:
            manager = managers[0]
        elif needs:
            other = [n for n in ("bun.lockb", "bun.lock") if (self.work / n).is_file()]
            return [f"package.json declares {', '.join(needs)} but no lockfile the gate installs from is committed"
                    + (f" ({shown(other)} is not supported)" if other else "")
                    + ": commit package-lock.json (npm), pnpm-lock.yaml (pnpm) or yarn.lock (yarn)"]
        else:
            manager = wanted if wanted in ("pnpm", "yarn") else "npm"
            exe = self.find_tool(manager)
            self.node_pm = (manager, exe) if exe else None
            return []
        exe = self.find_tool(manager)
        if exe is None:
            return [self.tool_missing(manager, f"{shown([n for n in locks if NODE_LOCKS[n] == manager])} is "
                                               f"committed but {manager} is not installed")]
        if manager == "npm":
            self.find_tool("npx")
        self.node_pm = (manager, exe)
        env = {"CI": "true", **self.cache_env()}
        modules = self.work / "node_modules"
        if manager == "npm":
            argv = [exe, "ci", "--no-audit", "--no-fund"]
        elif manager == "pnpm":
            argv = [exe, "install", "--frozen-lockfile"]
        else:
            rc, out = run([exe, "--version"], self.work, env=env, timeout=300, project=True)
            m = re.match(r"\s*(\d+)\.", out or "")
            if rc != 0 or not m:
                return [f"could not tell which yarn runs here (yarn --version, exit {rc}): {out.strip()[-200:]}"]
            argv = [exe, "install", "--immutable"] if int(m.group(1)) >= 2 else \
                [exe, "install", "--frozen-lockfile", "--non-interactive"]
            if int(m.group(1)) < 2:
                modules, problem = yarn_modules_folder(self.work)
                if problem:
                    return [problem]
        ok, why = self._install_log("node", argv, env)
        if not ok:
            return [f"the dependency install ({' '.join([manager] + argv[1:])}) failed ({why}); see the install log"]
        if "--frozen-lockfile" in argv and manager == "yarn":
            # Yarn 1 does not check a workspace's package.json against yarn.lock (yarn#5840), so what it installed
            # is checked against the lock's entries.
            try:
                locked = yarn_lock_versions((self.work / "yarn.lock").read_text(encoding="utf-8"))
            except OSError:
                locked = set()
            unlocked = yarn_unlocked(self.work, locked, modules)
            if unlocked:
                return [f"yarn installed {len(unlocked)} package version(s) that yarn.lock does not pin: "
                        f"{', '.join(unlocked[:5])}{' ...' if len(unlocked) > 5 else ''} (Yarn 1's --frozen-lockfile "
                        "does not check workspaces' package.json against the lock); commit yarn.lock after this in the project's folder:" + own_line("yarn install")]
            moved = self._yarn_resolved_drift(modules)
            if moved:
                return [moved]
        info["node"] = {"package_manager": manager, "command": " ".join([manager] + argv[1:])}
        return []

    def junit_env(self) -> dict[str, str]:
        """Where a test runner leaves JUnit XML for the proof dossier; jest-junit reads its own variable."""
        assert self.out is not None
        folder = self.out / "junit"
        folder.mkdir(exist_ok=True)
        return {"CONDUCTOR_JUNIT_DIR": str(folder), "JEST_JUNIT_OUTPUT_DIR": str(folder)}

    def _run_python(self) -> dict[str, Any]:
        assert self.out is not None
        py = self._python()
        res: dict[str, Any] = {"suite": "python", "runner": "pytest under coverage.py",
                               "python": "the fresh virtualenv's python"}
        pyenv = self.python_env(drop_live=True)
        rc, _ = run([py, "-B", "-c", PY_BOOT, "--version"], self.work, timeout=120, project=True,
                    env={**NO_BYTECODE, **pyenv})
        if rc != 0:
            res.update(passed=False, detail=f"pytest and coverage are not importable by {res['python']}; install "
                                            "them in the project's environment")
            return res
        problem = self.import_origin_problem(py, pyenv, res)
        if problem:
            res.update(passed=False, detail=problem)
            return res
        log = self.out / "tests-python.log"
        # Outside the project, so that no data file is left there whatever suffix the project's settings give it.
        assert self.checkout_tmp is not None
        cov = Path(tempfile.mkdtemp(prefix="coverage-", dir=self.checkout_tmp))
        for name in ("gate", "project"):
            (cov / name).mkdir()
        env = {"COVERAGE_FILE": str(cov / "gate" / ".coverage"), "RC_GATE_COVERAGE": str(cov),
               "PYTHONDONTWRITEBYTECODE": "1", **pyenv}
        timeout = self.timeouts["CONDUCTOR_RC_TEST_TIMEOUT"]
        rc, out = run([py, "-B", "-c", PY_BOOT, "pytest", "-q", "-p", "no:cacheprovider",
                        f"--junitxml={self.junit_env()['CONDUCTOR_JUNIT_DIR']}/pytest.xml"], self.work,
                      log=log, env=env, timeout=timeout, project=True)
        self.byproducts.append(log)
        res["log"] = rel(self.root, log)
        res["exit_code"] = rc
        res["counts"] = pytest_counts(out)
        if rc == 0 and res["counts"].get("passed", 0) == 0:
            # Every test skipped (or deselected) is exit 0 to pytest, but nothing was shown to work.
            res.update(passed=False, detail=f"no test passed ({summarise_counts(res['counts']) or 'none ran'})")
        elif rc == 0:
            res.update(passed=True, detail=summarise_counts(res["counts"]) or "passed")
        elif rc == 5:
            res.update(passed=False, detail="pytest collected no tests")
        elif rc is None:
            res.update(passed=False, detail="the test run timed out or could not start")
        else:
            res.update(passed=False, detail=(summarise_counts(res["counts"]) or "failed") + f" (pytest exit {rc})")
        if rc not in (0, 1):
            return res
        self._python_coverage(res, py, env, cov)
        return res

    def _python_coverage(self, res: dict[str, Any], py: str, env: dict[str, str], cov: Path) -> None:
        """The coverage figure of the run whose data is below `cov`, and who measured it (PY_BOOT): the gate, or the
        project's own settings. When neither measured every test there is no figure, only the reason."""
        assert self.out is not None
        said = read_json(cov / "measured.json") if (cov / "measured.json").is_file() else None
        if not isinstance(said, dict):
            res["coverage_detail"] = "the test run ended before its coverage was saved"
            return
        if said.get("by") is None:
            res["coverage_unknown"] = True
            res["coverage_detail"] = f"coverage not measured: {one_line(said.get('why'))}"
            return
        data, cov_json = self.out / ".coverage", self.out / "coverage-python.json"
        for old in (data, cov_json):
            old.unlink(missing_ok=True)
        # `parallel`, `patch = subprocess` and `concurrency = multiprocessing` in the project's settings make one file per process.
        found = [Path(p) for p in said["data"]] if said["by"] == "project" else sorted((cov / "gate").iterdir())
        rcfile = f"--rcfile={said['settings']}"
        env = {**env, "COVERAGE_FILE": str(data)}
        if len(found) > 1:
            crc, cout = run([py, "-B", "-c", PY_BOOT, "combine", rcfile, *map(str, found)], self.work, env=env, timeout=300,
                            project=True)
            if crc != 0 or "Couldn't" in cout:  # coverage.py leaves out a file it cannot read, with only a warning
                res["coverage_unknown"] = True
                res["coverage_detail"] = f"coverage not measured: the data of the test processes could not be combined (run it again; end a multiprocessing pool with close() and join()): {one_line(cout.strip()[-200:])}"
                return
        elif found:
            try:
                shutil.copyfile(found[0], data)
            except OSError as exc:
                res["coverage_unknown"] = True
                res["coverage_detail"] = ("coverage not measured: the data file of the project's own measurement is gone or not "
                                          f"readable after the test run ({one_line(exc.strerror)}); keep it outside a temporary folder of the tests")
                return
        crc, cout = run([py, "-B", "-c", PY_BOOT, "json", rcfile, "-o", str(cov_json)], self.work, env=env, timeout=300,
                        project=True)
        pct = coverage_percent(cov_json) if cov_json.is_file() else None
        if pct is None:
            res["coverage_detail"] = f"coverage.py wrote no report (exit {crc}): {one_line(cout.strip()[-200:])}"
            return
        res["coverage_percent"] = pct
        res["coverage_measured_by"] = "the gate" if said["by"] == "gate" else "the project's own coverage settings"
        res["coverage_report"] = rel(self.root, cov_json)
        self.byproducts.append(cov_json)

    def import_roots(self) -> list[Path]:
        """The checkout's import roots, first on sys.path for a Python run, so the tests import the checked-out
        commit: src/ for a src layout, then the checkout itself."""
        return [r for r in (self.work / "src", self.work) if r.is_dir()]

    def python_env(self, drop_live: bool) -> dict[str, str]:
        """PYTHONPATH with the import roots; with drop_live, RC_GATE_LIVE_TREE
        too, so PY_BOOT and PY_ORIGIN drop every sys.path entry in the working tree (the gate's own pytest
        run)."""
        env = {"PYTHONPATH": os.pathsep.join(str(r) for r in self.import_roots())}
        if drop_live:
            env["RC_GATE_LIVE_TREE"] = str(self.root)
        return env

    def project_modules(self, sites: list[Path]) -> list[str]:
        """The project's module names: the top-level packages and modules in the import roots (in the checkout
        root only packages with __init__.py, and its .py modules), and those of the project's own installed
        distribution ([project].name) in `sites` (the fresh environment's site-packages and the base
        interpreter's), with the subpackages it installs inside a namespace package. Standard-library names are
        left out."""
        names: set[str] = set()
        work = self.work.resolve()
        for r in self.import_roots():
            names |= modules_in(r, require_init=r.resolve() == work)
        pyproject = self.work / "pyproject.toml"
        project = pyproject_value(pyproject.read_text(encoding="utf-8", errors="replace"), "name") \
            if pyproject.is_file() else None
        if project:
            want = re.sub(r"[-_.]+", "-", project).lower()
            for site in sites:
                for d in sorted(site.glob("*.dist-info")):
                    if re.sub(r"[-_.]+", "-", d.name[:-len(".dist-info")].split("-", 1)[0]).lower() == want:
                        names |= distribution_modules(d)
        skip = set(getattr(sys, "stdlib_module_names", ()))
        return sorted(n for n in names if n.split(".", 1)[0] not in skip and not n.startswith("__editable__"))

    def import_origin_problem(self, py: str, env: dict[str, str], res: dict[str, Any]) -> str | None:
        """Where the project's modules resolve with `env` (as the tests would import them), checked before the
        tests run: one that resolves outside the checkout and its fresh virtualenv (a stale copy in the base
        interpreter's site-packages, the working tree) means the tests would not test the commit. Also checks
        that the fresh environment's site-packages come before the base interpreter's. Returns the refusal, or
        None. A namespace package may have portions elsewhere (a dependency sharing the namespace): it needs a
        portion in the checkout or the fresh environment, and the modules in those portions are checked in its
        place, level by level. Records the import roots and the modules checked in `res`."""
        res["import_roots"] = [rel(self.work, Path(r)) or "." for r in env["PYTHONPATH"].split(os.pathsep)]
        allowed = [os.path.realpath(self.work)] + ([os.path.realpath(self.venv)] if self.venv else [])

        def in_work(x: str) -> bool:
            return any((os.path.realpath(x) + os.sep).startswith(a + os.sep) for a in allowed)

        rc, out = run([py, "-B", "-c", PY_SITE], self.work, env={**NO_BYTECODE, **env}, timeout=120, project=True)
        try:
            site_info = json.loads(out.strip().splitlines()[-1])
            paths = [str(p) for p in site_info["path"]]
            base = os.path.realpath(str(site_info["base"]))
        except (ValueError, IndexError, KeyError, TypeError):
            return f"could not read the fresh environment's sys.path (exit {rc}): {out.strip()[-200:]}"
        sites = [p for p in paths if os.path.basename(p) in ("site-packages", "dist-packages") and os.path.isdir(p)]
        if self.venv is not None:
            own = [i for i, p in enumerate(sites) if in_work(p)]
            based = [i for i, p in enumerate(sites) if (os.path.realpath(p) + os.sep).startswith(base + os.sep)]
            if not own or (based and based[0] < own[0]):
                return ("the fresh virtualenv's site-packages do not come before the base interpreter's, so the "
                        f"installed dependencies would not be the ones imported: {shown(sites)}")
        names = self.project_modules([Path(p) for p in sites])
        res["modules_checked"] = list(names)

        outside: list[str] = []
        level = 0
        while names and level < 8:
            rc, out = run([py, "-B", "-c", PY_ORIGIN, *names], self.work, env={**NO_BYTECODE, **env}, timeout=120,
                          project=True)
            try:
                data = json.loads(out.strip().splitlines()[-1])
            except (ValueError, IndexError):
                data = None
            if rc != 0 or not isinstance(data, dict):
                return f"could not check where the project's modules import from (exit {rc}): {out.strip()[-200:]}"
            inner: list[str] = []
            for n in names:
                got = data.get(n) if isinstance(data.get(n), dict) else {}
                locs = [str(x) for x in got.get("locs") or []]
                if not got.get("ns"):
                    bad = [x for x in locs if not in_work(x)]
                    if bad:
                        outside.append(f"{n} from {bad[0]}")
                    continue
                own = [x for x in locs if in_work(x)]
                if not own:
                    outside.append(f"{n} from {locs[0] if locs else 'nowhere'} (a namespace package with no "
                                   "portion in the checkout or the fresh environment)")
                for portion in own:
                    inner += [f"{n}.{m}" for m in sorted(modules_in(Path(portion), require_init=False))
                              if f"{n}.{m}" not in inner]
            names = inner
            res["modules_checked"] += inner
            level += 1
        if outside:
            return ("the project's own modules would be imported from outside the checked-out commit and its fresh "
                    f"environment, so the tests would not test it: {shown(outside)}. Make them importable from the "
                    "commit (src/ or the project root), or remove the stale installed copy of the project from the "
                    "base interpreter (a dependency's portion of a shared namespace package is fine)")
        return None

    def _run_node(self, pkg: dict[str, Any]) -> dict[str, Any]:
        assert self.out is not None
        manager, exe = self.node_pm or ("npm", None)
        res: dict[str, Any] = {"suite": "node", "runner": f"{manager} test"}
        if exe is None:
            res.update(passed=False, detail=f"{manager} is not installed")
            return res
        log = self.out / "tests-node.log"
        cands = ("coverage/coverage-summary.json", "coverage/lcov.info", "coverage/coverage-final.json",
                 "coverage/cobertura-coverage.xml")
        # A committed report is not this run's: only a report the run writes (a new modification time) counts.
        before = {c: report_mtime(self.work, c) for c in cands}
        start = time.time()
        timeout = self.timeouts["CONDUCTOR_RC_TEST_TIMEOUT"]
        rc, out = run([exe, "test"], self.work, log=log, env={"CI": "true", **NO_BYTECODE, **self.cache_env(), **self.junit_env()},
                      timeout=timeout, project=True)
        self.expected_outputs.append("coverage/")  # where the gate looks for its coverage report
        self.byproducts.append(log)
        res.update(log=rel(self.root, log), exit_code=rc)
        if rc != 0:
            res.update(passed=False, detail=("the test run timed out or could not start" if rc is None
                                             else f"{manager} test failed (exit {rc})") + missing_command_hint(rc, out))
            return res
        if not self._counted(res, out, f"{manager} test"):
            return res
        found = None
        for cand in cands:
            p = self.work / cand
            if inside(self.work, p) and p.is_file() and p.stat().st_mtime >= start - 1 \
                    and report_mtime(self.work, cand) != before[cand]:
                found = p
                break
        if found is None:
            res["coverage_detail"] = ("npm test wrote no coverage report (coverage/coverage-summary.json, "
                                      "coverage/lcov.info, coverage/coverage-final.json or "
                                      "coverage/cobertura-coverage.xml); make the test script collect coverage")
            return res
        self._take_coverage(res, found, "coverage-node")
        return res

    def command_origin_problem(self, cmd: str, res: dict[str, Any]) -> str | None:
        """Where the configured test_command's executable resolves, on the project processes' PATH (a path is
        taken relative to the checkout): inside the working tree or an activated environment of the operator is
        refused, since the command would not run the commit with its fresh environment. Records it in `res`."""
        found = self.resolve_command(cmd)
        if found is None:
            if cmd in self.tool_shadowed:
                return f"test_command's {self.tool_missing(cmd, '')}"
            if TOOL_NAME.fullmatch(cmd):
                return f"test_command's {cmd!r} could not start{missing_command_hint(127, f'{cmd}: not found')}"
            return None  # the run fails to start and says so
        res["command"] = found
        real = os.path.realpath(found)
        # The checkout and the gate's own fresh virtualenv (whose python links to the base interpreter) are the
        # gate's. A link in the gate's tool directory is judged by its target, like any other path.
        own = [os.path.realpath(p) for p in (self.work, self.checkout_tmp) if p is not None]
        in_toolbin = self.toolbin is not None and \
            os.path.realpath(os.path.dirname(found)) == os.path.realpath(self.toolbin)
        if not in_toolbin and (within(os.path.realpath(os.path.dirname(found)), own) or within(real, own)):
            return None
        where = (within(real, [os.path.realpath(self.root)] + operator_env_prefixes())
                 or environment_of(os.path.dirname(found), []) or environment_of(os.path.dirname(real), []))
        if where:
            return (f"test_command's {cmd!r} resolves to {found}, inside {where} (the project's working tree, an "
                    "activated environment of the operator, or another virtualenv or conda environment), so it "
                    "would not run the checked-out commit in its fresh environment; name a command found on PATH "
                    "or a path in the checkout")
        return None

    def resolve_command(self, cmd: str) -> str | None:
        """A test_command's or build_command's executable: a path as given (relative to the checkout), else on the
        project processes' PATH, else found by find_tool (which links it into the gate's tool directory)."""
        if os.path.isabs(cmd):
            return cmd
        if os.sep in cmd or (os.altsep and os.altsep in cmd):
            return str(self.work / cmd)
        return shutil.which(cmd, path=PROJECT_HOME.get("PATH", "")) or self.find_tool(cmd)

    def find_tool(self, name: str, internal: bool = False) -> str | None:
        """`name` on the operator's PATH, skipping every directory inside the project's working tree, an activated
        environment of the operator (operator_env_prefixes) or any other virtualenv or conda environment
        (environment_of), every hit whose real path is inside the first two, and every hit whose real path is
        inside any virtualenv or conda environment (a symlink such as pipx's ~/.local/bin/x into its venv); a tool
        found only there is recorded in tool_shadowed and never used. The found tool is linked into the gate's tool
        directory, the only part of the operator's PATH project processes see.
        `internal`: a tool only the gate runs, by its absolute path, on the checkout (a scanner, uv, poetry). Its
        real path may be inside a virtualenv (Homebrew's and pipx's Python applications live in one); such a copy
        is used by the gate but never linked onto the project processes' PATH."""
        if not internal and name in self.tools:
            return self.tools[name]
        excluded = [os.path.realpath(self.root)] + operator_env_prefixes()
        found = None
        for entry in os.environ.get("PATH", "").split(os.pathsep):
            if not entry or not os.path.isabs(entry):
                continue
            hit = shutil.which(name, path=entry)
            if not hit:
                continue
            real = os.path.realpath(hit)
            where = environment_of(entry, excluded) or within(real, excluded)
            venv = environment_of(os.path.dirname(real), [])
            if where or (venv and not internal):
                self.tool_shadowed.setdefault(name, (hit, where or venv or ""))
                continue
            found = hit
            break
        if internal:
            if found and not environment_of(os.path.dirname(os.path.realpath(found)), []) and name not in self.tools:
                self.tools[name] = found
                self._link_tool(name, found)
            return found
        self.tools[name] = found
        if found:
            self._link_tool(name, found)
        return found

    def tool_missing(self, name: str, message: str) -> str:
        """`message`, or why `name` was not used when find_tool found it only inside an environment it skips."""
        shadow = self.tool_shadowed.get(name)
        if not shadow:
            return message
        return (f"{name} was found only at {shadow[0]}, inside {shadow[1]} (the project's working tree, an activated "
                "environment of the operator, or a virtualenv or conda environment), which the gate does not use; "
                f"install {name} outside such environments, or put such an install first on PATH")

    def _link_tool(self, name: str, found: str) -> None:
        if self.toolbin is None:
            return
        if os.name == "nt":
            if os.path.dirname(found) not in self.tool_dirs:
                self.tool_dirs.append(os.path.dirname(found))
                self._set_path()
            return
        link = self.toolbin / name
        if not link.exists() and not link.is_symlink():
            link.symlink_to(found)

    def _set_path(self) -> None:
        """PATH for project processes, an allowlist: the fresh virtualenv's bin, the checkout's node_modules/.bin,
        the gate's tool directory, SYSTEM_PATH."""
        parts: list[str] = []
        if self.venv is not None:
            parts.append(str(self.venv / ("Scripts" if os.name == "nt" else "bin")))
        if self.work is not None:
            parts.append(str(self.work / "node_modules" / ".bin"))
        if self.toolbin is not None:
            parts.append(str(self.toolbin))
        parts += self.tool_dirs + [d for d in SYSTEM_PATH if os.path.isdir(d)]
        PROJECT_HOME["PATH"] = os.pathsep.join(parts)

    def _yarn_resolved_drift(self, modules: Path) -> str | None:
        """Yarn 1 records in .yarn-integrity of its modules folder (node_modules, or the committed .yarnrc's
        --modules-folder, yarn_modules_folder) the lock entries it installed from (pattern -> resolved URL and
        hash). Each must be in the committed yarn.lock with the same resolved source, or a workspace that
        repoints a dependency to other bytes of the same name@version would install what the lock does not
        name. None when they all match. No .yarn-integrity in the checkout (yarn installed somewhere else, such
        as a workspace root above it) refuses."""
        integrity = modules / ".yarn-integrity"
        try:
            committed = yarn_lock_resolved((self.work / "yarn.lock").read_text(encoding="utf-8"))
        except OSError:
            committed = {}
        data = read_json(integrity) if inside(self.work, integrity) else None
        entries = data.get("lockfileEntries") if isinstance(data, dict) else None
        if not isinstance(entries, dict):
            return (f"yarn wrote no readable {integrity.relative_to(self.work).as_posix()} in the checkout (it may "
                    "have installed somewhere else, such as a workspace root above it), so the sources it installed "
                    "could not be checked against yarn.lock")
        moved = [f"{p} -> {r}" for p, r in sorted(entries.items()) if committed.get(p) != r]
        if not moved:
            return None
        return (f"yarn installed {len(moved)} dependency source(s) that yarn.lock does not name: "
                f"{', '.join(moved[:5])}{' ...' if len(moved) > 5 else ''} (Yarn 1's --frozen-lockfile does not check "
                "workspaces' package.json against the lock); commit yarn.lock after this in the project's folder:" + own_line("yarn install"))

    def _run_configured(self) -> dict[str, Any]:
        assert self.out is not None
        argv = list(self.config["test_command"])
        res: dict[str, Any] = {"suite": "configured", "runner": " ".join(argv)}
        log = self.out / "tests-configured.log"
        report = self.config.get("coverage_report")
        # A committed report is not this run's: only a report the run writes (a new modification time) counts.
        before = report_mtime(self.work, report) if report else None
        start = time.time()
        timeout = self.timeouts["CONDUCTOR_RC_TEST_TIMEOUT"]
        env = {**NO_BYTECODE, **self.cache_env(), **self.junit_env()}
        problem = self.command_origin_problem(argv[0], res) or active_env_reference(argv)
        if problem:
            res.update(passed=False, detail=problem)
            return res
        if self._is_python():
            pyenv = self.python_env(drop_live=False)
            problem = self.import_origin_problem(self._python(), pyenv, res)
            if problem:
                res.update(passed=False, detail=problem)
                return res
            env.update(pyenv)
        rc, out = run(argv, self.work, log=log, env=env, timeout=timeout, project=True)
        if report:
            self.expected_outputs.append(report)
        self.byproducts.append(log)
        res.update(log=rel(self.root, log), exit_code=rc)
        if rc != 0:
            res.update(passed=False, detail=("the test run timed out or could not start" if rc is None
                                             else f"test_command failed (exit {rc})") + missing_command_hint(rc, out))
            return res
        if not self._counted(res, out, "test_command"):
            return res
        report = self.config.get("coverage_report")
        if not report:
            res["coverage_detail"] = f"{CONFIG_FILE} names no coverage_report"
            return res
        p = self.work / report
        if not inside(self.work, p) or not p.is_file() or p.stat().st_mtime < start - 1 \
                or report_mtime(self.work, report) == before:
            res["coverage_detail"] = f"the test run did not write {report}"
            return res
        self._take_coverage(res, p, "coverage-configured")
        return res

    @staticmethod
    def _counted(res: dict[str, Any], out: str, what: str) -> bool:
        """Mark a run that exited 0 as passed only when its output shows at least one passing test (most
        runners also exit 0 when they ran nothing). Without a summary this gate can read, it is not a pass."""
        passed, runner = runner_passed(out)
        res["counts"] = {} if passed is None else {"passed": passed}
        res["count_source"] = runner
        if passed is None:
            res.update(passed=False, detail=f"{what} exited 0, but its output has no test summary this gate can "
                                            f"read ({KNOWN_RUNNERS}), so no test is shown to have passed; make "
                                            "it print its runner's summary")
            return False
        if passed == 0:
            res.update(passed=False, detail=f"no test passed ({runner} summary of {what})")
            return False
        res.update(passed=True, detail=f"{what} passed: {passed} passed ({runner} summary)")
        return True

    def _take_coverage(self, res: dict[str, Any], path: Path, stem: str) -> None:
        assert self.out is not None
        pct = coverage_percent(path)
        if pct is None:
            res["coverage_detail"] = f"{rel(self.work, path)} is not a coverage report this gate can read " \
                                     "(coverage.py JSON, Istanbul JSON, LCOV or Cobertura XML)"
            return
        copy = self.out / (stem + "".join(path.suffixes[-1:]))
        shutil.copyfile(path, copy)
        self.byproducts.append(copy)
        res["coverage_percent"] = pct
        res["coverage_report"] = rel(self.root, copy)

    # ---------- security scans ----------

    def check_scans(self) -> None:
        assert self.out is not None
        scan_dir = self.out / "scans"
        scan_dir.mkdir()
        covered: dict[str, str] = {}
        why_not: dict[str, list[str]] = {c: [] for c in CH_CATEGORY}
        ch = self._codehardener(scan_dir)
        excepted = {e["finding"] for e in self.config.get("exceptions") or []}
        for cat in CH_CATEGORY:
            # Code Hardener's scanners may honour the commit's suppressions; its scan counts for a category only
            # when each of them is excepted, else the local scanner (which honours none) runs for it.
            unexcepted = [k for k in self.suppressions.get(cat, []) if k not in excepted]
            if cat in ch.get("categories", []) and self.suppressions.get(cat):
                self.suppression_findings += [{"key": k, "critical": False, "suppression": True}
                                              for k in sorted(set(self.suppressions[cat]))]
            if cat in ch.get("categories", []) and unexcepted:
                why_not[cat].append(f"Code Hardener: its scanners may honour the commit's {CATEGORY_LABEL[cat]} "
                                    f"suppressions, which no exception lists: {shown(unexcepted)}")
            elif cat in ch.get("categories", []):
                covered[cat] = f"codehardener scan {ch['scan_id']}"
            else:
                why_not[cat].append(f"Code Hardener: {(ch.get('not_covered') or {}).get(cat) or ch.get('reason') or 'its scan ran no ' + CATEGORY_LABEL[cat] + ' scanner'}")
        local: dict[str, Any] = {"gitleaks": ch["exceptions_file"]} if ch.get("used") and ch.get("exceptions_file") else {}
        for cat, tool in LOCAL_SCANNER.items():
            if cat in covered:
                continue
            result = self._local_scan(cat, tool, scan_dir)
            local[tool] = result
            if result["ran"]:
                covered[cat] = tool
            else:
                why_not[cat].append(f"{tool}: {result['reason']}")
        self.checks["scans"] = {"codehardener": ch, "local": local, "covered": covered}
        for cat in CH_CATEGORY:
            if cat not in covered:
                self.miss(f"scan_{cat}", f"no {CATEGORY_LABEL[cat]} scan ran ({'; '.join(why_not[cat])})")

    def _codehardener(self, scan_dir: Path) -> dict[str, Any]:
        url = os.environ.get("CODEHARDENER_URL", "")
        if not url:
            return {"used": False, "reason": "CODEHARDENER_URL is unset"}
        helper = PLUGIN_ROOT / "scripts" / "codehardener-curl.sh"
        if not helper.is_file():
            return {"used": False, "reason": f"the request helper {helper.name} is missing from the plugin"}
        rc, _ = run(["bash", str(helper), "health"], self.root, timeout=60, secrets=True)
        if rc == 2:
            return {"used": False, "reason": "CODEHARDENER_URL is refused: it must have only http(s)://, a host, port and path, and not contain the API key"}
        if rc != 0:
            return {"used": False, "reason": f"unreachable at {scrub_url(url)}"}
        hardening = (self.state or self.state_other or {}).get("hardening")
        scan_id = hardening.get("lastScanId") if isinstance(hardening, dict) else None
        if not isinstance(scan_id, str) or not SCAN_ID.match(scan_id):
            return {"used": False, "reason": f"no scan recorded in {self.state_file} hardening.lastScanId"}
        # stdout only: the helper writes its warnings (for example "no API key") to stderr.
        rc, raw = run_bytes(["bash", str(helper), "GET", f"/api/v1/scans/{scan_id}"], self.root, timeout=120)
        body = raw.decode("utf-8", "replace")
        try:
            scan = json.loads(body).get("data") if rc == 0 else None
        except (ValueError, AttributeError):
            scan = None
        if not isinstance(scan, dict):
            return {"used": False, "scan_id": scan_id, "reason": f"scan {scan_id} could not be read (exit {rc})"}
        if scan.get("status") != "completed":
            return {"used": False, "scan_id": scan_id,
                    "reason": f"scan {scan_id} is {str(scan.get('status'))[:40]!r}, not completed"}
        # A scan counts only for the commit being tagged: an older scan, or one of another project, says
        # nothing about this code. Re-run the hardening loop after the last code change to use it.
        scan_commit = scan.get("commit")
        if not isinstance(scan_commit, str) or not scan_commit:
            return {"used": False, "scan_id": scan_id,
                    "reason": f"scan {scan_id} records no commit, so it cannot be tied to the tagged commit"}
        since: dict[str, Any] = {}
        if scan_commit != self.commit:
            # One exception, so that an exception for one of the scan's findings can be committed at all: a new scan
            # gives every finding a new id.
            why, changed = self._only_exceptions_since(scan_commit)
            if why:
                return {"used": False, "scan_id": scan_id,
                        "reason": f"scan {scan_id} is of commit {scan_commit[:40]}, not the tagged commit {self.commit} ({why})"}
            if changed:
                since["exceptions_file"] = self._local_scan("secrets", "gitleaks", scan_dir, since=scan_commit)
                if not since["exceptions_file"]["ran"]:
                    return {"used": False, "scan_id": scan_id,
                            "reason": f"{CONFIG_FILE} changed after scan {scan_id} and could not be checked for secrets: "
                                      f"gitleaks: {since['exceptions_file']['reason']}"}
        scan_file = scan_dir / "codehardener-scan.json"
        scan_file.write_text(json.dumps(scan, indent=2, sort_keys=True), encoding="utf-8")
        self.byproducts.append(scan_file)
        findings, why = self._codehardener_findings(helper, scan_id)
        if findings is None:
            return {"used": False, "scan_id": scan_id, "findings_error": why,
                    "reason": f"the open findings of scan {scan_id} could not all be read: {why}"}
        find_file = scan_dir / "codehardener-findings.json"
        find_file.write_text(json.dumps(findings, indent=2, sort_keys=True), encoding="utf-8")
        self.byproducts.append(find_file)
        if hardening_rule().nothing_ran(scan):
            return {"used": False, "scan_id": scan_id, "reason": f"none of its scanners succeeded in scan {scan_id}"}
        files = [rel(self.root, scan_file), rel(self.root, find_file)]
        results = scan.get("scannerResults") or []
        results = [s if isinstance(s, dict) else {} for s in (results if isinstance(results, list) else [None])]
        ran = {str(s["scanner"]) for s in results if s.get("scanner") and s.get("status") == "success"}
        why = {(str(s.get("scanner")), str(s.get("skipReason") or "skipped" if s.get("status") == "skipped" else s.get("status")))
               for s in results if s.get("status") != "success" and any(str(s.get("scanner")) in names for names in CH_CATEGORY.values())}
        unproven = {n: reason for n, reason in sorted(why) if reason != "not_in_profile" and reason not in CH_NOT_APPLICABLE}
        # Code Hardener lists a scanner once. One that is listed again, or as done with a reason for skipping it or an error, contradicts
        # itself, so it proves nothing, whichever of its entries says success.
        for n in sorted({str(s.get("scanner")) for s in results} - set(unproven)):
            listed = [s for s in results if s.get("scanner") == n]
            if len(listed) > 1:
                unproven[n] = f"listed {len(listed)} times: " + ", ".join(sorted(str(s.get("skipReason") or s.get("status")) for s in listed))
            elif listed and listed[0].get("status") == "success" and (listed[0].get("skipReason") or listed[0].get("error")):
                unproven[n] = f"success, but with {'a skipReason' if listed[0].get('skipReason') else 'an error'}"
        ran -= set(unproven)
        # Left out by the scan's profile: it did not give up. The category still needs a scanner that succeeded.
        not_run = sorted(n for n, reason in why if reason == "not_in_profile" and n not in unproven)
        nameless = any(not isinstance(s.get("scanner"), str) or not s["scanner"] for s in results)
        problem = (hardening_rule().score_problem(scan) or ("it lists a scanner without a name" if nameless else None if results else "it has no scanner results")
                   or (None if ran else f"no scanner of scan {scan_id} succeeded without contradicting itself: {shown([f'{n} ({reason})' for n, reason in unproven.items()])}")
                   or hardening_rule().count_problem(scan, findings))
        if problem:  # it proves nothing, so hardening.verdict decides; `files`: what it did find still refuses
            return {"used": False, "scan_id": scan_id, "reason": problem, "files": files}
        # trivy alone is enough for the dependencies: another scanner of them, which Code Hardener's standard image may not even
        # have, takes nothing away by not finishing, and does not stand in for trivy. What it did find still counts.
        trivy = LOCAL_SCANNER["dependencies"]
        rests_on = {c: sorted(ran & names) for c, names in CH_CATEGORY.items()
                    if c != "dependencies" and ran & names and not names & set(unproven)}
        not_covered = {}
        if trivy in ran:
            rests_on["dependencies"] = [trivy]
            if others := [f"{n} ({reason})" for n, reason in unproven.items() if n in CH_CATEGORY["dependencies"]]:
                self.notes.append(f"Code Hardener's dependency scan rests on {trivy}, which succeeded; not finished: {shown(others)}")
        else:
            state = unproven.get(trivy) or next((reason for n, reason in sorted(why) if n == trivy), "not in its results")
            not_covered["dependencies"] = f"its dependency scan rests on {trivy}, which did not succeed: {trivy} ({state})"
        cats = sorted(rests_on)
        if scan_commit != self.commit and cats:
            self.notes.append(f"Code Hardener's scan is of commit {scan_commit[:12]}; it counts because since then only {CONFIG_FILE} "
                              f"changed{', and gitleaks read every version of that file' if changed else ' or nothing did'}")
        return {"used": True, "scan_id": scan_id, "commit": scan_commit, **since, "categories": cats, "rests_on": rests_on, "not_covered": not_covered,
                "scanners_succeeded": sorted(ran), "not_run": not_run,
                "score": scan.get("score"), "findings_count": scan.get("findingsCount"),
                "reason": (f"scanners that did not finish: {shown([f'{n} ({reason})' for n, reason in unproven.items()])}" if unproven
                           else None if cats else "its scan ran no SAST, secrets or dependency scanner successfully"),
                "files": files}

    def _codehardener_findings(self, helper: Path, scan_id: str) -> tuple[list[Any] | None, str | None]:
        """Every finding of a Code Hardener scan, whatever its status, page by page (limit/page; meta.total on
        every page), or (None, why) when a page cannot be read, does not state the total, the total changes
        between pages, a finding has no id, or the pages do not add up to exactly that many distinct findings.
        A status of ignored, false_positive, deferred or fixed is Code Hardener's disposition, kept outside the
        tracked config, so it waives nothing: only an exception does."""
        items: list[Any] = []
        total: int | None = None
        page = 1
        while True:
            rc, raw = run_bytes(["bash", str(helper), "GET", f"/api/v1/scans/{scan_id}/findings?status=all"
                                 f"&limit={CH_PAGE_SIZE}&page={page}"], self.root, timeout=120)
            try:
                doc = json.loads(raw.decode("utf-8", "replace")) if rc == 0 else None
            except ValueError:
                doc = None
            data = doc.get("data") if isinstance(doc, dict) else None
            meta = doc.get("meta") if isinstance(doc, dict) else None
            t = meta.get("total") if isinstance(meta, dict) else None
            if not isinstance(data, list) or not isinstance(t, int) or isinstance(t, bool) or t < 0:
                return None, f"page {page} could not be read or does not state the total (exit {rc})"
            if total is None:
                total = t
            elif t != total:
                return None, f"the total changed between pages ({total}, then {t})"
            items += data
            if len(items) >= total or not data:
                break
            page += 1
            if page > 10000:
                return None, "more than 10000 pages"
        no_id = sum(1 for f in items if not isinstance(f, dict) or isinstance(f.get("id"), bool)
                    or not isinstance(f.get("id"), (str, int)) or str(f.get("id")) == "")
        if no_id:
            return None, f"{no_id} finding(s) have no id, so they could not be told apart or excepted"
        ids = {str(f["id"]) for f in items}
        if len(items) != total or len(ids) != len(items):
            return None, f"the pages hold {len(items)} findings ({len(ids)} distinct), not the stated total {total}"
        return items, None

    def _only_exceptions_since(self, scanned: str) -> tuple[str | None, bool]:
        """(None, whether CONFIG_FILE has a new version) when every commit after `scanned` up to the tagged one, merges
        included, holds exactly the files of `scanned` except for CONFIG_FILE, a regular file; else (why not, False)."""
        if (git_out(self.root, "rev-parse", "--is-shallow-repository") or "").strip() != "false":
            return "in a shallow clone git does not show every commit since then: run" + git_line(self.root, "fetch --unshallow"), False
        if not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", scanned) \
                or git_io(self.root, "merge-base", "--is-ancestor", scanned, self.commit)[0] != 0:
            return "which does not come after it", False
        changed = False
        listing = git_out(self.root, "-c", "core.commitGraph=false", "rev-list", f"{scanned}..{self.commit}")
        if not (listing or "").strip():
            return "git could not list the commits since then", False
        for commit in sorted((listing or "").split()):
            raw = git_out(self.root, "diff-tree", "-r", "-z", "--raw", "--no-renames", "--no-abbrev", "--ignore-submodules=none", scanned, commit)
            if raw is None:
                return f"git could not compare {commit[:12]} with it", False
            fields = raw.split("\0")[:-1]
            for meta, path in zip(fields[::2], fields[1::2]):
                if path != CONFIG_FILE:
                    return f"{commit[:12]} has another content of {printable(path)}", False
                _, mode, old, new = meta.split()[:4]
                if mode not in ("100644", "100755", "000000"):
                    return f"{CONFIG_FILE} is not a regular file in {commit[:12]}", False
                if mode == "000000" or new == old:
                    continue
                changed = True
                rc, text = git_io(self.root, "cat-file", "blob", new, errors="surrogateescape")
                if rc != 0 or "\0" in text or re.search("[\ud800-\udfff]", text):  # gitleaks passes over such a file
                    return f"{CONFIG_FILE} is not plain UTF-8 text in {commit[:12]}, so gitleaks could not check it for secrets", False
        return None, changed

    def _local_scan(self, cat: str, tool: str, scan_dir: Path, since: str | None = None) -> dict[str, Any]:
        """Run a local scanner. `since`: gitleaks reads only CONFIG_FILE, in the commits after that one."""
        exe = self.find_tool(tool, internal=True)
        if exe is None:
            return {"ran": False, "reason": self.tool_missing(tool, "not installed")}
        sarif = scan_dir / f"{tool}.sarif"
        log = scan_dir / f"{tool}.log"
        timeout = self.timeouts["CONDUCTOR_RC_SCAN_TIMEOUT"]
        # The gate's own scanner settings (SUPPRESSION_FILES): nothing the repository commits can hide a finding.
        assert self.checkout_tmp is not None
        own = self.checkout_tmp / "scanner-settings"
        own.mkdir(exist_ok=True)
        cwd, env = self.work, self._scan_env(exe)
        if tool == "semgrep":
            config = os.environ.get("CONDUCTOR_RC_SEMGREP_CONFIG", "p/default")
            rule_timeout = self.timeouts["CONDUCTOR_RC_SEMGREP_RULE_TIMEOUT"]
            argv = [exe, "scan", "--config", config, "--sarif", "--output", str(sarif),
                    f"--json-output={scan_dir / 'semgrep.json'}", "--metrics", "off", "--verbose",
                    "--timeout", str(rule_timeout), "--disable-version-check", "--disable-nosem", "--x-ignore-semgrepignore-files",
                    "--max-target-bytes=0", "."]
        elif tool == "gitleaks":
            # gitleaks reads .gitleaks.toml and .gitleaksignore from the directory it scans, whatever its flags
            # say, so it scans the repository's history (GIT_DIR) from an empty directory of the gate's own.
            rules = gitleaks_rules_config(exe)
            if rules is None:
                return {"ran": False, "reason": "its default rules could not be read from the gitleaks binary, so "
                                                "it cannot run without their built-in allowlist"}
            (own / "gitleaks.toml").write_text(rules, encoding="utf-8")
            (own / "gitleaks-source").mkdir(exist_ok=True)
            history = self._history_dir(own)
            if isinstance(history, str):
                return {"ran": False, "reason": history}
            cwd = own / "gitleaks-source"
            env["GIT_DIR"] = str(history)  # and GIT_SAFE
            flags = ["--no-banner", "--no-color", "--redact", "--exit-code", "0", "--report-format", "sarif", "--report-path",
                     str(sarif), "--config", str(own / "gitleaks.toml"), "--ignore-gitleaks-allow",
                     "--gitleaks-ignore-path", str(own / "gitleaks-source")]
            opts = GITLEAKS_LOG_OPTS if since is None else tuple(o for o in GITLEAKS_LOG_OPTS if o != "--all") + (
                f"{since}..{self.commit}", "--", CONFIG_FILE)
            log_opts = "--log-opts=" + " ".join(opts)
            argv = [exe, "git", *flags, log_opts, "."]
        else:
            # Its vulnerability database stays in the operator's cache: the scan's HOME is empty.
            cache = os.environ.get("XDG_CACHE_HOME") or os.path.join(os.path.expanduser("~"), ".cache")
            (own / "trivy.yaml").write_text("", encoding="utf-8")
            (own / "trivyignore").write_text("", encoding="utf-8")
            argv = [exe, "fs", "--scanners", "vuln", "--format", "sarif", "--output", str(sarif), "--no-progress",
                    "--debug", "--exit-code", "0", "--cache-dir", os.path.join(cache, "trivy"), "--config",
                    str(own / "trivy.yaml"), "--ignorefile", str(own / "trivyignore"), "."]
        rc, out = run(argv, cwd, log=log, env=env, timeout=timeout, project=True)
        if tool == "gitleaks" and rc != 0 and "unknown command" in out:
            argv = [exe, "detect", "--source", ".", *flags, log_opts]
            rc, out = run(argv, cwd, log=log, env=env, timeout=timeout, project=True)
        self.byproducts.append(log)
        notes = {"rule_timeout_seconds": rule_timeout} if tool == "semgrep" else {}
        if rc != 0:
            late = rc is None and out.endswith(f"timed out after {timeout}s\n")
            why = f"did not finish within {timeout} seconds; raise CONDUCTOR_RC_SCAN_TIMEOUT" if late else f"failed (exit {rc})"
            return {"ran": False, **notes, "reason": f"{why}; log {rel(self.root, log)}"}
        summary = sarif_summary(sarif)
        if summary is None:
            return {"ran": False, "reason": f"wrote no readable SARIF report; log {rel(self.root, log)}"}
        self.byproducts.append(sarif)
        side = scan_dir / f"{tool}.json"
        if side.is_file():
            self.byproducts.append(side)
        # Each of these scanners exits 0 after giving up on a file, so its output has to prove a complete scan.
        why = None
        advice = ""  # not part of `why`, of which only printable characters are shown
        try:
            report, tracked = read_json(sarif), sorted(self.materialised)
            if not report["runs"] or not all(isinstance(r["results"], list) for r in report["runs"]):
                why = "its report holds no run with results"
            elif tool == "semgrep":
                why, partly = semgrep_unproven(report, read_json(side), self.work, tracked,
                                              lambda: self._semgrep_may_refuse(exe, config, report, env), rule_timeout)
                notes.update(partly)
            elif tool == "trivy":
                why, notes = trivy_unproven(out, tracked, self.work)
                if why:
                    version = re.search(r"^Version: (\S{1,40})", run([exe, "version"], own, timeout=60, project=True)[1], re.M)
                    why += f" (trivy {version[1] if version else 'of an unknown version'})"
            else:
                why = gitleaks_unproven(out, summary["total"], commits_with_text(history, env, timeout, opts))
                if why and git_out(self.root, "config", "--get-regexp", r"^remote\..*\.promisor$"):
                    advice = ". In a partial clone, run first" + git_line(self.root, "fetch --refetch --no-filter")
                if why:
                    why += f" (gitleaks {run([exe, 'version'], own, timeout=60, project=True)[1].strip()[:40]})"
        except OSError as exc:
            name = str(exc.filename or "no name given").replace(f"{self.work}{os.sep}", "")
            why = f"a file could not be read ({exc.strerror}: {name}); did a test change it?"
        except (AttributeError, LookupError, TypeError, ValueError, SyntaxError, RecursionError) as exc:
            why = f"its output does not have the expected form ({type(exc).__name__})"
        if why:
            return {"ran": False, **notes, "reason": f"its output does not prove a complete scan: {printable(why)}; log {rel(self.root, log)}{advice}"}
        return {"ran": True, "category": cat, "report": rel(self.root, sarif), "log": rel(self.root, log),
                "json": rel(self.root, side) if side.is_file() else None,
                **notes, "findings": summary}

    def _scan_env(self, exe: str) -> dict[str, str]:
        """PATH for a scanner: the gate's tool directory (its git), the scanner's own directory, SYSTEM_PATH. No directory
        of the project is on it, unlike PATH for project processes: a program there could answer for git."""
        own = ([str(self.toolbin)] if self.toolbin else []) + self.tool_dirs + [os.path.dirname(exe)]
        return {"PATH": os.pathsep.join(own + [d for d in SYSTEM_PATH if os.path.isdir(d)]),
                "SEMGREP_SEND_METRICS": "off", "SEMGREP_ENABLE_VERSION_CHECK": "0"}

    def _history_dir(self, own: Path) -> Path | str:
        """A git directory of the gate's own with the repository's objects, branches and tags, and none of its settings,
        info/attributes, grafts, replacements or commit graph: each of those can keep a file or a commit out of what
        gitleaks sees. Nothing is written to the repository. Or why there is none."""
        if (git_out(self.root, "rev-parse", "--is-shallow-repository") or "").strip() != "false":
            return "the repository is a shallow clone, so older commits are missing: run" + git_line(self.root, "fetch --unshallow")
        version = re.search(r"(\d+)\.(\d+)", git_out(self.root, "version") or "")
        if not version or (int(version[1]), int(version[2])) < (2, 31):
            return f"git 2.31 or later is needed to read the history, and this is {version[0] if version else 'unknown'}"
        refs = git_out(self.root, "for-each-ref", "--format=%(objectname) %(refname)")
        if refs is None or run([GIT, "init", "-q", "--template=", f"--object-format={self.object_format}", str(own / "history")],
                               own, env={"GIT_DEFAULT_REF_FORMAT": "files"}, timeout=60, project=True)[0] != 0:
            return "the repository's history could not be prepared for it"
        d = own / "history" / ".git"
        (d / "objects" / "info").mkdir(exist_ok=True)
        (d / "objects" / "info" / "alternates").write_text(f"{self.git_common / 'objects'}\n", encoding="utf-8")
        (d / "packed-refs").write_text(refs, encoding="utf-8")
        (d / "HEAD").write_text(f"{self.commit}\n", encoding="utf-8")
        (d / "config").write_text((d / "config").read_text(encoding="utf-8") + "[core]\n\tcommitGraph = false\n", encoding="utf-8")
        return d

    def _semgrep_may_refuse(self, exe: str, config: str, report: Any, env: dict[str, str]) -> bool:
        """True when the ruleset has a CRITICAL rule, or its rules cannot be listed. A HIGH or MEDIUM rule does not count: common
        rulesets have some, semgrep cannot read many ordinary files in full, and for an unread file there is no exception;
        it is named in a note. The report does not tell CRITICAL from ERROR, so semgrep prints the rules; their number must match."""
        rules = [x for r in report["runs"] for x in ((r.get("tool") or {}).get("driver") or {}).get("rules") or []]
        rc, dump = run([exe, "show", "dump-config", config], self.work, env=env, timeout=300, project=True)
        severities = re.findall(r"\bseverity = `(\w+)", dump)
        return (rc != 0 or not rules or len(severities) != len(rules) or "Critical" in severities
                or any(_level([x.get("properties")]) == "CRITICAL" for x in rules))

    # ---------- docs ----------

    def check_findings(self) -> None:
        """Refuse on every secrets finding, open CRITICAL, HIGH or MEDIUM finding and open CRITICAL review item that the tracked
        config does not except, one by one; refuse when the review budget cannot be read or stopped the run.
        An exception must match exactly one finding: more is a config refusal (but see the comment above EXCEPTION_KEY),
        none is a note."""
        scans = self.checks.get("scans") or {}
        secrets: list[dict[str, Any]] = []
        found: list[dict[str, Any]] = []
        for tool, res in (scans.get("local") or {}).items():
            if res.get("ran"):
                if partly := res.get("partly_read"):
                    self.notes.append(f"{tool} could not read all of these files, so a finding in the rest of them is not seen: "
                                      + shown([f"{printable(p)} ({n}% unread)" for p, n in sorted(partly.items(), key=lambda x: (-x[1], x[0]))])
                                      + (f"; gate-result.json has them all (checks.scans.local.{tool}.partly_read)" if len(partly) > 10 else ""))
                side = semgrep_severities(self.root / res["json"]) if res.get("json") else None
                hits = sarif_findings(self.root / res["report"], tool, side, content=self.flagged_text,
                                      unknown_is_critical=res.get("category") != "secrets")
                if res.get("category") == "secrets":
                    # The commits that each merge brought into its first parent, other merges left out.
                    merged = {m: self._commits("--no-merges", f"{m}^1..{m}") for m in self._commits("--all", "--merges")
                              if any(f"@{m}#" in f["key"] for f in hits)}
                    copies, hits = len(hits), without_merge_copies(hits, merged)
                    if copies > len(hits):
                        self.notes.append(f"{copies - len(hits)} secrets finding(s) of merge commits are not counted: each is a "
                                          "copy of a finding in a commit that the merge brought in, which is")
                    secrets += hits
                found += hits
        ch = scans.get("codehardener") or {}
        if ch.get("files"):
            data = read_json(self.root / ch["files"][1])
            hits = with_hardening_rule(codehardener_findings(data if isinstance(data, list) else []), data, str(self.root))
            found += hits
            secrets += [f for f in hits if f.get("secrets")]
        elif ch.get("findings_error"):
            self.miss("critical_findings", f"Code Hardener scan {ch.get('scan_id')}: its open findings could not all "
                                           f"be read ({ch['findings_error']}), so the gate cannot show that none is "
                                           "a secret, CRITICAL, HIGH or MEDIUM")
        if os.path.lexists(self.root / ".conductor-cache" / "TOKEN-CAP-PAUSED.txt"):  # conductor-kernel's token cap
            self.miss("token_cap", "the run is paused at its token cap, so it is not finished; the user resumes it with "
                                   "`resume --token-cap <n>`")
        items, problems = review_budget_items(self.state)
        if less := self.less_than_recorded():
            problems.append(less)
        elif lost_reviews := lost_rounds(self.state, self.root):
            problems.append(f"review_budget in {self.state_file} holds no review round, but {lost_reviews}, so nothing shows which findings are open: "
                            f"put review_budget back from the newest copy of the state file that has it (a backup or git history); there is no {ROUNDS_FILE} "
                            "of this run to compare it with, so make sure that no later round is missing, and never write one by hand; without such a "
                            "copy, start a new run")
        budget = (self.state or {}).get("review_budget")
        refused = [i["key"] for i in items if i.get("blocks")]  # these do refuse, so the note below leaves them out
        late = [json.dumps(str(fid)[:80]) for name, fid in unresolved_findings(budget.get("gates") if isinstance(budget, dict) else None, "HIGH")
                if f"open_item:{name}:{fid}" not in refused]
        if late:
            self.notes.append(f"{len(late)} unresolved HIGH finding{'s' * (len(late) > 1)} of review rounds in the run's state file: {', '.join(late[:20])}"
                              + (f" and {len(late) - 20} more" if len(late) > 20 else "") + ". The gate does not refuse on them: no later round listed them as resolved, "
                              "which can also mean that nobody recorded the fix. Look at them before you release")
        self.note_reviewers()
        self.check_second_review()
        found += items + self.suppression_findings
        lost = {"key": self.state_missing, "critical": False}
        if self.state_missing:
            found.append(lost)
        critical = [f for f in found if f["critical"]]
        high, medium = ([f for f in found if f.get(k) and not any(f is s for s in secrets)] for k in ("high", "medium"))  # a secret is refused as one
        rated = critical + high + medium
        exceptions = self.config.get("exceptions") or []
        applied: list[dict[str, str]] = []
        unmatched: list[dict[str, str]] = []
        waived: set[int] = set()
        listed = {e["finding"]: sum(x["finding"] == e["finding"] for x in exceptions) for e in exceptions}
        said: set[str] = set()
        blocking = {id(f) for f in [*rated, *secrets, lost]} | {id(f) for f in found if f.get("hardening")}
        unsigned: list[str] = []
        in_verdict = [] if ch.get("used") else self.verdict_exceptions()
        for e in exceptions:
            if e["finding"].startswith(CH_GROUP):
                members = [f for f in found if f.get("group") == e["finding"] and not f.get("secrets")]
                waived.update(id(f) for f in members)
                if members or (not ch.get("used") and (e["finding"] in self.recorded_groups() or e["finding"] in in_verdict)):
                    applied.append({**e, "kinds": members[0]["hardening"] if members else "recorded by the hardening loop"})
                else:
                    unmatched.append(e)
                    self.notes.append(f"exception {e['finding']!r} in {CONFIG_FILE} matched no finding; it was not applied (remove it)")
                continue
            matches = [f for f in found if f["key"] == e["finding"]] or [f for f in found if f.get("short") == e["finding"]]
            if not e.get("confirmed_by") and any(id(f) in blocking for f in matches):
                unsigned.append(printable(e["finding"]))
                continue
            if not matches and e["finding"] in in_verdict:
                applied.append({**e, "kinds": "recorded by the hardening loop"})
                continue
            if len(matches) > 1 and matches[0]["key"] != e["finding"]:
                if e["finding"] not in said:
                    self.miss("config", f"exception {printable(e['finding'])!r} in {CONFIG_FILE} can mean {len(matches)} findings, so it waives none of them. "
                                        f"Use the whole key of the one you mean: {shown(sorted({f['key'] for f in matches}))}")
                said.add(e["finding"])
            elif not matches:
                unmatched.append(e)
                lost_run = self.state_problem and e["finding"].startswith(STATE_MISSING)  # may be right for a clone with other records
                self.notes.append(f"exception {e['finding']!r} in {CONFIG_FILE} matched no finding; it was not "
                                  "applied" + ("" if lost_run else " (remove it)"))
            elif len(matches) > 1 and (any(f is s for f in matches for s in secrets)
                                       or listed[e["finding"]] != len(matches)):
                more = listed[e["finding"]] - len(matches)
                if e["finding"] in said:
                    continue
                said.add(e["finding"])
                self.miss("config", f"exception {e['finding']!r} in {CONFIG_FILE} matches {len(matches)} findings, not "
                                    "one, so it waives none of them; an exception must name exactly one finding"
                                    + ("" if any(f is s for f in matches for s in secrets) else
                                       f", or list it once for each (it is listed {listed[e['finding']]} time{'s' * (listed[e['finding']] > 1)}: "
                                       f"{f'remove {more}' if more > 0 else f'add {-more}'})"))
            else:
                f = next((f for f in matches if id(f) not in waived), matches[0])
                waived.add(id(f))
                if f is lost:
                    self.release_without_record(e)
                if f["key"] != e["finding"]:
                    self.notes.append(f"exception {printable(e['finding'])!r} in {CONFIG_FILE} was used for {printable(f['key'])}. A later finding with the same id "
                                      "would be waived, too: replace the short key with the whole one")
                kinds = ",".join(k for k, group in (("critical", critical), ("high", high), ("medium", medium), ("secret", secrets), ("missing state", [lost]),
                                                    ("suppression", self.suppression_findings))
                                 if any(g is f for g in group))
                applied.append({"finding": f["key"], "reason": e["reason"], "kinds": kinds or "none"})

        if unsigned:
            self.miss("config", self.name_them(unsigned))

        def label(f: dict[str, Any]) -> str:
            return f["key"] + (" (HIGH)" if f.get("high") else " (MEDIUM)" if f.get("medium") else "") + (" (severity not stated: counted as CRITICAL)" if f.get("unknown") else "") \
                + (f" (Code Hardener status {f['status']}: not a waiver)" if f.get("status", "open") != "open" else "")

        left_secrets = [label(f) for f in secrets if id(f) not in waived]
        left_critical = [x + (f" (x{n})" if n > 1 else "") for group in (critical, high, medium)
                         for x, n in sorted(Counter(label(f) for f in group if id(f) not in waived).items())]
        # The entries that are still missing for each HIGH or MEDIUM finding: a shared key is listed once for every finding that has
        # it. The reason is empty, and an empty reason is refused.
        keys = sorted({f["key"] for f in high + medium if id(f) not in waived})
        entries = [{"finding": k, "reason": "", "confirmed_by": ""} for k in keys if EXCEPTION_KEY.match(k)
                   for _ in range(sum(f["key"] == k for f in found) - listed.get(k, 0))]
        unnamed = [printable(k) for k in sorted({f["key"] for f in rated if id(f) not in waived}) if not EXCEPTION_KEY.match(k)]
        rounds = any(f["key"].startswith("open_item:") and id(f) not in waived for f in critical)
        self.checks["exceptions"] = {"applied": applied, "unmatched": unmatched, **({"to_copy": entries} if entries else {})}
        self.checks["findings"] = {"secrets": len(secrets), "critical": len(critical), "high": len(high), "medium": len(medium)}
        def same_scan(findings: list[dict[str, Any]]) -> str:
            return (f"; for an exception to a codehardener: finding commit only {CONFIG_FILE}, not the state file, and do not scan again: "
                    "a new scan gives every finding a new id"
                    if any(f["key"].startswith("codehardener:") and id(f) not in waived for f in findings) else "")

        if left_secrets:
            self.miss("secret_findings", f"{len(left_secrets)} secrets finding(s): {shown(left_secrets)}; remove the "
                                         f"secret (and rotate it), or have a person list the key with a reason and confirmed_by under exceptions "
                                         f"in {CONFIG_FILE}" + same_scan(secrets))
        if left_critical:
            open_ones = sum(id(f) not in waived for f in rated)
            self.miss("critical_findings", f"{open_ones} open CRITICAL, HIGH or MEDIUM finding(s): {shown(left_critical)}; "
                                           f"fix them, or have a person list each key with a reason and confirmed_by under exceptions in "
                                           f"{CONFIG_FILE}"
                                           + (" (checks.exceptions.to_copy has the missing entry of each HIGH or MEDIUM finding)" if entries else "")
                                           + (f"; no exception can name {shown(unnamed)}, so fix it" if unnamed else "")
                                           + ("; a fixed open_item: finding stays open until a later round of that review lists its id under \"resolved\"" if rounds else "")
                                           + same_scan(rated))
        self.check_hardening([f for f in found if f.get("hardening") and id(f) not in waived], rated + secrets, ch)
        if self.state_problem and id(lost) not in waived:
            problems.insert(0, self.state_problem)
        if problems:
            self.miss("review_budget", "; ".join(problems))

    def name_them(self, unsigned: list[str]) -> str:
        return (f"{len(unsigned)} exception(s) in {CONFIG_FILE} do not say who decided them, so they waive nothing: {shown(unsigned)}. "
                "An exception for a critical, high or medium finding, a secret or a missing record of the run needs \"confirmed_by\", the name of the person who "
                f"decided it; earlier versions did not ask for it. That person adds `, \"confirmed_by\": \"<your name>\"` after the reason of each of these entries in "
                f"{printable(str(self.root / CONFIG_FILE))} and then runs" + git_line(self.root, f"commit -m 'exceptions: who decided them' -- {CONFIG_FILE}"))

    def release_without_record(self, entry: dict[str, Any]) -> None:
        """Say in the release who released it although the record of its run is missing, and what is unknown for that."""
        self.dropped, name = entry, one_line(entry["confirmed_by"])
        said = (f"the record of the Conductor run is missing, and {name} released without it: {one_line(entry['reason'])}. So no validation record exists, "
                "and the tier and the open findings of that run are unknown")
        self.checks["run_record"] = {"finding": entry["finding"], "released_by": name, "said": said}
        self.notes.append(said)

    def recorded_groups(self) -> dict[str, str]:
        """{key: title} of what the hardening loop left to the release, from the state file."""
        lists = [self.recorded_verdict()[1].get(k) for k in ("repository", "proposed")]
        return {str(e.get("key")): str(e.get("title")) for part in lists for e in (part if isinstance(part, list) else []) if isinstance(e, dict)}

    def recorded_hardening(self) -> dict[str, Any]:
        hardening = (self.state or self.state_other or {}).get("hardening")
        return hardening if isinstance(hardening, dict) else {}

    def recorded_verdict(self) -> tuple[Any, dict[str, Any]]:
        """(the last scan's id, the verdict of the hardening loop) as the state file has them."""
        hardening = self.recorded_hardening()
        return hardening.get("lastScanId"), v if isinstance(v := hardening.get("verdict") or {}, dict) else {"result": v}

    def verdict_exceptions(self) -> list[str]:
        """The findings that the recorded verdict let pass because of an exception."""
        used = self.recorded_verdict()[1].get("exceptions")
        listed = used.get("findings") if isinstance(used, dict) else None
        return [k for k in listed if isinstance(k, str)] if isinstance(listed, list) else []

    def verdict_problem(self) -> str | None:
        """Why the recorded verdict does not show that the tagged commit passed; None when it does. It has to be a pass of the last
        scan, for this very code (only what own_record names may differ), with exceptions that the tagged commit still has."""
        scan_id, verdict = self.recorded_verdict()
        if verdict.get("result") != "pass" or verdict.get("scanId") != scan_id:
            return "does not say that it passed"
        commit, rule = verdict.get("commit"), hardening_rule()
        if not isinstance(commit, str) or not re.fullmatch(r"[0-9a-f]{40}(?:[0-9a-f]{24})?", commit):
            return "names no commit, so it is not tied to the code"
        names = git_out(self.root, "diff-tree", "-r", "-z", "--raw", "--no-renames", "--ignore-submodules=none", commit, str(self.commit))
        if names is None:
            return f"is about commit {commit[:12]}, which git cannot compare with the tagged one"
        parts = names.split("\0")  # ":<old mode> <new mode> ...", then the name; a link is no record, except for the state file
        other = [n for how, n in zip(parts[::2], parts[1::2]) if not rule.own_record(n) or (how.split()[1] == "120000" and n not in STATE_FILES)]
        if other:
            return f"is about commit {commit[:12]}, and these files have changed since then: {shown(other)}"
        if not isinstance(verdict.get("exceptions"), dict):
            return "does not say which exceptions it used"
        if rule.used_exceptions(self.config, set(self.verdict_exceptions())) != verdict["exceptions"]:
            return f"used exceptions that the committed {CONFIG_FILE} does not have, or not in the same words: {shown(self.verdict_exceptions())}"
        return None

    def verdict_command(self, args: str = "") -> str:
        """hardening-verdict.py check for this project, from any folder, with the path that Code Hardener's Docker stack sees."""
        return f"python3 {shlex.quote(str(PLUGIN_ROOT / 'scripts/hardening-verdict.py'))} check {shlex.quote(str(self.root))} {self.scanner_path()}{args}"

    def scanner_path(self) -> str:
        shared = Path(os.environ.get("CODEHARDENER_CODE_DIR") or Path.home() / "Code").resolve()
        inside_it = self.root.resolve().is_relative_to(shared)
        return shlex.quote(f"/host-code/{self.root.resolve().relative_to(shared).as_posix()}" if inside_it else str(self.root))

    def scan_command(self) -> str:
        """One line that scans the commit, waits at most 15 minutes and renews the verdict."""
        helper, project = (shlex.quote(str(PLUGIN_ROOT / "scripts" / n)) for n in ("codehardener-curl.sh", "codehardener-project.sh"))
        name = shlex.quote(str((self.state or {}).get("project_name") or self.root.name))
        return own_line(f"P=$(bash {project} {printable(name)} {self.scanner_path()}) && S=$(bash {helper} POST /api/v1/scans "
                        f'"{{\\"projectId\\": \\"$P\\", \\"profile\\": \\"comprehensive\\", \\"commitSha\\": \\"{self.commit}\\"}}" | jq -er .data.id) && '
                        f"for i in $(seq 60); do bash {helper} GET \"/api/v1/scans/$S\" | jq -e '.data.status | IN(\"completed\", \"failed\", \"cancelled\")' "
                        "> /dev/null && break; sleep 15; done && " + self.verdict_command(' --scan "$S"'))

    def no_scan(self) -> str | None:
        """Without a scan id: what to refuse. With no hardening block, or a documented skip in which nothing else shows a scan, no scan
        took place: a STANDARD or MAJOR run needs a person's no_scan entry for this version, and the release says who skipped the scan."""
        hardening, verdict = self.recorded_hardening(), self.recorded_verdict()[1]
        status, block = hardening.get("status"), (self.state or self.state_other or {}).get("hardening")
        reason = printable(str(hardening.get("reason") or verdict.get("reason") or "no reason recorded")[:300])
        if status == "failed" or verdict.get("result") == "no_result":
            return f"the hardening loop ended without a scan that counts ({reason}). Scan this commit:" + self.scan_command()
        if block and (status not in SKIPPED or verdict or hardening.get("scanHistory")):
            return (f"hardening in the state file names no scan (lastScanId), and it does not say that none took place: status {printable(str(status)[:60])}, "
                    f"verdict {printable(str(verdict.get('result'))[:60])}. Scan this commit:" + self.scan_command())
        why = f"{printable(status)}: {reason}" if hardening else "no hardening loop is recorded"
        said, entry = f"no Code Hardener scan took place ({why})", self.config.get("no_scan")
        if entry and entry["version"] == self.version:
            name = one_line(entry["confirmed_by"])
            said += f". Skipped by {name}: {one_line(entry['reason'])}"
            self.checks["hardening"] = {"scan": False, "reason": why, "skipped_by": name, "said": said}
        elif self.needs_person():
            other = f" The no_scan entry in {CONFIG_FILE} is for version {entry['version']}, not {self.version}." if entry else ""
            other += f" The no_scan entry in {CONFIG_FILE} is not read until the error in that file is fixed (config): fix that first." if self.unread_no_scan else ""
            other += " The record of the run is missing, so its tier is unknown and counts as STANDARD." if self.dropped else ""
            return (f"{said}.{other} Scan this commit:" + self.scan_command() + "Or a person decides to release this version without a scan, gives a name and a "
                    "reason in a terminal:" + own_line(f"{self.confirm_command()} --no-scan {self.version or 'X.Y.Z'}") + f"and commits only {CONFIG_FILE}")
        else:
            self.checks["hardening"] = {"scan": False, "reason": why, "said": said}
        self.notes.append(said)
        return None

    def confirm_command(self) -> str:
        return f"python3 {shlex.quote(str(PLUGIN_ROOT / 'scripts/hardening-verdict.py'))} confirm {shlex.quote(str(self.root))}"

    def check_hardening(self, left: list[dict[str, Any]], refused: list[dict[str, Any]], ch: dict[str, Any]) -> None:
        """Refuse what the hardening rule wants closed before a release and no other item refuses already, and every proposed
        reason that no person confirmed. Without a scan that counts, go by the verdict that the loop recorded, too."""
        said, titles = [], {}
        if ch.get("files"):
            others = [f for f in left if not any(f is r for r in refused)]
            titles = {f["group"]: f["what"] for f in left}
            if others:
                said.append(f"{len(others)} open MEDIUM finding(s): " + shown([f"{k} ({titles[k]})" for k in sorted({f['group'] for f in others})]))
        if not ch.get("used"):
            confirmed = {e["finding"] for e in self.config.get("exceptions") or []}
            recorded = {k: v for k, v in self.recorded_groups().items() if k not in confirmed and k not in titles}
            titles |= recorded
            if recorded:
                said.append(f"{len(recorded)} group(s) of findings that the hardening loop left to the release: "
                            + shown([f"{printable(k)} ({printable(v)})" for k, v in sorted(recorded.items())]))
            if not self.recorded_verdict()[0]:
                said += [why] if (why := self.no_scan()) else []
            elif why := self.verdict_problem():
                unsigned = [e["finding"] for e in self.config.get("exceptions") or [] if e["finding"].startswith("codehardener") and not e.get("confirmed_by")]
                said.append((self.name_them(unsigned) + "After that: " if unsigned else "") + f"the recorded Code Hardener scan does not count ({ch.get('reason')}), and hardening.verdict in the state file {why}: "
                            f"when only {CONFIG_FILE} was committed since that scan, judge it again:" + own_line(self.verdict_command())
                            + "Otherwise scan this commit:" + self.scan_command())
        waiting = {e["finding"]: e["reason"] for e in self.config.get("proposed_exceptions") or [] if e["finding"] in titles}
        if waiting:
            said.append(f"{len(waiting)} proposed reason(s) that no person has confirmed: "
                        + shown([f"{printable(k)}: {printable(r)}" for k, r in sorted(waiting.items())]))
        if self.config.get("no_scan") and (ch.get("used") or self.recorded_verdict()[0]):
            self.notes.append(f"no_scan in {CONFIG_FILE} is not used: a scan is recorded, and that decides")
        if said:
            self.miss("hardening_findings", "; ".join(said) + ("" if not titles else ". Fix the findings, or have a person confirm the proposed reasons in a "
                      "terminal:" + own_line(self.confirm_command()) + f"or write an entry with \"confirmed_by\" under exceptions in {CONFIG_FILE}; then commit only that file"))

    def _commits(self, *which: str) -> set[str]:
        return set((git_out(self.root, "-c", "core.commitGraph=false", "rev-list", *which) or "").split())

    def flagged_text(self, uri: str, start: int, end: int, commit: str | None, most: int = 50) -> str | None:
        """Lines start..end (1-based, at most `most`) of the file at uri in the tagged commit, or in `commit` when the
        scanner names one (gitleaks' commitSha), read from the git objects; None when there is no such file or
        line. Trailing whitespace is dropped from each line and the text is stripped."""
        rev = commit if commit and re.fullmatch(r"[0-9a-f]{7,64}", commit) else self.commit
        path = unquote(urlparse(uri).path) if uri.startswith("file:") else uri
        if os.path.isabs(path):
            try:
                path = Path(path).resolve().relative_to(self.work).as_posix()
            except (ValueError, OSError):
                return None
        if not path or start < 1:
            return None
        key = (rev, path)
        if key not in self._blobs:
            try:
                proc = subprocess.run([GIT, "cat-file", "blob", f"{rev}:{path}"], cwd=str(self.root),
                                      stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                                      timeout=60, env={**os.environ, "GIT_TERMINAL_PROMPT": "0", **GIT_SAFE})
                self._blobs[key] = proc.stdout.decode("utf-8", "replace").split("\n") if proc.returncode == 0 \
                    else None
            except (OSError, subprocess.TimeoutExpired):
                self._blobs[key] = None
        lines = self._blobs[key]
        if lines is None or start > len(lines):
            return None
        return "\n".join(x.rstrip() for x in lines[start - 1:min(max(end, start), start + most - 1)]).strip()

    def recorder(self, *args: str) -> str:
        """conductor-kernel's record-run.py with each of `args`, a command per line, for this project from any folder."""
        script = kernel_script("record-run.py")
        path = shlex.quote(str(script.resolve())) if script else "<conductor-kernel>/scripts/record-run.py"
        return "".join(own_line(f"python3 {path} {a} --project {shlex.quote(str(self.root))}") for a in args)

    def run_record(self, name: str) -> tuple[bool, Any]:
        """(is this JSON file of the run there, what it holds or None). One that cannot be reached counts as there, so the caller refuses."""
        try:
            data = look(self.root, name)
            return data is not None, json.loads(data) if isinstance(data, bytes) and inside(self.root, self.root / name) else None
        except (OSError, ValueError, RecursionError):
            return True, None

    def no_design_record(self, run_ids: list[str], again: str) -> None:
        """This run has no record of what the design gate judged. Refused when it must have one: design-status.json says
        that the gate judges this run ("applies", which the kernel keeps whatever tier or domain a later write names), or
        the tagged commit holds .conductor/design.json and the gate judges runs of this tier and domain. A run that was
        already past the design when the kernel got that gate ("older") has none. Without a state the review budget
        check has refused already, or the run was dropped on purpose. Otherwise only noted."""
        state, tier = self.state or {}, self.run_tier()
        domain = "".join(state["domain"].split()).lower() if isinstance(state.get("domain"), str) else ""
        there, seen = self.run_record(".conductor/runs/design-status.json")
        flows = seen.get("workflows") if isinstance(seen, dict) else None
        self.checks["design"] = {"record": False}
        if there and not (isinstance(flows, dict) and all(  # a damaged entry could be this run's
                isinstance(w, dict) and isinstance(w.get("workflow"), str) and w["workflow"] and w.get("status") in ("applies", "seen", "older")
                for w in flows.values())):
            self.miss("design", "design-status.json cannot be read, so nothing says whether the design gate judges this run; restore "
                                f"that file, or remove it if no run was ever judged here, then {again}")
            return
        flows = list(flows.values()) if there else []
        said = {w["status"] for w in flows if w["workflow"] in run_ids}
        if self.state is not None and run_ids == [""] and any(w.get("status") == "applies" for w in flows):
            self.miss("design", f"{self.state_file} names no run, and design-status.json names one that the design gate judges; put this "
                                f"run's workflow_id or initiated_at back into it, then {again}")
            return
        due = "applies" in said or "older" not in said and tier not in ("MINOR", "TRIVIAL") and domain not in NON_DEV_DOMAINS \
            and git_out(self.root, "ls-tree", str(self.commit), "--", ".conductor/design.json") != ""  # None, git failed: due
        if self.state is not None and due:
            self.miss("design", f"no record of what the design gate judged in this run, although it judges this run; {again}")
        else:
            self.notes.append("design: no record of what a design gate judged in this run")

    def less_than_recorded(self) -> str | None:
        """Why the state cannot be shown to hold every review round that conductor-kernel recorded in ROUNDS_FILE, or None.
        Which run the file is of and what counts as less is asked of the kernel's review-budget.py, in its own words. Unlike the
        kernel, which writes a damaged file anew with the next round, the gate refuses one: no round follows a release."""
        if self.state is None:
            return None  # refused elsewhere, or the project never had a run
        try:
            there = look(self.root, ROUNDS_FILE)
        except OSError as exc:
            there, unread = b"", exc.strerror or str(exc)
        else:
            unread = "it is a folder" if isinstance(there, list) else ""
        if there is None:
            if names_run(self.state):
                self.notes.append(f"the review rounds in {self.state_file} were not compared with the kernel's own record: there is no {ROUNDS_FILE}. "
                                  "A run of a conductor-kernel before 0.6.0 has none, git does not hold it, and it can have been deleted")
            return None
        if not unread:
            script = kernel_script("review-budget.py")
            if script is None or not script.is_file():
                return (f"{ROUNDS_FILE} holds review rounds, and no conductor-kernel was found to compare {self.state_file} with it; set "
                        "CONDUCTOR_KERNEL_ROOT to the installed conductor-kernel (0.6.0 or later)")
            try:
                kernel = load_script("conductor_kernel_review_budget", script.resolve())
                block, unread = kernel._read_mark(str(self.root), self.state)
                less = kernel.lost_message(self.state, str(self.root / self.state_file), 4)  # 4: past the ways out of Phase 2
            except (Exception, SystemExit) as exc:
                return (f"the conductor-kernel at {printable(str(script.resolve().parents[1]))} cannot compare {self.state_file} with "
                        f"{ROUNDS_FILE} ({one_line(f'{type(exc).__name__}: {exc}')}); it must be 0.6.0 or later")
            if block is None and not unread:
                whose = "is of another run" if names_run(self.state) else f"names a run and {self.state_file} names none"
                self.notes.append(f"the review rounds in {self.state_file} were not compared with the kernel's own record: {ROUNDS_FILE} {whose}")
            if not unread:
                return re.sub(r" ?`(python3 [^`]+)` ?", lambda m: own_line(m[1]), printable(f"{self.state_file}: {less}")) if less else None
        return (f"{ROUNDS_FILE} cannot be read ({one_line(unread)}), so nothing shows whether {self.state_file} holds every review round. Make it "
                "readable or put it back from a backup. Only if it is damaged and there is no backup: make sure that the state file has the "
                "last review round and every finding of it, then delete the damaged file")

    def note_reviewers(self) -> None:
        """Name the run's reviewers and count what each of them said. What a model wrote into the state is a statement, not a
        check. Only noted: check_second_review refuses."""
        entries = (self.state or {}).get("gemini_validations")
        who: dict[str, dict[str, int]] = {}
        for v in entries if isinstance(entries, list) else []:
            v = v if isinstance(v, dict) else {}
            name = one_line(v.get("validator") or "a reviewer that is not recorded")[:40]
            name += f" ({one_line(v['validator_model'])[:80]})" if v.get("validator_model") else ""
            name += ", same model family as the builder" if "claude" in str(v.get("validator")).lower() else ""
            said = next((text for verdict, text in VERDICTS.items() if v.get("verdict") == verdict), UNKNOWN_VERDICT)
            counts = who.setdefault(name, {})
            counts[said] = counts.get(said, 0) + 1

        def counted(groups: list[dict[str, int]]) -> str:
            sums = {text: sum(g.get(text, 0) for g in groups) for text in (*VERDICTS.values(), UNKNOWN_VERDICT)}
            return ", ".join(f"{n} {text}" for text, n in sums.items() if n)

        if who:
            groups = list(who.items())
            parts = [f"{name}: {counted([counts])}" for name, counts in groups[:10]]
            if groups[10:]:
                parts.append(f"{len(groups) - 10} more reviewers: {counted([counts for _, counts in groups[10:]])}")
            self.notes.append("verdicts of the run's reviewers, as its state file records them: " + "; ".join(parts))

    def run_tier(self) -> Any:
        state = self.state or {}
        governance = state.get("governance") if isinstance(state.get("governance"), dict) else {}
        return state.get("tier") if state.get("tier") not in (None, False, "") else governance.get("conductor_tier")

    def needs_person(self) -> bool:
        """Must this run have a verdict for each step, and a scan or a person's no_scan? Every run but a TRIVIAL or MINOR one, also one
        whose tier is not known, whose tier stands only under governance, or whose record is missing."""
        a_run = self.dropped or names_run(self.state) or "gemini_validations" in (self.state or {}) or self.run_tier() not in (None, "")
        return bool(a_run) and self.run_tier() not in ("TRIVIAL", "MINOR")

    def check_second_review(self) -> None:
        """Refuse while a validated step has no verdict: its validation ended with ERROR (a time budget that ran out included) or
        with a word that is no verdict, and no later entry of the same step let the run proceed. A FAIL alone is not looked at: the
        protocol stops there. TRIVIAL and MINOR log an ERROR and proceed; any other tier, also one that is not known, is covered."""
        if self.state is None or not self.needs_person():
            return
        if self.state.get("gemini_validations", []) == []:
            self.notes.append(f"no independent validation is recorded in {self.state_file}")
            return
        entries = self.state["gemini_validations"]
        if not isinstance(entries, list) or not all(isinstance(v, dict) for v in entries):
            self.miss("second_review", f"gemini_validations in {self.state_file} is not a list of validations, so nothing shows which steps have a "
                      "verdict. Put it back from the newest copy of the file that has it (a backup or git history)")
            return
        open_steps: dict[Any, str] = {}
        for n, v in enumerate(entries, 1):
            step = tuple(step_text(v.get(k), k != "agent_validated") for k in STEP_KEYS)
            matched = all(step)
            verdict, done = v.get("verdict"), v.get("completion_pct")
            if matched and (verdict == "PASS" or verdict == "PARTIAL" and type(done) in (int, float) and 70 <= done <= 100):
                open_steps.pop(step, None)
            elif verdict not in ("PASS", "PARTIAL", "FAIL"):
                agent, phase, number = (one_line(s)[:60] or "not recorded" for s in step)
                open_steps[step if matched else n] = (f"{agent}, phase {phase}, step {number}: {one_line(verdict)[:40]}"
                                                      + ("" if matched else f" (entry {n}, which cannot be matched)"))
        if open_steps:
            self.checks["second_review"] = {"open": list(open_steps.values())}
            self.miss("second_review", f"{len(open_steps)} step(s) whose independent validation ended without a verdict: {shown(list(open_steps.values()))}. "
                      + ("First write each phase and step that is a number with a decimal point as text, as in \"step\": \"4.10\", from the run's records: such a "
                         "number counts as not recorded, because 4.10 is then read as 4.1. If a step is still open, do this. "
                         if any(type(v.get(k)) is float for v in entries for k in ("phase", "step")) else "")
                      + f"Run conductor-kernel:gemini-validator again for each and append its result to gemini_validations in {self.state_file} with the "
                      "same agent_validated, phase and step, then run the gate again (/conduct rc does both). Only PASS, or PARTIAL with a completion_pct "
                      "of 70 or more, closes a step"
                      + ("" if all(isinstance(k, tuple) for k in open_steps) else ". No repeat closes an entry that cannot be matched: first complete its "
                         "agent_validated, phase and step from the run's records"))

    def released_code(self) -> tuple[str | None, str]:
        """(the commit's code fingerprint as conductor-kernel's record-run.py computes it, why there is none). Which
        paths are not code is asked of the kernel itself, so that no second list can differ from its own."""
        script = kernel_script("record-run.py")
        if script is None or not script.is_file():
            return None, ("no conductor-kernel found to compare the code with; set CONDUCTOR_KERNEL_ROOT to the installed "
                          "conductor-kernel")
        try:
            kernel = load_script("conductor_kernel_record_run", script)
            rc, out = git_io(self.root, "ls-tree", "-r", "-z", str(self.commit), errors="surrogateescape")
            if rc != 0:
                return None, "git cannot list the files of the commit"
            tree = {}
            for meta, _, path in (item.partition("\t") for item in out.split("\0") if item):
                mode, _, oid = meta.split(" ")
                if not kernel._excluded(path):
                    tree[path] = f"{mode} {oid}"
        except (Exception, SystemExit) as exc:
            return None, one_line(f"the conductor-kernel at {script.parents[1]} cannot be used to compare the code "
                                  f"({type(exc).__name__}: {exc}); it must be the one that judged the design")
        text = "tree\n" + "\n".join(f"{k}\0{v}" for k, v in sorted(tree.items()))
        return "sha256:" + hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest(), ""

    def check_sources(self) -> None:
        """The approved PRD and design this run was started from (approved_sources in its state) are what the commit holds."""
        if self.state is None:
            return  # refused elsewhere: nothing shows which run this is
        sources = self.state.get("approved_sources")
        try:
            check = runpy.run_path(str(Path(__file__).resolve().parent / "prd-intake.py"))["source_problems"]
            problems = check(self.state, str(self.root), self.commit)
        except Exception as exc:  # a check that did not run is no pass
            problems = [f"prd-intake.py beside this script could not check them: {type(exc).__name__}: {exc}"]
        for problem in problems:
            self.miss("approved_sources", f"compared with the commit to tag: {problem}")
        if sources and not problems:
            self.checks["approved_sources"] = {k: {"path": v["path"], "sha256": v["sha256"]} for k, v in sources.items()}

    def check_design(self) -> None:
        """conductor-kernel's record of what its design gate judged (record-run.py), when this run has one: the files
        it judged must be the ones here now, and the code it judged must be the commit's."""
        path = self.root / ".conductor" / "runs" / "design-summary.json"
        again = "run" + self.recorder("gate --gate pre_release") + "It judges the design again and renews the summary"
        here = "; the records are not in git, so a release is made in the folder of the run, with its state file"
        keys = ("workflow_id", "initiated_at", "session_started_at", "started_at", "created_at")
        run_ids = [v for k in keys if isinstance(v := (self.state or {}).get(k), str) and v] or [""]
        there, data = self.run_record(rel(self.root, path))
        if not there:
            self.no_design_record(run_ids, again + here)
            return
        if not isinstance(data, dict) or not all(isinstance(data.get(k), list) for k in ("files", "dropped_by_operator", "to_review")) \
                or not data["files"] or not all(
                isinstance(d, dict) and isinstance(d.get("finding"), str) and d["finding"].strip() for d in data["dropped_by_operator"]):
            self.miss("design", f"{rel(self.root, path)} cannot be read; {again}")
            return
        if data.get("workflow") not in run_ids:
            self.notes.append(f"{rel(self.root, path)} is of another workflow; not used")
            self.no_design_record(run_ids, again + here)
            return
        changed = []
        for f in data["files"]:
            name = str(f.get("path")) if isinstance(f, dict) else "an entry without a path"
            p = self.root / name
            if not (isinstance(f, dict) and inside(self.root, p) and p.is_file() and sha256_file(p) == f.get("sha256")):
                changed.append(one_line(name))
        code = data.get("code") if isinstance(data.get("code"), dict) else {}
        judged = code.get("fingerprint")
        released, why = self.released_code() if isinstance(judged, str) else (None, "")
        if changed:
            self.miss("design", f"not the files the design gate judged: {shown(changed)}; {again}")
        elif not isinstance(judged, str):
            self.miss("design", f"{rel(self.root, path)} does not name the code the design gate judged; {again}")
        elif released is None:
            self.miss("design", why)
        elif released != judged:
            modes = (". core.fileMode is off here, so if this stays, the commit has another executable bit than the file: run"
                     + git_line(self.root, "update-index --chmod=+x <file>") + "(or with --chmod=-x) and commit"
                     if (git_out(self.root, "config", "--type=bool", "core.fileMode") or "").strip() == "false" else "")
            self.miss("design", f"the code changed after the design gate judged it (at commit "
                                f"{one_line(str(code.get('commit')))[:12]}); on this commit run again, in this order"
                                + self.recorder("design --green", "record", "gate --gate pre_release")
                                + f"These are the commands of the conductor-kernel that the gate compared the code with{modes}")
        review = data.get("to_review")
        review = [f"design, to be reviewed: {one_line(r)}" for r in review]
        self.notes += review
        self.checks["design"] = {"to_review": review, "dropped_by_operator": [
            {k: one_line(d[k]) if d.get(k) not in (None, "") else None for k in ("finding", "words", "at")}
            for d in data["dropped_by_operator"]]}

    def check_docs(self) -> None:
        readme = next((self.work / n for n in README_NAMES
                       if inside(self.work, self.work / n) and (self.work / n).is_file()), None)
        docs: dict[str, Any] = {}
        if readme is None:
            self.miss("readme", "no README at the project root")
        else:
            text = readme.read_text(encoding="utf-8", errors="replace")
            chars = len(re.sub(r"\s+", "", text))
            docs["readme"] = {"path": readme.name, "characters": chars}
            if chars < README_MIN_CHARS:
                self.miss("readme", f"{readme.name} has {chars} characters of text; a user README needs at least "
                                    f"{README_MIN_CHARS} (what it is, how to install, run and test it)")
        is_api, why = self._is_api()
        docs["api"] = {"is_api": is_api, "because": why}
        if is_api:
            found = self._api_docs()
            docs["api"]["docs"] = found
            if not found:
                self.miss("api_docs", f"the project is an API ({why}) but has no API docs: add an OpenAPI document "
                                      "(openapi.json/yaml at the root or in docs/) or docs/API.md")
        self.checks["docs"] = docs

    def _is_api(self) -> tuple[bool, str]:
        if isinstance(self.config.get("api"), bool):
            return self.config["api"], f"{CONFIG_FILE} api"
        # conductor-state.json is rewritten while the conductor works and is not part of the clean-tree
        # check, so it can only add the requirement; turning it off takes the committed config.
        chars = (self.state or {}).get("project_characteristics")
        if isinstance(chars, dict) and chars.get("has_api") is True:
            return True, f"{self.state_file} project_characteristics.has_api"
        py_text = ""
        for name in ("pyproject.toml", "setup.py", "setup.cfg", "Pipfile"):
            if (self.work / name).is_file():
                py_text += (self.work / name).read_text(encoding="utf-8", errors="replace").lower()
        for req in self.work.glob("requirements*.txt"):
            py_text += req.read_text(encoding="utf-8", errors="replace").lower()
        for fw in PY_API_FRAMEWORKS:
            if re.search(rf"(^|[\s\"'\[,(]){re.escape(fw)}([\s\"'\]=<>~!;,\[)]|$)", py_text, re.M):
                return True, f"depends on {fw}"
        pkg = read_json(self.work / "package.json") if (self.work / "package.json").is_file() else None
        if isinstance(pkg, dict):
            deps = {}
            for key in ("dependencies", "devDependencies"):
                if isinstance(pkg.get(key), dict):
                    deps.update(pkg[key])
            for fw in JS_API_FRAMEWORKS:
                if fw in deps:
                    return True, f"depends on {fw}"
        if self._api_docs():
            return True, "it ships an API document"
        return False, "no API framework dependency found"

    def _api_docs(self) -> list[str]:
        """API docs present in the project. Paths are compared by file identity, so a case-insensitive
        file system does not list docs/API.md twice as docs/api.md."""
        found: list[str] = []
        seen: set[tuple[int, int]] = set()

        def take(p: Path) -> None:
            if inside(self.work, p) and p.is_file() and p.stat().st_size > 0:
                st = p.stat()
                if (st.st_dev, st.st_ino) not in seen:
                    seen.add((st.st_dev, st.st_ino))
                    found.append(rel(self.work, p))

        for d in API_SPEC_DIRS:
            for n in API_SPEC_NAMES:
                take(self.work / (d + n))
        for n in API_DOC_FILES:
            take(self.work / n)
        api_dir = self.work / "docs" / "api"
        if api_dir.is_dir() and not api_dir.is_symlink():
            for p in sorted(api_dir.iterdir()):
                if p.suffix in (".md", ".html", ".json", ".yaml", ".yml"):
                    take(p)
        return found

    # ---------- compliance report ----------

    def bpc_path(self) -> str | None:
        explicit = os.environ.get("BPC_BIN")
        if explicit:
            return explicit if os.path.isfile(explicit) and os.access(explicit, os.X_OK) else None
        return shutil.which("bpc")

    def check_bpc_available(self) -> str | None:
        bpc = self.bpc_path()
        if bpc is None:
            where = f"BPC_BIN={os.environ['BPC_BIN']} is not an executable file" if os.environ.get("BPC_BIN") \
                else "bpc is not on PATH"
            self.miss("compliance_report", f"bpc is not available ({where}); install the bulletproof-compliance "
                                           "plugin, which provides bpc")
        return bpc

    def run_bpc(self, bpc: str) -> bool:
        assert self.out is not None
        report_json = self.out / "compliance-report.json"
        report_md = self.out / "compliance-report.md"
        timeout = self.timeouts["CONDUCTOR_RC_BPC_TIMEOUT"]
        log = self.out / "compliance-report.log"
        rc, out = run([bpc, "report", "--path", str(self.root), "--format", "json", "--out", str(report_json)],
                      self.root, log=log, timeout=timeout)
        self.byproducts.append(log)
        model = read_json(report_json) if rc == 0 and report_json.is_file() else None
        if not isinstance(model, dict):
            tail = out.strip().splitlines()[-6:]
            why = "found no build evidence" if rc == 3 else f"failed (exit {rc})"
            self.miss("compliance_report", f"bpc report {why}: {' | '.join(tail)[:600]}; log {rel(self.root, log)}")
            return False
        rc2, out2 = run([bpc, "report", "--path", str(self.root), "--format", "markdown", "--out", str(report_md)],
                        self.root, timeout=timeout)
        self.byproducts.append(report_json)
        if rc2 == 0 and report_md.is_file():
            self.byproducts.append(report_md)
        else:
            self.notes.append(f"bpc report --format markdown failed (exit {rc2}); the JSON report is attached")
        summary = model.get("summary") if isinstance(model.get("summary"), dict) else {}
        yard = [{"framework": y.get("framework"), "verdict": y.get("verdict")}
                for y in model.get("yardstick") or [] if isinstance(y, dict)]
        if any(str(y["framework"]).startswith("slsa") and y["verdict"] == "pass" for y in yard):
            self.notes.append("bpc's SLSA verdict is a pass because a signed provenance envelope exists; bpc does "
                              "not verify the signature or the builder. The level this build reached is SLSA "
                              "Build L1.")
        self.checks["compliance_report"] = {
            "bpc": bpc, "report": rel(self.root, report_json),
            "markdown": rel(self.root, report_md) if report_md.is_file() else None,
            "summary": {k: summary.get(k) for k in ("pass", "fail", "no_evidence")}, "yardstick": yard}
        return True

    # ---------- artifacts, provenance, tag ----------

    def build_artifacts(self) -> None:
        assert self.out is not None and self.commit is not None and self.tag is not None
        name = re.sub(r"[^A-Za-z0-9._-]+", "-", str((self.state or {}).get("project_name") or self.root.name)) \
            .strip("-") or "project"
        src = self.out / f"{name}-{self.tag}.src.tar"
        rc, out = run([GIT, "archive", "--format=tar", f"--prefix={name}-{self.tag}/", "-o", str(src),
                       self.commit], self.root, timeout=600)
        if rc != 0 or not src.is_file():
            self.miss("artifacts", f"git archive of {self.commit} failed (exit {rc}): {out.strip()[-200:]}")
            return
        self.artifacts.append(src)
        build = self.config.get("build_command")
        if build:
            unresolved = self.resolve_command(build[0]) is None
            log = self.out / "build.log"
            rc, bout = run(list(build), self.work, log=log, env={**NO_BYTECODE, **self.cache_env()},
                           timeout=self.timeouts["CONDUCTOR_RC_BUILD_TIMEOUT"], project=True)
            self.byproducts.append(log)
            if rc != 0:
                hint = missing_command_hint(127, f"{build[0]}: not found") if rc is None and unresolved \
                    else missing_command_hint(rc, bout)
                self.miss("artifacts", f"build_command failed (exit {rc}); log {rel(self.root, log)}{hint}")
                return
        # The build ran in the checkout, which is removed at the end: its artifacts are kept in the evidence.
        art_dir = self.out / "artifacts"
        for pattern in self.config.get("artifacts") or []:
            matches = sorted(Path(p) for p in glob.glob(str(self.work / pattern))
                             if inside(self.work, Path(p)) and Path(p).is_file())
            if not matches:
                self.miss("artifacts", f"artifact pattern {pattern!r} matched no file")
            for m in matches:
                self.expected_outputs.append(m.relative_to(self.work).as_posix())
                art_dir.mkdir(exist_ok=True)
                copy = art_dir / m.name
                if copy.exists() or not re.fullmatch(r"[A-Za-z0-9._+-]+", m.name):
                    self.miss("artifacts", f"artifact {m.name!r} has the name of another artifact or characters "
                                           "outside A-Z a-z 0-9 . _ + -")
                    continue
                shutil.copyfile(m, copy)
                self.artifacts.append(copy)

    def provenance(self) -> tuple[dict[str, Any], bytes]:
        assert self.commit is not None and self.tag is not None
        remote = git_out(self.root, "remote", "get-url", "origin")
        repo = scrub_url(remote) if remote else None
        source: dict[str, Any] = {"name": "source", "digest": {"gitCommit": self.commit}}
        if repo:
            source["uri"] = f"git+{repo}@refs/tags/{self.tag}"
        deps = [source]
        for name in LOCKFILES:
            p = self.work / name
            if p.is_file() and not p.is_symlink():
                deps.append({"name": name, "digest": {"sha256": sha256_file(p)}})
        for p in sorted(self.work.glob("requirements*.txt")):
            if p.is_file() and not p.is_symlink():
                deps.append({"name": p.name, "digest": {"sha256": sha256_file(p)}})
        hosted = os.environ.get("GITHUB_ACTIONS") == "true"
        if hosted and os.environ.get("GITHUB_WORKFLOW_REF"):
            builder_id = f"https://github.com/{os.environ['GITHUB_WORKFLOW_REF']}"
        else:
            builder_id = BUILD_TYPE.rsplit("/", 1)[0] + "@local"
        tests = [{"suite": s.get("suite"), "runner": s.get("runner")} for s in self.checks.get("tests") or []]
        statement = {
            "_type": "https://in-toto.io/Statement/v1",
            "subject": [{"name": p.name, "digest": {"sha256": sha256_file(p)}} for p in self.artifacts],
            "predicateType": "https://slsa.dev/provenance/v1",
            "predicate": {
                "buildDefinition": {
                    "buildType": BUILD_TYPE,
                    "externalParameters": {"repository": repo, "ref": f"refs/tags/{self.tag}",
                                           "commit": self.commit, "version": self.version},
                    "internalParameters": {"tests": tests,
                                           "build_command": self.config.get("build_command"),
                                           "scanners": sorted((self.checks.get("scans") or {})
                                                              .get("covered", {}).values())},
                    "resolvedDependencies": deps,
                },
                "runDetails": {
                    "builder": {"id": builder_id, "version": {"conductor-dev": plugin_version()}},
                    "metadata": {"invocationId": build_id(self.state) or str(uuid.uuid4()),
                                 "startedOn": self.started, "finishedOn": now()},
                    "byproducts": [{"name": rel(self.root, p), "digest": {"sha256": sha256_file(p)}}
                                   for p in dict.fromkeys(self.byproducts) if p.is_file()],
                },
            },
        }
        payload = json.dumps(statement, sort_keys=True, separators=(",", ":")).encode("utf-8")
        return statement, payload

    def sign(self, payload: bytes) -> tuple[list[dict[str, str]], str | None]:
        """DSSE signatures over the payload with CONDUCTOR_RC_SIGNING_KEY, or ([], None) when unset."""
        assert self.out is not None
        key = os.environ.get("CONDUCTOR_RC_SIGNING_KEY")
        if not key:
            return [], None
        if not os.path.isfile(key):
            raise SigningError("CONDUCTOR_RC_SIGNING_KEY does not name a file")
        openssl = shutil.which("openssl")
        if openssl is None:
            raise SigningError("openssl is not installed")
        passin = "env:CONDUCTOR_RC_SIGNING_KEY_PASSPHRASE" if os.environ.get("CONDUCTOR_RC_SIGNING_KEY_PASSPHRASE") \
            else "pass:"
        pae = dsse_pae(IN_TOTO_PAYLOAD, payload)
        with tempfile.TemporaryDirectory(dir=str(self.out)) as tmp:
            t = Path(tmp)
            (t / "pae").write_bytes(pae)
            pub = self.out / "provenance-signing-key.pub.pem"
            rc, out = run([openssl, "pkey", "-in", key, "-passin", passin, "-pubout", "-out", str(pub)], self.root,
                          timeout=60, secrets=True)
            if rc != 0:
                raise SigningError(f"openssl could not read the key (exit {rc})")
            rc, text = run([openssl, "pkey", "-pubin", "-in", str(pub), "-noout", "-text"], self.root, timeout=60)
            if rc != 0:
                raise SigningError("openssl could not read the public key")
            if text.lstrip().startswith("ED25519"):
                sign = [openssl, "pkeyutl", "-sign", "-inkey", key, "-passin", passin, "-rawin",
                        "-in", str(t / "pae"), "-out", str(t / "sig")]
                verify = [openssl, "pkeyutl", "-verify", "-pubin", "-inkey", str(pub), "-rawin",
                          "-in", str(t / "pae"), "-sigfile", str(t / "sig")]
            elif "ASN1 OID" in text:
                sign = [openssl, "dgst", "-sha256", "-sign", key, "-passin", passin, "-out", str(t / "sig"),
                        str(t / "pae")]
                verify = [openssl, "dgst", "-sha256", "-verify", str(pub), "-signature", str(t / "sig"),
                          str(t / "pae")]
            else:
                raise SigningError("the key is neither Ed25519 nor ECDSA; use one of those")
            rc, _ = run(sign, self.root, timeout=60, secrets=True)
            if rc != 0 or not (t / "sig").is_file():
                raise SigningError(f"openssl could not sign (exit {rc})")
            rc, _ = run(verify, self.root, timeout=60)
            if rc != 0:
                raise SigningError("the signature did not verify against the key's public half")
            rc, der = run_bytes([openssl, "pkey", "-pubin", "-in", str(pub), "-outform", "DER"], self.root)
            if rc != 0:
                raise SigningError("openssl could not export the public key")
            keyid = hashlib.sha256(der).hexdigest()
            sig = base64.b64encode((t / "sig").read_bytes()).decode("ascii")
        self.byproducts.append(pub)
        return [{"keyid": keyid, "sig": sig}], keyid

    def create_tag(self, message: str) -> bool:
        assert self.tag is not None and self.commit is not None
        # On stdin: one argument may hold 128 KB on Linux.
        rc, out = run([GIT, "tag", "-a", self.tag, "-F", "-", self.commit], self.root, timeout=300, stdin=message.encode("utf-8", "replace"))
        if rc != 0:
            self.miss("tag", f"git tag failed (exit {rc}): {out.strip()[-300:]}")
            return False
        kind = git_out(self.root, "cat-file", "-t", f"refs/tags/{self.tag}")
        target = git_out(self.root, "rev-parse", f"refs/tags/{self.tag}^{{commit}}")
        if (kind or "").strip() != "tag" or (target or "").strip() != self.commit:
            self.miss("tag", f"{self.tag} is not an annotated tag of {self.commit}")
            return False
        return True


def report_mtime(root: Path, relpath: str) -> int | None:
    """Modification time (ns) of a report file inside root, or None when there is none."""
    p = root / relpath
    return p.stat().st_mtime_ns if inside(root, p) and p.is_file() else None


class SigningError(Exception):
    pass


def gitleaks_rules_config(exe: str) -> str | None:
    """gitleaks' default config, read from the binary that will run (it embeds the TOML text), without its
    top-level [allowlist] / [[allowlists]] tables: the default rules (with their own per-rule allowlists), and
    none of the global allowlist that skips whole files such as *.gitleaks.toml, lock files and node_modules/
    (`[extend] useDefault` keeps it, and a child config cannot remove it). A per-rule allowlist that goes by
    the path alone is left out too: a repository could give a file such a name. One that also asks for a text stays.
    None when the text is not found or does not parse as a config with rules."""
    try:
        data = Path(exe).resolve().read_bytes()
    except OSError:
        return None
    i = data.find(GITLEAKS_DEFAULT_TITLE)
    if i < 0:
        return None
    m = re.compile(rb"[\t\n\r\x20-\x7e]*").match(data, i)
    text = data[i:m.end() if m else i].decode("ascii")
    tables = re.split(r"^(?=\[\[?[A-Za-z0-9_.-]+\]\]?\s*$)", text, flags=re.M)
    config = "".join(t for t in tables if not re.match(r"\[\[?allowlists?\]", t)
                     and not (re.match(r"\[\[?rules\.allowlists?\]", t) and re.search(r"^\s*paths\s*=", t, re.M)
                              and not (re.search(r'^\s*condition\s*=\s*"AND"', t, re.M) and re.search(r"^\s*regexes\s*=", t, re.M))))
    if config.count("[[rules]]") < 1:
        return None
    try:
        import tomllib  # Python 3.11+
    except ImportError:
        return config
    try:
        doc = tomllib.loads(config)
    except ValueError:
        return None
    rules = doc.get("rules")
    if not (isinstance(rules, list) and rules) or "allowlist" in doc or "allowlists" in doc:
        return None
    return config


def run_bytes(argv: list[str], cwd: Path, timeout: int = 60) -> tuple[int | None, bytes]:
    """Run argv (never through a shell) and return (exit code, stdout); stderr is discarded."""
    try:
        proc = subprocess.run(argv, cwd=str(cwd), stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, timeout=timeout)
    except (OSError, subprocess.TimeoutExpired):
        return None, b""
    return proc.returncode, proc.stdout


def dsse_pae(payload_type: str, payload: bytes) -> bytes:
    t = payload_type.encode("utf-8")
    return b"DSSEv1 %d %s %d %s" % (len(t), t, len(payload), payload)


def plugin_version() -> str | None:
    data = read_json(PLUGIN_ROOT / ".claude-plugin" / "plugin.json")
    return data.get("version") if isinstance(data, dict) else None


def build_id(state: dict[str, Any] | None) -> str | None:
    """The conductor's id for this build (audit_emitter.py `_session_id`; bpc report uses the same)."""
    if not state:
        return None
    gov = state.get("governance")
    sid = gov.get("audit_session_id") if isinstance(gov, dict) else None
    if isinstance(sid, str) and sid:
        return sid
    seed = f"{state.get('project_name', '')}{state.get('initiated_at', '')}"
    return hashlib.sha256(seed.encode("utf-8", "surrogatepass")).hexdigest()[:16]


def pyproject_version(text: str) -> str | None:
    """[project].version, else [tool.poetry].version, from pyproject.toml text."""
    return pyproject_value(text, "version")


def pyproject_value(text: str, key: str) -> str | None:
    """[project].<key>, else [tool.poetry].<key> (a string), from pyproject.toml text."""
    try:
        import tomllib  # Python 3.11+
        data = tomllib.loads(text)
        for v in ((data.get("project") or {}).get(key),
                  ((data.get("tool") or {}).get("poetry") or {}).get(key)):
            if isinstance(v, str):
                return v
        return None
    except ImportError:
        pass
    except ValueError:
        return None
    found: dict[str, str] = {}
    section = None
    for line in text.splitlines():
        s = line.strip()
        m = re.match(r"^\[([^\[\]]+)\]$", s)
        if m:
            section = m.group(1).strip()
            continue
        m = re.match(rf'^{re.escape(key)}\s*=\s*["\']([^"\']+)["\']', s)
        if m and section in ("project", "tool.poetry") and section not in found:
            found[section] = m.group(1)
    return found.get("project") or found.get("tool.poetry")


MISSING_COMMAND = re.compile(r"(?:^|[\s:'\"])([A-Za-z0-9._+-]+)'?: (?:command )?not found\b|"
                             r"env: '?([A-Za-z0-9._+-]+)'?: No such file or directory")


def missing_command_hint(rc: int | None, out: str) -> str:
    """For a run that exited 127 or printed a shell's "command not found", the command it could not find and the
    extra_tools key that puts such a tool on the project processes' PATH; "" otherwise."""
    names = list(dict.fromkeys(a or b for a, b in MISSING_COMMAND.findall(out or "")))
    if rc != 127 and not names:
        return ""
    what = ", ".join(repr(n) for n in names[:3]) if names else "a command"
    return (f" ({what} was not found: project processes get only the tools the gate resolved on PATH; if the "
            f"project needs it, list it in {CONFIG_FILE}'s extra_tools)")


def ancestor_node_files(directory: Path) -> list[str]:
    """Every ANCESTOR_NODE_FILES entry (a directory, file or link) in a parent directory of `directory`, up to
    the root."""
    return [str(anc / name) for anc in Path(os.path.realpath(directory)).parents for name in ANCESTOR_NODE_FILES
            if os.path.lexists(anc / name)]


def operator_env_vars() -> list[str]:
    """ACTIVE_ENV_VARS and every stacked conda prefix (CONDA_PREFIX_1, ...) that is set."""
    return list(ACTIVE_ENV_VARS) + sorted((k for k in os.environ if re.fullmatch(r"CONDA_PREFIX_\d+", k)),
                                          key=lambda k: int(k.rsplit("_", 1)[1]))


def operator_env_prefixes() -> list[str]:
    """Real paths of the operator's activated environments (operator_env_vars)."""
    out: list[str] = []
    for v in operator_env_vars():
        value = os.environ.get(v, "").strip()
        if value and os.path.isabs(value) and os.path.realpath(value) not in out:
            out.append(os.path.realpath(value))
    return out


def within(path: str, prefixes: list[str]) -> str | None:
    """The first of `prefixes` (real paths) that `path` (a real path) is or is inside, else None."""
    for x in prefixes:
        if path == x or path.startswith(x.rstrip(os.sep) + os.sep):
            return x
    return None


def environment_of(directory: str, excluded: list[str]) -> str | None:
    """The environment a directory belongs to: one of `excluded` (real paths) that holds it, or the nearest
    directory at or above it with conda-meta (a conda environment) or pyvenv.cfg (a virtualenv); else None."""
    real = os.path.realpath(directory)
    hit = within(real, excluded)
    if hit:
        return hit
    p = Path(real)
    for anc in (p, *p.parents):
        if (anc / "conda-meta").is_dir() or (anc / "pyvenv.cfg").is_file():
            return str(anc)
    return None


def yarn_lock_resolved(text: str) -> dict[str, str]:
    """pattern -> resolved (URL#hash) of every entry of a Yarn 1 yarn.lock; "" for an entry with no resolved
    line (a file: or link: dependency), as .yarn-integrity records it."""
    found: dict[str, str] = {}
    names: list[str] = []
    for line in text.splitlines():
        if line and not line[0].isspace() and not line.startswith("#") and line.rstrip().endswith(":"):
            names = [spec.strip().strip('"') for spec in line.rstrip()[:-1].split(",") if spec.strip()]
            found.update((n, "") for n in names)
        else:
            m = re.match(r'\s+resolved\s+"?([^"\s]+)"?\s*$', line)
            if m:
                found.update((n, m.group(1)) for n in names)
    return found


def active_env_reference(argv: list[str]) -> str | None:
    """A refusal when any argument of the test_command (a `sh -c` string included) names a path inside a prefix
    that ACTIVE_ENV_VARS names, as given or as its real path; None otherwise. A cheap check: a command can still
    reach such a path indirectly, which the threat model leaves out (it is committed content)."""
    prefixes: set[str] = set()
    for v in operator_env_vars():
        value = os.environ.get(v, "").strip()
        if value and os.path.isabs(value):
            prefixes.update(p.rstrip("/\\") for p in (value, os.path.realpath(value)))
    for arg in argv:
        for prefix in sorted(p for p in prefixes if p):
            if re.search(re.escape(prefix) + r"(?=$|[/\\\s'\";:)])", arg):
                return (f"test_command names {prefix}, inside the operator's activated environment, so it would "
                        "not run the checked-out commit in its fresh environment; name a command found on PATH or "
                        "a path in the checkout")
    return None


def conda_prefix() -> str | None:
    """The conda environment the gate's interpreter belongs to, or None: a prefix (or, for a virtualenv, its base
    interpreter's prefix) with a conda-meta directory, or the prefix $CONDA_PREFIX names. Such an interpreter is a
    full installation, so a virtualenv made from it with --system-site-packages inherits the environment's
    site-packages."""
    active = os.environ.get("CONDA_PREFIX", "").strip()
    for prefix in dict.fromkeys((sys.prefix, sys.base_prefix)):
        if (Path(prefix) / "conda-meta").is_dir() or (active and os.path.realpath(prefix) == os.path.realpath(active)):
            return prefix
    return None


def yarn_lock_versions(text: str) -> set[tuple[str, str]]:
    """(name, version) of every entry of a Yarn 1 yarn.lock: a header of comma-separated specs (`name@range`,
    the name possibly scoped or an alias) followed by its indented `version "x"` line."""
    found: set[tuple[str, str]] = set()
    names: list[str] = []
    for line in text.splitlines():
        if line and not line[0].isspace() and not line.startswith("#") and line.rstrip().endswith(":"):
            names = []
            for spec in line.rstrip()[:-1].split(","):
                spec = spec.strip().strip('"')
                if spec:
                    names.append(spec[0] + spec[1:].split("@", 1)[0])
        else:
            m = re.match(r'\s+version:?\s+"?([^"\s]+)"?\s*$', line)
            if m and names:
                found.update((n, m.group(1)) for n in names)
    return found


YARNRC_KEY = re.compile(r'"(?:[^"\\]|\\.)*"|[^\s:,"]+')
YARNRC_VALUE = re.compile(r'\s+("(?:[^"\\]|\\.)*"|[A-Za-z/.-][^\s:,]*)\s*(?:#.*)?')


def yarn_modules_folder(work: Path) -> tuple[Path, str | None]:
    """Where Yarn 1 installs the checkout's packages and writes .yarn-integrity: the folder the committed .yarnrc's
    --modules-folder names for yarn install (--install.modules-folder before --modules-folder and
    --*.modules-folder; a relative path is from the .yarnrc's directory, the checkout), else node_modules. The
    second item is a refusal: a setting in a form this cannot read (Yarn ignores some), more than one folder, or
    a folder outside the checkout (through .. or a symbolic link), where Yarn would install outside it."""
    default = work / "node_modules"
    try:
        text = (work / ".yarnrc").read_text(encoding="utf-8")
    except (OSError, UnicodeDecodeError):
        return default, None
    found: dict[str, list[str]] = {"*": [], "install": []}
    for line in text.splitlines():
        km = YARNRC_KEY.match(line)
        if not km or line[0].isspace():
            continue
        try:
            key = json.loads(km.group(0)) if km.group(0).startswith('"') else km.group(0)
        except ValueError:
            continue
        cm = re.fullmatch(r"--(?:([^.]+)\.)?modules-folder", key) if isinstance(key, str) else None
        if not cm or (cm.group(1) or "*") not in found:
            continue
        vm = YARNRC_VALUE.fullmatch(line, km.end())
        try:
            value = (json.loads(vm.group(1)) if vm.group(1).startswith('"') else vm.group(1)) if vm else None
        except ValueError:
            value = None
        if not isinstance(value, str) or not value or value in ("true", "false"):
            return default, (f"the committed .yarnrc sets the modules folder in a form the gate cannot read "
                             f"({line.strip()!r}); write it as --modules-folder <folder in the project>")
        found[cm.group(1) or "*"].append(os.path.normpath(os.path.join(work, value)))
    folders = sorted(set(found["install"] or found["*"]))
    if not folders:
        return default, None
    if len(folders) > 1:
        return default, (f"the committed .yarnrc names more than one modules folder for yarn install "
                         f"({shown(folders)}); keep one")
    folder = Path(folders[0])
    if not inside(work, folder):
        return default, (f"the committed .yarnrc's modules folder {folders[0]} is outside the checkout or reached "
                         "through a symbolic link, so Yarn 1 would install outside it; use a folder inside the "
                         "project")
    return folder, None


def yarn_unlocked(work: Path, locked: set[tuple[str, str]], modules: Path | None = None) -> list[str]:
    """Packages installed in the checkout's node_modules directories and its modules folder `modules` (any depth,
    symlinks such as linked workspaces not followed) whose directory name and version are not an entry of the
    lock. A package's own bundled dependencies are not in a Yarn 1 lock and are skipped."""
    out: list[str] = []
    for dirpath, dirnames, filenames in os.walk(work):
        d = Path(dirpath)
        dirnames[:] = [n for n in dirnames if n != ".git" and not (d / n).is_symlink()]
        parent = d.parent
        in_nm = parent.name == "node_modules" or (parent.name.startswith("@") and parent.parent.name == "node_modules")
        in_nm = in_nm or parent == modules or (parent.name.startswith("@") and parent.parent == modules)
        if not in_nm or "package.json" not in filenames or d.name.startswith("."):
            continue
        try:
            manifest = json.loads((d / "package.json").read_text(encoding="utf-8"))
        except (OSError, ValueError):
            manifest = {}
        if not isinstance(manifest, dict):
            manifest = {}
        if manifest.get("bundleDependencies") or manifest.get("bundledDependencies"):
            dirnames[:] = [n for n in dirnames if n != "node_modules"]
        name = f"{parent.name}/{d.name}" if parent.name.startswith("@") else d.name
        version = manifest.get("version")
        if isinstance(version, str) and (name, version) not in locked:
            out.append(f"{name}@{version} ({d.relative_to(work).as_posix()})")
    return sorted(out)


def error_tail(out: str) -> str:
    """The end of an installer's output that says why it failed: the lines before a usage or help text (npm
    prints `npm ci`'s help after the cause), bare prefixes dropped, at most six lines and 600 characters."""
    lines = [ln.rstrip() for ln in out.splitlines() if ln.strip() and ln.strip() not in ("npm error", "npm ERR!")]
    cut = next((i for i, ln in enumerate(lines) if re.search(r"\bUsage:", ln)), None)
    if cut:
        lines = lines[:cut]
        if len(lines) > 1 and lines[-1].startswith(("npm error", "npm ERR!")):
            lines = lines[:-1]  # npm's one-line description of the command before its usage
    return " ".join(lines[-6:])[-600:]


def read_pyproject(work: Path) -> dict[str, Any] | None:
    """pyproject.toml parsed: {} when there is none, None when it cannot be parsed (bad TOML, or no tomllib
    before Python 3.11)."""
    p = work / "pyproject.toml"
    if not p.is_file():
        return {}
    try:
        import tomllib  # Python 3.11+
        data = tomllib.loads(p.read_text(encoding="utf-8"))
    except (ImportError, ValueError, UnicodeDecodeError, OSError):
        return None
    return data if isinstance(data, dict) else None


def python_declared_dependencies(work: Path) -> list[str]:
    """Where a Python project declares dependencies: [project].dependencies, optional-dependencies (the gate
    cannot tell which extras its tests use), [dependency-groups], Poetry's dependency tables, requirements*.txt
    files, setup.cfg's install_requires or extras_require, a setup.py naming either, or a Pipfile."""
    found: list[str] = []
    data = read_pyproject(work)
    if data is None:
        found.append("pyproject.toml, which could not be parsed")
        data = {}
    if data:
        project = data.get("project") if isinstance(data.get("project"), dict) else {}
        if project.get("dependencies"):
            found.append("[project].dependencies")
        if project.get("optional-dependencies"):
            found.append("[project].optional-dependencies")
        if data.get("dependency-groups"):
            found.append("[dependency-groups]")
        poetry = (data.get("tool") or {}).get("poetry") if isinstance(data.get("tool"), dict) else None
        if isinstance(poetry, dict):
            deps = poetry.get("dependencies") if isinstance(poetry.get("dependencies"), dict) else {}
            groups = poetry.get("group") if isinstance(poetry.get("group"), dict) else {}
            if [k for k in deps if k != "python"] or any(isinstance(g, dict) and g.get("dependencies")
                                                         for g in groups.values()):
                found.append("[tool.poetry] dependencies")
    if any(p.is_file() for p in work.glob("requirements*.txt")):
        found.append("requirements*.txt")
    for name, marks in (("setup.cfg", ("install_requires", "extras_require")),
                        ("setup.py", ("install_requires", "extras_require"))):
        p = work / name
        if p.is_file() and any(m in p.read_text(encoding="utf-8", errors="replace") for m in marks):
            found.append(f"{name} install_requires/extras_require")
    if (work / "Pipfile").is_file():
        found.append("Pipfile")
    return found


def python_build_system(work: Path) -> str | None:
    """The module of the project's build backend when it declares a build system ([build-system] in
    pyproject.toml, or a setup.py / setup.cfg: setuptools), else None (the project is not installable; its
    modules come from the import roots)."""
    data = read_pyproject(work)
    if data is None:
        text = (work / "pyproject.toml").read_text(encoding="utf-8", errors="replace")
        return "setuptools.build_meta" if "[build-system]" in text else None
    if data:
        bs = data.get("build-system")
        if isinstance(bs, dict):
            backend = bs.get("build-backend")
            mod = backend.split(":", 1)[0].strip() if isinstance(backend, str) and backend.strip() \
                else "setuptools.build_meta"
            return mod if all(part.isidentifier() for part in mod.split(".")) else "setuptools.build_meta"
    if (work / "setup.py").is_file() or (work / "setup.cfg").is_file():
        return "setuptools"
    return None


REQUIREMENT_PIN = re.compile(r"^[A-Za-z0-9][A-Za-z0-9._-]*(\[[^\]]*\])?\s*===?\s*[^\s,;*<>=!~]+\s*(;.*)?$")


def requirement_location_ok(target: str, path: Path, work: Path, url_ok: bool) -> bool:
    """A requirements file's local target (a path, a file: URL, a --find-links or index location): only a relative
    path that resolves inside the checkout, never an absolute path or one outside it (the working tree's ignored
    wheels, for one). With url_ok, an http(s) URL (an index) is fine too."""
    m = re.match(r"^([A-Za-z][A-Za-z0-9+.-]*):", target)
    if m and m.group(1).lower() in ("http", "https") and len(m.group(1)) > 1:
        return url_ok
    if m and m.group(1).lower() == "file":
        target = unquote(target[5:])
        if target.startswith("//"):
            return False  # file://host/path or file:///path: absolute
    elif m and len(m.group(1)) > 1:
        return False  # another scheme
    if os.path.isabs(target) or (m and len(m.group(1)) == 1):
        return False  # absolute (a Windows drive letter included)
    r, w = str((path.parent / target).resolve()), str(work.resolve())
    return r == w or r.startswith(w + os.sep)


def requirements_pinned(path: Path, work: Path, seen: set[Path] | None = None) -> bool:
    """True when the requirements file pins every requirement: name==version (markers allowed), a direct URL
    with a hash, or a relative path inside the checkout (committed code); -r / -c includes must be pinned the
    same way. Option lines (--hash, index options) are allowed, but a --find-links or index location must be an
    http(s) URL or a relative path inside the checkout (requirement_location_ok)."""
    seen = seen or set()
    try:
        rp = path.resolve()
        text = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return False
    if rp in seen:
        return True
    seen.add(rp)
    for raw in re.sub(r"\\\r?\n", " ", text).splitlines():
        line = re.sub(r"(^|\s)#.*$", "", raw).strip()
        if not line:
            continue
        head, *rest = line.split(" --hash", 1)
        head = head.strip()
        hashed = bool(rest) or "--hash=" in line
        m = re.match(r"^(-r|--requirement|-c|--constraint)[\s=]+(\S+)$", head)
        if m:
            inc = (path.parent / m.group(2))
            if not inside(work, inc) or not requirements_pinned(inc, work, seen):
                return False
            continue
        m = re.match(r"^(--find-links|--index-url|--extra-index-url|-f|-i)(?:\s*=\s*|\s+)?(\S+)$", head)
        if m:
            if not requirement_location_ok(m.group(2), path, work, url_ok=True):
                return False
            continue
        m = re.match(r"^(?:-e|--editable)[\s=]+(\S+)$", head)
        target = m.group(1) if m else head
        if target.startswith((".", "/")) or target.startswith("file:"):
            if not requirement_location_ok(target, path, work, url_ok=False):
                return False
            continue
        if m:
            return False  # an editable install of anything but committed code is not pinned
        if head.startswith("-"):
            continue  # an option line (index, find-links, binary options)
        if " @ " in head:
            url = head.split(" @ ", 1)[1].split(";", 1)[0].strip()
            if not (hashed or "#sha256=" in head) or (
                    url.startswith("file:") and not requirement_location_ok(url.split("#", 1)[0], path, work, False)):
                return False
            continue
        if not REQUIREMENT_PIN.match(head):
            return False
    return True


def modules_in(d: Path, require_init: bool) -> set[str]:
    """Top-level module names a sys.path entry d provides: .py modules and packages (a directory named like an
    identifier with __init__.py, or, unless require_init, any such directory holding a .py file: a namespace
    package)."""
    names: set[str] = set()
    try:
        entries = sorted(d.iterdir())
    except OSError:
        return names
    for e in entries:
        n = e.name
        if e.is_dir() and n.isidentifier() and n != "__pycache__":
            if (e / "__init__.py").is_file() or (not require_init and next(e.rglob("*.py"), None) is not None):
                names.add(n)
        elif e.is_file() and e.suffix == ".py" and e.stem.isidentifier():
            names.add(e.stem)
    return names


def distribution_modules(dist_info: Path) -> set[str]:
    """Module names an installed distribution provides: its top_level.txt, else the first component of each
    file in its RECORD (metadata, scripts outside site-packages and caches left out); and, for a top-level
    directory its RECORD lists without an __init__.py (a namespace package), the dotted names of the packages
    and modules it installs inside it."""
    record = dist_info / "RECORD"
    paths = [line.split(",", 1)[0] for line in (record.read_text(encoding="utf-8", errors="replace").splitlines()
                                                 if record.is_file() else [])]
    names: set[str] = set()
    top = dist_info / "top_level.txt"
    if top.is_file():
        names = {n.strip() for n in top.read_text(encoding="utf-8", errors="replace").splitlines()
                 if n.strip().isidentifier()}
    for path in paths:
        first = path.split("/", 1)
        head = first[0]
        if top.is_file():
            pass
        elif len(first) == 2 and head.isidentifier() and head != "__pycache__":
            names.add(head)
        elif len(first) == 1 and head.endswith(".py") and head[:-3].isidentifier():
            names.add(head[:-3])
    listed = set(paths)
    for path in paths:
        parts = path.split("/")
        if len(parts) >= 3 and parts[0] in names and f"{parts[0]}/__init__.py" not in listed \
                and parts[1].isidentifier() and parts[1] != "__pycache__":
            names.add(f"{parts[0]}.{parts[1]}")
        elif len(parts) == 2 and parts[0] in names and f"{parts[0]}/__init__.py" not in listed \
                and parts[1].endswith(".py") and parts[1][:-3].isidentifier():
            names.add(f"{parts[0]}.{parts[1][:-3]}")
    return names


def pytest_counts(output: str) -> dict[str, int]:
    counts: dict[str, int] = {}
    lines = [ln for ln in output.splitlines() if re.search(r"\bin [\d.]+s\b", ln)]
    if lines:
        for n, word in re.findall(r"(\d+) (passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?)",
                                  lines[-1]):
            counts[word.rstrip("s") if word in ("errors", "warnings") else word] = int(n)
    return counts


def runner_passed(output: str) -> tuple[int | None, str | None]:
    """(tests passed, runners) from the summaries common test runners (KNOWN_RUNNERS) print at the end of a
    run, or (None, None) when the output carries none this gate can read. With more than one summary the
    smallest count wins, so a run where any runner passed nothing (all skipped, none found) is not a pass,
    whatever else the output prints."""
    text = ANSI.sub("", output)
    found: list[tuple[int, str]] = []

    def last(pattern: str) -> Any:
        hits = re.findall(pattern, text, re.M)
        return hits[-1] if hits else None

    line = last(r"^\s*Tests:?\s+(.*(?:\btotal\b|\(\d+\)).*)$")  # jest "Tests: 2 passed, 2 total"; vitest "(2)"
    if line is not None:
        m = re.search(r"(\d+) passed", line)
        found.append((int(m.group(1)) if m else 0, "jest/vitest"))
    n = last(r"^\s*(\d+) passing\b")
    if n is not None:
        found.append((int(n), "mocha"))
    n = last(r"^(?:#|\u2139)\s*pass\s+(\d+)\s*$")
    if n is not None:
        found.append((int(n), "node --test/TAP"))
    n = last(r"^\s*(\d+) tests? passed\b")
    if n is not None:
        found.append((int(n), "ava"))
    m = last(r"^\s*(\d+) (?:specs?|examples?), (\d+) failures?(?:, (\d+) pending)?")
    if m is not None:
        found.append((max(int(m[0]) - int(m[1]) - int(m[2] or 0), 0), "jasmine/rspec"))
    n = last(r"^test result: \w+\. (\d+) passed;")
    if n is not None:
        found.append((int(n), "cargo test"))
    ran = last(r"^Ran (\d+) tests? in [\d.]+s\s*$")
    if ran is not None:
        status = last(r"^(?:OK|FAILED)\b(.*)$") or ""
        other = sum(int(k) for k in re.findall(r"(?:failures|errors|skipped|expected failures)=(\d+)", status))
        found.append((max(int(ran) - other, 0), "unittest"))
    go = len(re.findall(r"^\s*--- PASS: ", text, re.M))
    if go:
        found.append((go, "go test -v"))
    words = r"(?:passed|failed|errors?|skipped|xfailed|xpassed|deselected|warnings?)"
    summary = last(rf"^=*\s*((?:\d+ {words}(?:, )?)+.*\bin [\d.]+s\b.*|no tests ran in [\d.]+s\b.*)$")
    if summary is not None:
        found.append((pytest_counts(summary).get("passed", 0), "pytest"))
    if not found:
        return None, None
    return min(n for n, _ in found), "+".join(r for _, r in found)


def _score(props: dict[str, Any]) -> float | None:
    """The security-severity when it is a number from 0 up, else None: "nan", -1 or true states no severity. More than 10
    is no valid score, but it counts as the highest, never as nothing."""
    value = props.get("security-severity")
    try:
        score = float(value) if not isinstance(value, bool) else math.nan
    except (TypeError, ValueError):
        return None
    except OverflowError:  # a whole number too large for a float
        score = math.inf if value > 0 else -math.inf
    return score if score >= 0 else None


def _level(props: list[Any]) -> str:
    """CRITICAL, HIGH, MEDIUM or "" (none is stated); the highest that any of the properties states."""
    found = set()
    for p in props:
        if not isinstance(p, dict):
            continue
        if (score := _score(p)) is not None:
            found |= {k for k, least in SECURITY_SEVERITY.items() if score >= least}
        tags = p["tags"] if isinstance(p.get("tags"), list) else []
        found |= {LEVEL_OF_WORD.get(str(w).strip().upper(), "") for w in [p.get("severity", ""), *tags]}
    return next((k for k in SECURITY_SEVERITY if k in found), "")


def sarif_findings(path: Path, tool: str, side: dict[tuple[str, str, int], str] | None = None,
                   content: Any = None,
                   unknown_is_critical: bool = True) -> list[dict[str, Any]]:
    """Every result of a SARIF report: its key (see EXCEPTION_KEY), whether it is CRITICAL, HIGH or MEDIUM and whether its
    severity was unknown (see SECURITY_SEVERITY). `side` maps (ruleId, path, line) to a severity the
    tool reported elsewhere (semgrep's JSON). `content(uri, start, end, commit[, most])` returns the flagged source
    lines, for the key's content hash and for "text", the hash of all of them; without it, or when it has none, the result's snippet, else its message, is
    hashed."""
    data = read_json(path) if path.is_file() else None
    out: list[dict[str, Any]] = []
    for run_ in (data.get("runs") if isinstance(data, dict) and isinstance(data.get("runs"), list) else []):
        if not isinstance(run_, dict):
            continue
        rules = ((run_.get("tool") or {}).get("driver") or {}).get("rules") or []
        rules = [r for r in rules if isinstance(r, dict)] if isinstance(rules, list) else []
        by_id = {str(r.get("id")): r for r in rules}
        for res in run_.get("results") or []:
            if not isinstance(res, dict):
                continue
            idx = res.get("ruleIndex")
            rule = by_id.get(str(res.get("ruleId"))) or (rules[idx] if isinstance(idx, int) and 0 <= idx < len(rules)
                                                         else {})
            rule_id = str(res.get("ruleId") or rule.get("id") or "unknown")
            loc = (res.get("locations") or [{}])[0] if isinstance(res.get("locations"), list) else {}
            phys = (loc or {}).get("physicalLocation") or {}
            uri = str((phys.get("artifactLocation") or {}).get("uri") or "")
            region = phys.get("region") or {}
            line = region.get("startLine") or 0
            key = f"sarif:{tool}:{rule_id}@{uri}:{line}" + (f":{region['startColumn']}" if region.get("startColumn")
                                                             else "")
            pfp = res.get("partialFingerprints")
            commit = pfp["commitSha"] if isinstance(pfp, dict) and isinstance(pfp.get("commitSha"), str) \
                and pfp["commitSha"] else None
            if commit:
                key += f"@{commit}"
            start = line if isinstance(line, int) else 0
            end = region.get("endLine") if isinstance(region.get("endLine"), int) else start
            text = content(uri, start, end, commit) if content is not None else None
            if text is None:
                snippet = region.get("snippet") if isinstance(region.get("snippet"), dict) else {}
                msg = res.get("message") if isinstance(res.get("message"), dict) else {}
                text = str(snippet.get("text") or msg.get("text") or "").strip()
            whole = content(uri, start, end, commit, sys.maxsize) if content is not None else None
            key += "#" + hashlib.sha256(text.encode("utf-8", "surrogateescape")).hexdigest()[:16]
            props = [res.get("properties"), rule.get("properties")]
            level = _level(props)
            known = level or _severity_stated(props)
            stated = (side or {}).get((rule_id, uri, int(line) if isinstance(line, int) else 0))
            if stated:
                known, level = True, _level([{"severity": level}, {"severity": stated}])
            unknown = not known and unknown_is_critical
            out.append({"key": key, "critical": level == "CRITICAL" or unknown, "high": level == "HIGH", "medium": level == "MEDIUM", "unknown": unknown,
                        "text": hashlib.sha256(whole.encode("utf-8", "surrogateescape")).hexdigest() if whole is not None else None})
    return out


def _severity_stated(props: list[Any]) -> bool:
    """True when result or rule properties state a severity (a number, a severity word, or a severity tag)."""
    for p in props:
        if not isinstance(p, dict):
            continue
        if _score(p) is not None:
            return True
        if str(p.get("severity", "")).strip().upper() in SEVERITY_WORDS:
            return True
        if isinstance(p.get("tags"), list) and any(str(t).upper() in SEVERITY_WORDS for t in p["tags"]):
            return True
    return False


def semgrep_severities(path: Path) -> dict[tuple[str, str, int], str]:
    """(check_id, path, start line) -> extra.severity from semgrep's JSON output; the highest wins a tie."""
    data = read_json(path) if path.is_file() else None
    out: dict[tuple[str, str, int], str] = {}
    for r in (data.get("results") if isinstance(data, dict) and isinstance(data.get("results"), list) else []):
        if not isinstance(r, dict):
            continue
        k = (str(r.get("check_id")), str(r.get("path")), int((r.get("start") or {}).get("line") or 0))
        sev = str((r.get("extra") or {}).get("severity") or "").strip().upper()
        if sev:
            out[k] = _level([{"severity": sev}, {"severity": out.get(k, "")}]) or sev
    return out


@functools.lru_cache(maxsize=None)
def hardening_rule() -> Any:
    """scripts/hardening-verdict.py: the rule of the hardening loop, so that the gate has no second one."""
    spec = importlib.util.spec_from_file_location("hardening_verdict", Path(__file__).resolve().parent / "hardening-verdict.py")
    assert spec is not None and spec.loader is not None
    module = importlib.util.module_from_spec(spec)
    spec.loader.exec_module(module)
    return module


def with_hardening_rule(hits: list[dict[str, Any]], rows: Any, root: str) -> list[dict[str, Any]]:
    """The findings with what that rule says: `hardening` (the kind), `group` (its key) and `what` (its title)."""
    judged = hardening_rule().judge([r for r in rows if isinstance(r, dict)] if isinstance(rows, list) else [], root, "/", {})
    of = {f"codehardener:{i}": e for kind in ("fix", "unplaced", "needsReason", "repository") for e in judged[kind] for i in e["ids"]}
    return [{**f, "hardening": of[f["key"]]["kind"], "group": of[f["key"]]["key"], "what": of[f["key"]]["title"]} if f["key"] in of else f
            for f in hits]


def codehardener_findings(findings: list[Any]) -> list[dict[str, Any]]:
    """Code Hardener's findings (every status): key codehardener:<id>; CRITICAL or HIGH by its severity, CRITICAL when the
    severity is missing or not a severity word; a secrets finding when the hardening rule's is_secret says so. A
    finding without an id is refused before this (Gate._codehardener_findings)."""
    out = []
    for f in findings:
        if isinstance(f, dict) and f.get("id") is not None:
            sev = str(f.get("severity") or "").strip().upper()
            unknown = sev not in SEVERITY_WORDS
            out.append({"key": f"codehardener:{f['id']}", "critical": sev == "CRITICAL" or unknown,
                        "high": LEVEL_OF_WORD.get(sev) == "HIGH", "unknown": unknown, "status": str(f.get("status") or "open")[:40],
                        "secrets": hardening_rule().is_secret(f)})
    return out


class RunState(NamedTuple):
    """What read_state found. `problem`: why there is no state although there should be one. `missing`: then, when it is
    missing and not unreadable, the exception key for a run that was dropped on purpose. `other`: then, what a readable
    STATE_FILE that names no run holds, for the scan recorded in it."""
    state: dict[str, Any] | None
    file: str
    problem: str | None = None
    missing: str | None = None
    other: dict[str, Any] | None = None


def names_run(state: Any) -> bool:
    return isinstance(state, dict) and any(state.get(k) not in (None, "") for k in RUN_KEYS)


def run_ids(state: Any) -> dict[str, str]:
    return {k: state[k] for k in RUN_KEYS[:3] if isinstance(state.get(k), str) and state[k]} if isinstance(state, dict) else {}


def ask_git(root: Path, *args: str) -> tuple[list[str], str]:
    """(the lines a git command prints, why they are no answer or ""). Nothing from the environment can point it at another
    repository, history or setting (GIT_*), and anything but exit 0 without a word on stderr is no answer."""
    env = {k: v for k, v in os.environ.items() if not k.upper().startswith("GIT_")}
    try:
        proc = subprocess.run([GIT, "--no-replace-objects", "-c", "core.commitGraph=false", *args], cwd=str(root), stdin=subprocess.DEVNULL,
                              capture_output=True, timeout=HISTORY_LIMIT, env={**env, "GIT_TERMINAL_PROMPT": "0", "GIT_NO_LAZY_FETCH": "1", "LC_ALL": "C"})
    except subprocess.TimeoutExpired:
        return [], f"git {args[0]} did not end within {HISTORY_LIMIT} seconds"
    except OSError as exc:
        return [], f"git could not run ({exc.strerror})"
    said = re.sub(r"(//).*@|\?\S*", r"\1", " ".join(proc.stderr.decode("utf-8", "replace").split()))  # no credentials of a URL
    said = said if len(said) < 400 else f"{said[:200]} ... {said[-200:]}"
    if proc.returncode or said:
        return [], f"git {args[0]} ended with exit {proc.returncode}" + (f" and said: {said}" if said else "")
    return proc.stdout.decode("utf-8", "replace").splitlines(), ""


def look(root: Path, name: str) -> bytes | list[str] | None:
    """What is at `name` below root: the bytes of a file, the names in a folder, or None when the system says that nothing is
    there. Everything else is an OSError: no permission, a link to nothing, a pipe, a file that changes while it is read. The
    usual calls (exists, is_file, glob, walk) answer "no" to those."""
    path = root
    for part in name.split("/"):
        path = path / part
        try:
            os.lstat(path)
        except (FileNotFoundError, NotADirectoryError):  # nor can anything be below a file
            return None
        try:
            mode = os.stat(path).st_mode
        except FileNotFoundError:
            raise OSError(f"{rel(root, path)} is a link to nothing") from None
    if stat.S_ISDIR(mode):
        return os.listdir(path)
    if not stat.S_ISREG(mode):
        raise OSError(f"{name} is neither a file nor a folder")
    with open(path, "rb") as fh:
        before = os.fstat(fh.fileno())
        data = fh.read()
        after = os.fstat(fh.fileno())
    if (before.st_size, before.st_mtime_ns) != (after.st_size, after.st_mtime_ns):
        raise OSError(f"{name} changed while it was read")
    return data


def run_traces(root: Path) -> list[tuple[str, bytes]]:
    """(name, content) of each of RUN_TRACES that is there; an OSError when that is not certain for all of them."""
    traces = []
    for trace in RUN_TRACES:
        folder, slash, pattern = trace.rpartition("/")  # no folder: beside the state file
        listed = look(root, folder) if "*" in pattern else [pattern]
        for name in sorted(n for n in listed if fnmatch.fnmatchcase(n, pattern)) if isinstance(listed, list) else []:
            data = look(root, f"{folder}{slash}{name}")
            if isinstance(data, list) or data is None and "*" in pattern:
                raise OSError(f"{folder}{slash}{name} is a folder or went away while it was read")
            if data is not None and (name != "OPEN-ITEMS.md" or OPEN_ITEMS_HEAD in [x.rstrip() for x in data.lstrip(b"\xef\xbb\xbf").splitlines()]):
                traces.append((f"{folder}{slash}{name}", data))
    return traces


def had_run(root: Path, commit: str) -> tuple[str, list[tuple[str, bytes]], str]:
    """(HAD_RUN, NEVER_RUN or UNKNOWN_RUN, what shows the run, why it is unknown). Any commit in the history of `commit` that
    touches STATE_FILE counts, none is opened, and so does each of RUN_TRACES. Not asked for workflow-state.json: other tools use
    that name, so a run that left only such a file, removed since, is not found. The one place that gives the answer."""
    if not commit:
        return UNKNOWN_RUN, [], "there is no commit"
    try:
        traces = run_traces(root)
    except OSError as exc:
        return UNKNOWN_RUN, [], f"{rel(root, Path(str(exc.filename)))}: {exc.strerror}" if exc.filename else str(exc)
    shallow, why = ask_git(root, "rev-parse", "--is-shallow-repository")
    if not why and shallow == ["true"]:
        why = "this clone is shallow, so older commits are missing: run" + git_line(root, "fetch --unshallow")
    elif not why and shallow != ["false"]:
        why = "git rev-parse did not say whether this clone is shallow"
    commits: list[str] = []
    if not why:
        commits, why = ask_git(root, "rev-list", "--full-history", commit, "--", STATE_FILE)
        if why:
            why += "; in a clone made with --filter, this gets the rest:" + git_line(root, "fetch --refetch --no-filter")
    if not why and not all(re.fullmatch(r"[0-9a-f]{40,64}", c) for c in commits):
        why = "git rev-list did not print commits"
    if why:
        return UNKNOWN_RUN, [], why
    signs = [(f"commit {commits[0][:12]} touches {STATE_FILE}", "\n".join(sorted(commits)).encode())] if commits else []
    return (HAD_RUN if signs + traces else NEVER_RUN), signs + traces, ""


def present_state(root: Path) -> RunState | None:
    """The state file that is there: the one of STATE_FILES that names a run, else a STATE_FILE that names none (as `other`), else None.
    Two runs are a problem: nobody knows whose findings count. hardening-verdict.py writes to the file that this names."""
    unnamed, runs = None, []
    for name in STATE_FILES:
        try:
            data = look(root, name)
            if data is None:
                continue
            state = json.loads(data.decode("utf-8-sig")) if isinstance(data, bytes) else None
        except (OSError, ValueError, RecursionError):
            data, state = None, None
        if isinstance(data, bytes) and name != STATE_FILE and not names_run(state):
            continue  # another tool's file of that name
        if not isinstance(state, dict):
            return RunState(None, name, f"{name} is present but is not a readable JSON object")
        if names_run(state):
            runs.append((state, name))
        else:
            unnamed = state
    if len(runs) > 1:
        said = " and ".join(f"{name} names " + (f"the run {json.dumps([*i.values()][0][:80])}" if (i := run_ids(s)) else "a run without an id") for s, name in runs)
        return RunState(None, STATE_FILE, f"{said}, so nothing shows whose findings count. Move the state file of the finished run out of the "
                                          "project and commit that; if both are finished, keep the one of the run this release comes from; if it is one run, remove one of them")
    return RunState(*runs[0]) if runs else None if unnamed is None else RunState(None, STATE_FILE, other=unnamed)


def read_state(root: Path, commit: str) -> RunState:
    """The run's state, as present_state finds it. Without one that names a run, a problem unless the project never had a run (no
    commit up to `commit` touches STATE_FILE, and no RUN_TRACES): its open findings are unknown."""
    present = present_state(root)
    if present and (present.state is not None or present.problem):
        return present
    unnamed = present.other if present else None
    absent = f"there is no {STATE_FILE}" if unnamed is None else f"{STATE_FILE} names no run"
    answer, signs, why = had_run(root, commit)
    if answer == UNKNOWN_RUN:  # no key, so no exception covers it
        return RunState(None, STATE_FILE, f"{absent}, and the gate could not find out whether this project had a Conductor run: {why}. "
                                          "With the state file of the run in place it need not ask", None, unnamed)
    if answer == NEVER_RUN:
        return RunState(unnamed, STATE_FILE)
    # The key ends with the next commit that touches the state file and with the next change of the records.
    key = f"{STATE_MISSING}@{hashlib.sha256(json.dumps([[s, hashlib.sha256(b).hexdigest()] for s, b in signs]).encode()).hexdigest()[:12]}"
    keep = "; keep the `hardening` part of the present one, which names the last scan" if "hardening" in (unnamed or {}) else ""
    return RunState(None, STATE_FILE, (
        f"{absent}, but this project had a Conductor run ({signs[0][0]}), so nothing shows whether its findings are closed. Copy the "
        "state file from the folder of that run, a backup or an earlier commit, which does not know what was found later"
        f"{keep}. This lists the commits:{git_line(root, f'log --full-history -- {STATE_FILE}')}If the run was dropped on purpose, or this project never had one "
        f"and only a commit has a file of that name, a person can release without it: copy this entry into \"exceptions\" in {CONFIG_FILE}, write the reason and "
        "the name of that person into it (empty ones are refused) and commit the file:"
        + own_line(json.dumps({"finding": key, "reason": "", "confirmed_by": ""}))
        + "The run's tier is unknown then, so the release also needs a Code Hardener scan that counts, or no_scan for its version in the same file. "
        "A clone without the run's ignored records can name another key, and both may be listed"), key, unnamed)


def lost_rounds(state: dict[str, Any] | None, root: Path) -> str | None:
    """What shows that the run had review rounds although its review_budget holds no gate; None when nothing does. The same
    rule as conductor-kernel scripts/review-budget.py: a run before its first review has no block either, so the phase history
    (Phase 2 completed and not skipped, in the domain dev and a tier with reviews) or a recorded design test of this run has to show it."""
    rb = (state or {}).get("review_budget")
    if not state or (rb is not None and not isinstance(rb, dict)) or (isinstance(rb, dict) and rb.get("gates")):
        return None  # a block of another type is refused by review_budget_items
    try:
        record = json.loads((root / ".conductor" / "runs" / "design-red.json").read_text(encoding="utf-8"))
    except FileNotFoundError:
        record = {}
    except (OSError, ValueError, RecursionError):
        return ".conductor/runs/design-red.json, which can show one, cannot be read"
    rules = record.get("rules") if isinstance(record, dict) else None
    ids = [state[k] for k in ("workflow_id", "initiated_at", "session_started_at", "started_at", "created_at")
           if isinstance(state.get(k), str) and state[k]] or [""]
    for r in rules.values() if isinstance(rules, dict) else []:
        if isinstance(r, dict) and r.get("workflow") in ids and isinstance(r.get("findings"), list) and r["findings"]:
            return f"a recorded design test names the review finding {printable(str(r['findings'][0]))[:80]}"
    domain, history = state.get("domain"), state.get("phase_history")
    if state.get("tier") in ("STANDARD", "MAJOR", "CRITICAL") and (domain is None or str(domain).strip().lower() in ("", "dev")):
        for h in history if isinstance(history, list) else []:
            if isinstance(h, dict) and h.get("completed_at") and not str(h.get("status")).lower().startswith("skipped") and re.fullmatch(r"2(\.[0-9]+)?", str(h.get("phase"))):
                return "the phase history says that Phase 2, which ends with reviews, was completed"
    return None


def review_budget_items(state: dict[str, Any] | None) -> tuple[list[dict[str, Any]], list[str]]:
    """The review budget's open items (review_budget in the state file, written by conductor-kernel
    scripts/review-budget.py; its cap_hits name the same items by finding_ids) as findings keyed
    open_item:<phase>:<gate>:<id> (open_item:<id> for an item without a gate), plus the problems that refuse on their own: a review_budget, gates, open_items or cap_hits
    of the wrong type, an item without id or severity, a status the review budget never writes, a stopped run,
    an item that blocks the run. Severity is stripped and case-folded; a value outside REVIEW_SEVERITIES counts
    as CRITICAL. An item is closed, and dropped, only when its gate's per-finding history
    (gates["<phase>:<gate>"].findings) has entries with its id and severity and every one is resolved, which
    is how the review budget records a later round listing the id under "resolved"; an item with status blocks_run is
    open whatever that history says. No state file, or none of
    these keys, is no problem.
    The review budget makes a finding an open item only when a gate's rounds are used up. So every CRITICAL entry of
    a gate's history that is not resolved counts as an open item, too, once when open_items has it already. An item
    without a gate stands for that entry only when one gate has the id: one exception must not waive several findings."""
    if not state or state.get("review_budget") is None:
        return [], []
    rb = state["review_budget"]
    if not isinstance(rb, dict):
        return [], ["review_budget in the state file is not an object"]
    problems: list[str] = []
    items = rb.get("open_items", [])
    if not isinstance(items, list):
        problems.append("review_budget.open_items is not a list")
        items = []
    if not isinstance(rb.get("cap_hits", []), list):
        problems.append("review_budget.cap_hits is not a list")
    gates = rb.get("gates", {})
    if not isinstance(gates, dict) or not all(
            isinstance(g, dict) and isinstance(g.get("findings", []), list)
            and all(isinstance(e, dict) for e in g.get("findings", [])) for g in gates.values()):
        problems.append("review_budget.gates is not an object of gates with a list of findings")
        gates = {}
    stopped = rb.get("stopped")
    if stopped not in (None, False):
        why = stopped.get("reason") if isinstance(stopped, dict) else stopped
        problems.append(f"the review budget stopped the run: {str(why)[:300]}")
    out = []
    counted: list[tuple[Any, ...]] = []  # (gate or None, id) of the CRITICAL items in out; an id can be of any type
    claimed: dict[tuple[Any, ...], int] = {}
    for i, it in enumerate(items):
        if not isinstance(it, dict) or it.get("id") in (None, "") or "severity" not in it:
            problems.append(f"review_budget.open_items[{i}] has no id or no severity")
            continue
        status = it.get("status", "open")
        if status not in KNOWN_OPEN_ITEM_STATUSES:
            problems.append(f"open item {str(it['id'])[:80]} has status {str(status)[:40]!r}, which the review "
                            f"budget never writes ({' or '.join(KNOWN_OPEN_ITEM_STATUSES)}); an item is closed only "
                            "when a later review round lists its id under \"resolved\"")
        sev = str(it["severity"]).strip().upper()
        sev = sev if sev in REVIEW_SEVERITIES else "CRITICAL"
        history = [e for e in (gates.get(f"{it.get('phase')}:{it.get('gate')}") or {}).get("findings", [])
                   if e.get("id") == it["id"] and str(e.get("severity", "")).strip().upper() == sev]
        # The review budget turns an item that blocks into "resolved" when it closes it, so a history that says resolved
        # beside the status blocks_run closes nothing.
        if status != "blocks_run" and history and all(e.get("resolved") is True for e in history) and status in KNOWN_OPEN_ITEM_STATUSES:
            continue
        rround = it.get("resolved_round")
        if (status == "resolved" and isinstance(rround, int) and not isinstance(rround, bool)
                and isinstance(it["id"], str)):
            # One resolved history entry closes one item: a recurrence marked resolved with an earlier
            # occurrence's round claims an entry already used, and stays open. The key names the gate the
            # way the history lookup does, so "3" and 3 are one gate. The review budget writes string ids only,
            # and only a string id takes this path (1 and 1.0 would match one history entry twice).
            claim = (f"{it.get('phase')}:{it.get('gate')}", it["id"], sev, rround)
            available = sum(1 for e in history if e.get("resolved") is True
                            and e.get("resolved_round") == it.get("resolved_round"))
            if claimed.get(claim, 0) < available:
                claimed[claim] = claimed.get(claim, 0) + 1
                continue
        if status == "resolved":
            problems.append(f"open item {str(it['id'])[:80]} has status 'resolved', but its gate's findings history "
                            "does not list it resolved in the same round (once per item); an item is closed only when a "
                            "later review round lists its id under \"resolved\"")
        blocks = it.get("blocks_run") is True or status == "blocks_run"
        if blocks:
            # A gate that had its repair round (kernel 0.5.0): the run went on, and only a closing review closes the item.
            closable = not stopped and "repair_round" in (gates.get(f"{it.get('phase')}:{it.get('gate')}") or {})
            problems.append(f"open item {it['id']} ({sev}) blocks the run" + (
                "; fix it, then the reviewer of its gate confirms the fix in a closing review (conductor-kernel scripts/review-budget.py "
                f"round --closing --phase {printable(str(it.get('phase')))} --gate {printable(str(it.get('gate')))}); no exception waives it" if closable else ""))
        name = f"{it['phase']}:{it['gate']}" if "phase" in it and "gate" in it else None
        out.append({"key": f"open_item:{name}:{it['id']}" if name else f"open_item:{it['id']}", "short": f"open_item:{it['id']}", "critical": sev == "CRITICAL",
                    **({"blocks": True} if blocks else {})})
        if sev == "CRITICAL":
            counted.append((name, it["id"]))
    unresolved = unresolved_findings(gates, "CRITICAL")
    for name, fid in unresolved:
        if fid in (None, ""):
            problems.append(f"review_budget.gates[{json.dumps(name[:80])}] has an unresolved CRITICAL finding without an id")
        elif (name, fid) not in counted and ((None, fid) not in counted or len({g for g, i in unresolved if i == fid}) > 1):
            out.append({"key": f"open_item:{name}:{fid}", "short": f"open_item:{fid}", "critical": True})
            counted.append((name, fid))
    return out, problems


def unresolved_findings(gates: Any, severity: str) -> list[tuple[str, Any]]:
    """(gate, id) of the findings of review rounds with this severity that no later round has resolved. A severity outside
    REVIEW_SEVERITIES counts as CRITICAL. gates: review_budget.gates; one that review_budget_items refuses gives none."""
    found = []
    for name, g in gates.items() if isinstance(gates, dict) else ():
        entries = g.get("findings", []) if isinstance(g, dict) else []
        for e in entries if isinstance(entries, list) else ():
            if isinstance(e, dict) and e.get("resolved") is not True:
                sev = str(e.get("severity", "")).strip().upper()
                if (sev if sev in REVIEW_SEVERITIES else "CRITICAL") == severity:
                    found.append((str(name), e.get("id")))
    return found


def summarise_counts(counts: dict[str, int]) -> str:
    return ", ".join(f"{n} {w}" for w, n in counts.items() if w != "warning")


def coverage_percent(path: Path) -> float | None:
    """Total line coverage from a coverage.py JSON, Istanbul summary/final JSON, LCOV or Cobertura XML report."""
    try:
        raw = path.read_text(encoding="utf-8", errors="replace")
    except OSError:
        return None
    if path.suffix == ".info" or raw.startswith(("TN:", "SF:")):
        found = hit = 0
        for line in raw.splitlines():
            m = re.fullmatch(r"(LF|LH):(\d{1,12})\s*", line)
            if line.startswith(("LF:", "LH:")) and not m:
                return None  # a malformed LCOV report is no coverage figure
            if m and m.group(1) == "LF":
                found += int(m.group(2))
            elif m:
                hit += int(m.group(2))
        return round(100.0 * hit / found, 2) if found and hit <= found else None
    if path.suffix == ".xml" or raw.lstrip().startswith("<"):
        m = re.search(r"<coverage\b[^>]*\bline-rate=\"([0-9]+(?:\.[0-9]+)?)\"", raw)
        return round(float(m.group(1)) * 100, 2) if m and float(m.group(1)) <= 1 else None
    try:
        data = json.loads(raw)
    except ValueError:
        return None
    if not isinstance(data, dict):
        return None
    totals = data.get("totals")
    if isinstance(totals, dict) and isinstance(totals.get("percent_covered"), (int, float)):
        return round(float(totals["percent_covered"]), 2)
    total = data.get("total")
    if isinstance(total, dict) and isinstance(total.get("lines"), dict) \
            and isinstance(total["lines"].get("pct"), (int, float)):
        return round(float(total["lines"]["pct"]), 2)
    stmts = covered = 0
    for f in data.values():
        if isinstance(f, dict) and isinstance(f.get("s"), dict):
            for v in f["s"].values():
                stmts += 1
                covered += 1 if isinstance(v, int) and v > 0 else 0
    return round(100.0 * covered / stmts, 2) if stmts else None


def printable(name: str) -> str:
    return "".join(c if c.isprintable() else "?" for c in name)


def semgrep_unproven(report: Any, side: Any, root: Path, tracked: list[str], may_refuse: Any,
                     rule_timeout: int) -> tuple[str | None, dict[str, Any]]:
    """(why semgrep's output does not prove a complete scan, or None; {"partly_read": {file: percent unread}}). Files it
    could not parse are always listed. They refuse only over SEMGREP_MAX_UNREAD percent and when may_refuse() says that
    the ruleset has a CRITICAL rule, or that its rules cannot be listed."""
    paths = side["paths"]
    if not all(isinstance(x, list) for x in (paths["scanned"], paths["skipped"], side["errors"], side["results"])):
        return "its JSON report does not list what it scanned, skipped and found", {}
    calls = [i for r in report["runs"] for i in r["invocations"]]
    if not calls or any(i.get("executionSuccessful") is not True for i in calls):
        return "it does not say that it succeeded", {}
    one = sorted((r["ruleId"], unquote(p["artifactLocation"]["uri"]), p["region"]["startLine"])
                 for x in report["runs"] for r in x["results"] for p in [r["locations"][0]["physicalLocation"]])
    two = sorted((r["check_id"], unquote(r["path"]), r["start"]["line"]) for r in side["results"])
    if one != two:
        odd = min(set(one) ^ set(two) or one)
        return f"its two reports ({len(one)} and {len(two)} results) differ, first in {odd[0]} at {odd[1]}:{odd[2]}", {}
    sources = [p for p in tracked if SOURCE_FILE.search(p) and not (root / p).is_symlink()]
    if sources and not paths["scanned"]:
        return f"it scanned no file, and the commit holds {shown(sources)}; is there a rule for this language?", {}
    unread: dict[str, set[int]] = {}
    size: dict[str, int] = {}
    for e in side["errors"]:
        kind, path = e.get("type"), e.get("path")
        kind, places = (kind[0], kind[1] if len(kind) > 1 else None) if isinstance(kind, list) and kind else (kind, None)
        if kind == "Timeout":
            return (f"rule {e.get('rule_id') or '(not named)'} did not finish within {rule_timeout} seconds in {path or 'no named file'}; "
                    "split the file, or raise CONDUCTOR_RC_SEMGREP_RULE_TIMEOUT (and CONDUCTOR_RC_SCAN_TIMEOUT, the limit of the whole scan)"), {}
        if kind not in SEMGREP_PARSE_ERRORS or not isinstance(path, str) or not path:
            return f"error {str(kind)[:60]!r} in {path or 'no named file'}", {}
        try:
            size[path] = max(1, len((root / path).read_bytes().splitlines()))
            lines = {n for p in places for n in range(p["start"]["line"], p["end"]["line"] + 1)}
        except (OSError, KeyError, TypeError):
            lines = set()
        # Without the exact lines, the whole file counts as unread.
        unread.setdefault(path, set()).update(lines or range(1, size.get(path, 1) + 1))
    for s in paths["skipped"]:
        # semgrep names every file with a parse error here as well, with this reason: its share of unread lines decides.
        parse_error = s["reason"] == "analysis_failed_parser_or_internal_error" and s["path"] in unread
        if not parse_error and s["reason"] not in SEMGREP_NOT_FOR_IT:
            return f"it skipped {s['path']} ({s['reason']})", {}
    share = {p: min(100, -(-100 * len(n) // size.get(p, 1))) for p, n in sorted(unread.items())}
    over = {p: n for p, n in share.items() if n > SEMGREP_MAX_UNREAD}
    if over and may_refuse():
        return "it could not read " + shown([f"{p} ({n}% of its lines)" for p, n in over.items()]) \
            + ", and the ruleset has a CRITICAL rule, or its rules cannot be listed", {"partly_read": share}
    return None, {"partly_read": share}


def trivy_unproven(log: str, tracked: list[str], root: Path) -> tuple[str | None, dict[str, Any]]:
    """(why trivy's log does not prove a complete scan, or None; {"not_checked": [file]}): no dependency file failed to
    parse. One that parses but that trivy does not name (it has no version to look up, or trivy left it out) is listed."""
    # Go quotes the names as a Python string literal does.
    failed, named = ({ast.literal_eval(n) for n in re.findall(what + r'\tfile_path=("(?:[^"\\\n]|\\.)*")', log)}
                     for what in (r"\tWalk error", "Scanning packages for vulnerabilities"))
    kinds = {p: k for p in tracked for k, names in LOCK_FILES.items() if re.fullmatch(f"(.*/)?({names})", p.lower(), re.S)}
    unnamed = [p for p in kinds if p not in named and p not in failed]
    failed |= {p for p in unnamed if broken(root / p, kinds[p])}
    if failed:
        return f"it could not parse {shown(sorted(failed))}; correct or remove the file", {}
    if re.search(r"\tWalk error\t|\[uv\] Failed to parse uv lockfile|Analysis error\t", log):
        return "it could not parse a file that its log does not name" + (f", perhaps {shown(unnamed)}" if unnamed else ""), {}
    if not re.search(r"\tNumber of language-specific files\tnum=\d+", log):
        return "its log does not say how many dependency files it read", {}
    if "Suppressing dependencies for development and testing" in log:
        unnamed.append("development packages")
    elif any(DEV_PACKAGES.search((root / p).read_bytes()) for p in tracked if named and not (root / p).is_symlink()
             and (p in named or p.rsplit("/", 1)[-1] in ("package.json", "pyproject.toml"))):
        unnamed.append("whether development packages were left out is unknown")
    return None, {"not_checked": unnamed}


def broken(path: Path, kind: str) -> bool:
    """True when a dependency file is not in its format. Text, YAML, links and TOML before Python 3.11 are not judged."""
    try:
        if path.is_symlink():
            return False
        if kind == "json":
            json.loads(path.read_bytes())
        elif kind == "xml":
            ElementTree.fromstring(path.read_bytes())
        elif kind == "toml":
            import tomllib
            tomllib.loads(path.read_text(encoding="utf-8"))
    except ImportError:
        pass
    except (OSError, ValueError, SyntaxError, RecursionError):
        return True
    return False


def commits_with_text(history: Path, env: dict[str, str], timeout: int, opts: tuple[str, ...] = GITLEAKS_LOG_OPTS) -> int | None:
    """How many commits (of git log's `opts`) hold text that gitleaks reads: a text hunk in a file that the commit does not delete. None when
    git fails or takes longer than `timeout` seconds. (A line of a file starts with "+" or "-" here, so none is taken for
    one of git's own.) Neither sees a file with a NUL byte, for which git shows no text, or the words in UTF-16 text."""
    env = {**{k: v for k, v in os.environ.items() if k in PROJECT_ENV}, **PROJECT_HOME, **GIT_SAFE, **env}
    found, commit, deleted = set(), b"", False
    with subprocess.Popen([GIT, "log", "-p", "-U0", "--format=%x00%H", *opts], cwd=str(history.parent), env=env,
                          stdin=subprocess.DEVNULL, stdout=subprocess.PIPE, stderr=subprocess.DEVNULL) as proc:
        assert proc.stdout is not None
        clock = threading.Timer(timeout, proc.kill)
        clock.start()
        for line in proc.stdout:
            if line[:1] == b"\0":
                commit = line
            elif line.startswith(b"diff --git "):
                deleted = False
            elif line.startswith(b"deleted file mode "):
                deleted = True
            elif line.startswith(b"@@ -") and not deleted:
                found.add(commit)
        proc.wait()
        clock.cancel()
    return len(found) if proc.returncode == 0 else None


def without_merge_copies(hits: list[dict[str, Any]], merged: dict[str, set[str]]) -> list[dict[str, Any]]:
    """The findings of a secrets scan without the copies in merge commits: those that a commit in merged[merge] has too
    (the same rule, file and flagged text), one copy for each. Everything else of a merge stays, and so does a finding
    whose text could not be read from git."""
    def what(f: dict[str, Any]) -> tuple[str, str, Any]:
        head, text = f["key"].rpartition("#")[0], f["text"]
        place, _, commit = head.rpartition("@")
        return commit, re.sub(r":\d+(:\d+)?$", "", place), text
    by_commit: dict[str, list[Any]] = {}
    for commit, *rest in map(what, hits):
        by_commit.setdefault(commit, []).append(tuple(rest))
    keep, used = [], {m: [r for c in commits & by_commit.keys() for r in by_commit[c]] for m, commits in merged.items()}
    for f in hits:
        commit, *rest = what(f)
        if f["text"] is not None and tuple(rest) in used.get(commit, []):
            used[commit].remove(tuple(rest))
        else:
            keep.append(f)
    return keep


def gitleaks_unproven(log: str, results: int, commits: int | None) -> str | None:
    """Why gitleaks' log does not prove a complete scan, or None. It may count more commits than the gate, never fewer."""
    leaks = re.findall(r"(?:leaks found: (\d+)|\b(no) leaks found)\s*$", log, re.M)
    scanned = re.findall(r"\b(\d+) commits scanned\.?\s*$", log, re.M)
    if error := re.search(r"^\S+ (?:ERR|FTL) (.*)$", log, re.M):
        return f"it logged an error: {printable(error[1])[:120]}"
    if len(scanned) != 1 or len(leaks) != 1:
        return "its log does not say how many commits it scanned and what it found"
    if not commits:
        return "git showed no commit with text to compare with, or not in time"
    if int(scanned[0]) < commits:
        return f"it scanned {scanned[0]} commits, git shows {commits} with text (it misses one whose message has a line of 64 KB)"
    found = 0 if leaks[0][1] else int(leaks[0][0])
    return None if found == results else f"its log says {found} leaks, its report holds {results}"


def sarif_summary(path: Path) -> dict[str, Any] | None:
    data = read_json(path) if path.is_file() else None
    if not isinstance(data, dict) or not isinstance(data.get("runs"), list):
        return None
    levels: dict[str, int] = {}
    tools = []
    for r in data["runs"]:
        if not isinstance(r, dict):
            continue
        name = ((r.get("tool") or {}).get("driver") or {}).get("name")
        if isinstance(name, str):
            tools.append(name)
        for res in r.get("results") or []:
            lvl = res.get("level", "warning") if isinstance(res, dict) else "warning"
            levels[str(lvl)] = levels.get(str(lvl), 0) + 1
    return {"total": sum(levels.values()), "by_level": levels, "tools": tools}


# ---------- orchestration ----------

def execute(gate: Gate) -> dict[str, Any]:
    if not gate.check_repo():
        return finish(gate, "refused")
    # The config is read from the commit, and checkout_parent needs it (node_managers).
    gate.load_config()
    if not gate.make_checkout():
        return finish(gate, "refused")
    gate.determine_version()
    gate.prepare_evidence_dir()
    if gate.out is None:
        return finish(gate, "refused")
    if not gate.read_timeouts():
        return finish(gate, "refused")
    gate.check_tests()
    gate.byproducts += sorted(p for p in (gate.out or gate.root).glob("junit/*.xml") if p.is_file() and not p.is_symlink())
    gate.check_scans()
    gate.check_findings()
    gate.check_docs()
    gate.check_sources()
    gate.check_design()
    gate.recheck_tree("test run and scans")
    bpc = gate.check_bpc_available()
    if gate.missing:
        return finish(gate, "refused")
    gate.build_artifacts()
    if not gate.missing:
        gate.recheck_tree("build")
    if gate.missing:
        return finish(gate, "refused")
    assert gate.out is not None and gate.tag is not None
    statement, payload = gate.provenance()
    try:
        signatures, keyid = gate.sign(payload)
    except SigningError as exc:
        gate.miss("provenance", f"signing with CONDUCTOR_RC_SIGNING_KEY failed: {exc}")
        return finish(gate, "refused")
    envelope = {"payloadType": IN_TOTO_PAYLOAD, "payload": base64.b64encode(payload).decode("ascii"),
                "signatures": signatures}
    att_dir = gate.root / ATTESTATIONS
    att = att_dir / f"{gate.tag}.intoto.jsonl"
    if not inside(gate.root, att):
        gate.miss("provenance", f"{ATTESTATIONS}/ or a directory above it is a symbolic link; the gate writes "
                                "only to real directories inside the project")
        return finish(gate, "refused")
    if att.exists() or att.is_symlink():
        gate.miss("provenance", f"{rel(gate.root, att)} already exists; the gate never overwrites provenance")
        return finish(gate, "refused")
    att_dir.mkdir(parents=True, exist_ok=True)
    try:
        write_new(gate.root, att, (json.dumps(envelope, sort_keys=True) + "\n").encode("utf-8"))
    except OSError as exc:
        gate.miss("provenance", f"could not create {rel(gate.root, att)}: {exc}")
        return finish(gate, "refused")
    slsa_note = slsa_level_note(keyid)
    gate.checks["provenance"] = {"path": rel(gate.root, att), "sha256": sha256_file(att), "signed": bool(keyid),
                                 "keyid": keyid, "slsa_build_level": 1, "slsa_note": slsa_note,
                                 "subjects": statement["subject"]}
    if not gate.run_bpc(bpc or ""):
        att.unlink()  # no tag, so no provenance for it
        gate.checks.pop("provenance", None)
        return finish(gate, "refused")
    manifest = write_manifest(gate, att)
    message = tag_message(gate, manifest)
    if not gate.create_tag(message):
        att.unlink()
        gate.checks.pop("provenance", None)
        return finish(gate, "refused")
    gate.checks["manifest"] = manifest
    return finish(gate, "tagged")


def slsa_level_note(keyid: str | None) -> str:
    hosted = os.environ.get("GITHUB_ACTIONS") == "true" and os.environ.get("RUNNER_ENVIRONMENT") == "github-hosted"
    where = "a hosted runner" if hosted else "this machine"
    if keyid:
        return (f"SLSA Build L1: provenance exists and is signed with an operator key ({keyid[:16]}...). Build L2 "
                f"needs provenance generated and signed by a hosted build platform with its own identity; a key "
                f"held on {where} is not that, so L2 is not claimed.")
    return ("SLSA Build L1: provenance exists but is unsigned. Build L2 needs provenance generated and signed by a "
            "hosted build platform (for example GitHub artifact attestations on a hosted runner); set "
            "CONDUCTOR_RC_SIGNING_KEY to at least sign it.")


def write_manifest(gate: Gate, att: Path) -> dict[str, Any]:
    assert gate.out is not None
    files = []
    # For the proof dossier (scripts/build-dossier.py): the run's state as it is now, since the conductor rewrites it
    # after the release, with this release's outcome in place of an earlier attempt's; and the recorded runs.
    copy = gate.out / STATE_FILE
    if inside(gate.root, copy):
        copy.unlink(missing_ok=True)  # of an attempt that made no tag
        state = {**(gate.state or {}), "release_candidate": {
            "status": "tagged", "tag": gate.tag, "candidate_tag": gate.tag, "commit": gate.commit, "missing": []}}
        write_new(gate.root, copy, (json.dumps(state, indent=2) + "\n").encode("utf-8"))
    runs = [p for p in sorted((gate.root / ".conductor" / "runs").glob("*.json")) if inside(gate.root, p)]
    for p in [*gate.artifacts, *gate.byproducts, att, copy, *runs]:
        if p.is_file() and rel(gate.root, p) not in {f["path"] for f in files}:
            files.append({"path": rel(gate.root, p), "sha256": sha256_file(p), "bytes": p.stat().st_size})
    doc = {"schema": MANIFEST_SCHEMA, "tag": gate.tag, "version": gate.version, "commit": gate.commit,
           "created_at": now(), "slsa_build_level": 1, "files": files}
    if (gate.checks.get("hardening") or {}).get("skipped_by"):
        doc["code_hardener"] = gate.checks["hardening"]["said"]
    if "run_record" in gate.checks:
        doc["run_record"] = gate.checks["run_record"]["said"]
    path = gate.out / "rc-manifest.json"
    path.write_text(json.dumps(doc, indent=2, sort_keys=True) + "\n", encoding="utf-8")
    return {"path": rel(gate.root, path), "sha256": sha256_file(path), "files": len(files)}


def tag_message(gate: Gate, manifest: dict[str, Any]) -> str:
    lines = [f"Release candidate {gate.tag}", "", f"commit: {gate.commit}"]
    for s in gate.checks.get("tests") or []:
        pct = s.get("coverage_percent")
        lines.append(f"tests ({s['suite']}): {s['detail']}; coverage " + ("not measured" if pct is None else f"{pct}%"))
    scans = gate.checks.get("scans") or {}
    for cat, src in sorted((scans.get("covered") or {}).items()):
        f = (scans.get("local") or {}).get(src, {}).get("findings") if src in (scans.get("local") or {}) else None
        extra = f"; {f['total']} findings" if f else ""
        rests_on = [] if src in (scans.get("local") or {}) else ((scans.get("codehardener") or {}).get("rests_on") or {}).get(cat) or []
        lines.append(f"scan ({CATEGORY_LABEL[cat]}): {src}{extra}" + (f" (rests on {', '.join(rests_on)})" if rests_on else ""))
        if src not in (scans.get("local") or {}):
            lines += [f"  not run: {n}, left out by the profile" for n in (scans.get("codehardener") or {}).get("not_run") or []
                      if n in CH_CATEGORY[cat]]
        res = (scans.get("local") or {}).get(src, {})
        # File names come from the repository: a control character in one must not add a line to the message.
        for told in ([f"  partly read: {printable(p)} ({n}% of its lines unread)" for p, n in (res.get("partly_read") or {}).items()],
                     [f"  dependencies not checked: {printable(p)}" for p in res.get("not_checked") or []]):
            lines += told[:TAG_LIST_MAX] + ([f"  and {len(told) - TAG_LIST_MAX} more, see gate-result.json"] if len(told) > TAG_LIST_MAX else [])
    lines += [f"approved {kind}: {printable(s['path'])} sha256 {s['sha256']}"
              for kind, s in sorted((gate.checks.get("approved_sources") or {}).items(), reverse=True)]
    lines += [gate.checks[k]["said"] for k in ("run_record", "hardening") if k in gate.checks]
    docs = gate.checks.get("docs") or {}
    lines.append(f"docs: {docs.get('readme', {}).get('path')}"
                 + (f"; API docs {', '.join(docs['api'].get('docs') or [])}" if docs.get("api", {}).get("is_api") else ""))
    comp = gate.checks.get("compliance_report") or {}
    # bpc's SLSA verdict only says that a signed envelope exists; label it so it is never read as a level.
    verdicts = ", ".join(f"{y['framework']} {y['verdict']}"
                         + (" [envelope present; signer not verified]" if str(y['framework']).startswith("slsa") else "")
                         for y in comp.get("yardstick") or [])
    lines.append(f"compliance (bpc verdicts): {comp.get('report')}" + (f" ({verdicts})" if verdicts else ""))
    prov = gate.checks.get("provenance") or {}
    lines.append(f"provenance: {prov.get('path')} sha256 {prov.get('sha256')}, "
                 f"{'signed' if prov.get('signed') else 'unsigned'}, SLSA Build L1")
    for e in (gate.checks.get("exceptions") or {}).get("applied") or []:
        lines.append(f"exception ({e['kinds']}): {e['finding']}: {e['reason']}")
    if (gate.checks.get("design") or {}).get("record") is False:
        lines.append("design: no record")
    lines += (gate.checks.get("design") or {}).get("to_review") or []
    for d in (gate.checks.get("design") or {}).get("dropped_by_operator") or []:
        words = "(words not recorded)" if d["words"] is None else f'"{d["words"]}"'
        lines.append(f"dropped, by a recorded answer: {d['finding']} {words} {d['at'] or '(time not recorded)'}")
    lines.append(f"manifest: {manifest['path']} sha256 {manifest['sha256']}")
    return "\n".join(lines) + "\n"


def finish(gate: Gate, status: str) -> dict[str, Any]:
    result: dict[str, Any] = {
        "schema": RESULT_SCHEMA, "status": status, "project": str(gate.root), "tag": gate.tag if status == "tagged"
        else None, "candidate_tag": gate.tag, "version": gate.version, "commit": gate.commit,
        "missing": gate.missing, "checks": gate.checks, "notes": [tidy(n) for n in gate.notes], "started_at": gate.started,
        "finished_at": now(),
        "evidence_dir": rel(gate.root, gate.out) if gate.out else None,
    }
    prov = gate.checks.get("provenance") or {}
    result["state_patch"] = {"release_candidate": {
        "status": status, "tag": result["tag"], "candidate_tag": gate.tag, "version": gate.version,
        "commit": gate.commit, "evidence_dir": result["evidence_dir"],
        "provenance": prov.get("path"), "slsa_build_level": prov.get("slsa_build_level"),
        "manifest_sha256": (gate.checks.get("manifest") or {}).get("sha256"),
        "missing": [m["item"] for m in gate.missing], "checked_at": result["finished_at"]}}
    if gate.out is not None:
        (gate.out / "gate-result.json").write_text(json.dumps(result, indent=2, sort_keys=True) + "\n",
                                                   encoding="utf-8")
    return result


def render_text(result: dict[str, Any]) -> str:
    if result["status"] == "tagged":
        prov = result["checks"].get("provenance") or {}
        lines = [f"TAGGED: {result['tag']} on {result['commit']}",
                 f"  evidence:   {result['evidence_dir']}",
                 f"  provenance: {prov.get('path')} ({'signed' if prov.get('signed') else 'unsigned'})",
                 f"  manifest:   {(result['checks'].get('manifest') or {}).get('path')} "
                 f"sha256 {(result['checks'].get('manifest') or {}).get('sha256')}",
                 f"  {prov.get('slsa_note')}"]
    else:
        what = f"release candidate {result['candidate_tag']}" if result.get("candidate_tag") else "release candidate"
        lines = [f"REFUSED: {what} not tagged. Missing ({len(result['missing'])}):"]
        lines += [f"  - {m['item']}: {m['detail']}" for m in result["missing"]]
        if entries := (result["checks"].get("exceptions") or {}).get("to_copy"):
            lines += [f"  Fix each finding first. Only for one that you cannot fix now, copy its entry into \"exceptions\" in {CONFIG_FILE},",
                      "  write the reason and the name of the person who decided it into it (empty ones are refused) and commit the file:",
                      ",\n".join("    " + json.dumps(e) for e in entries)]
        if result.get("evidence_dir"):
            lines.append(f"  evidence: {result['evidence_dir']}/gate-result.json")
    lines += [f"  note: {n}" for n in result.get("notes") or []]
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Release-candidate gate: tag vX.Y.Z-rc.N only when tests, coverage, "
                                             "scans, docs and the compliance report are all present.")
    ap.add_argument("--project", default=".", help="the built project's directory (default: here)")
    ap.add_argument("--version", help="X.Y.Z, overriding pyproject.toml / package.json")
    ap.add_argument("--format", choices=("text", "json"), default="text")
    args = ap.parse_args(argv)
    root = Path(args.project).resolve()
    if not os.path.isdir(root):  # Path.is_dir raises up to Python 3.13 when a folder above it is closed
        print(f"rc-gate: {args.project} is not a directory, or it cannot be opened", file=sys.stderr)
        return 2
    if args.version and not SEMVER.match(args.version.lstrip("v")):
        print(f"rc-gate: --version must be X.Y.Z, not {args.version!r}", file=sys.stderr)
        return 2
    gate = Gate(root, args.version)
    # SIGTERM, SIGINT, SIGHUP and SIGQUIT end the run through the finally below, so the fresh checkout and its worktree
    # registration are removed (a running child is killed by subprocess first); nothing is tagged.
    caught = [s for s in (signal.SIGTERM, signal.SIGINT, getattr(signal, "SIGHUP", None), getattr(signal, "SIGQUIT", None)) if s is not None]
    for s in caught:
        signal.signal(s, _interrupted)
    try:
        result = execute(gate)
    except Usage as exc:
        print(f"rc-gate: {exc}", file=sys.stderr)
        return 2
    except Interrupted as exc:
        print(f"rc-gate: stopped by signal {exc.signum}; nothing was tagged", file=sys.stderr)
        return 128 + exc.signum
    finally:
        for s in caught:
            signal.signal(s, signal.SIG_IGN)  # a second signal must not cut the cleanup short
        gate.remove_checkout()
    if args.format == "json":
        sys.stdout.write(json.dumps(result, indent=2, sort_keys=True) + "\n")
    else:
        sys.stdout.write(render_text(result))
    return 0 if result["status"] == "tagged" else 1


if __name__ == "__main__":
    sys.exit(main())
