#!/usr/bin/env python3
"""build-dossier.py: the proof dossier of a finished run, from what the run recorded. No agent, no model call.

    python3 build-dossier.py [--project DIR] [--format text|json]

It collects requirement -> test -> run -> scan -> release commit from the project, has `bpc dossier`
(bulletproof-compliance) build and sign the dossier, has `bpc` verify it, and names every gap. A proof that is
missing is listed as missing; nothing here can turn a gap into a pass.

What it reads, and what binds it to the release:
  BRD-tracker.json                 as the released commit holds it
  .conductor/rc/<tag>/             the release gate's evidence (scripts/rc-gate.py): its copy of conductor-state.json, the
                                   scan reports, and the JUnit XML files in junit/, whatever wrote them
  .conductor/runs/                 recorded checks and design rules (conductor-kernel's record-run.py)
The tag's message names the hash of rc-manifest.json, and that lists the hash of every other file. Only a file whose
hash matches is used. Any other file, whatever it says, is a gap by name. A listed test result or design record that is
gone, changed or unreadable stops the dossier, because what it showed is not known. No proof is also all evidence of a release that was
refused: without a tag nothing binds it. Then no dossier is made, only a list, headed "NOT A DOSSIER", of what each
requirement has and what to do next. The gate's artifacts/ folder is output, never proof. A recorded check or
rule must also have run on the released code, by the kernel's own code fingerprint (CONDUCTOR_KERNEL_ROOT).

What stays out: log text. A JUnit file is reduced to test names and outcomes, a recorded check or rule to its known
fields, without its output (the record holds its SHA-256), and a scan report to its findings without the source lines
it quotes.

Signing: BPC_DOSSIER_KEY names the private key file (`bpc dossier keygen FILE` makes one) and
BPC_DOSSIER_PUBLIC_KEY holds the public key it printed. With neither, the dossier is UNSIGNED and says so.
This script never makes a key.

The dossier goes to .conductor-dossier/<tag>-<n>/ in the project, ignored by git, with the full list of
gaps beside it (<name>.gaps.json). Exit codes: 0 built and verified with no gap, 1 built and verified with gaps,
2 usage error, 3 no dossier.
"""

from __future__ import annotations

import argparse
import hashlib
import importlib.util
import json
import os
import re
import runpy
import shutil
import subprocess
import sys
import tempfile
import xml.parsers.expat as expat
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

OUT_ROOT = ".conductor-dossier"
RUNS = ".conductor/runs"
# The kernel's own files there: no check, and nothing in them is a result. It refuses a check of these names; a check can
# be named design-refs, so that file is the kernel's only by what it holds (kernel_refs).
KERNEL_FILES = ("gate-status", "review-rounds")
EVIDENCE_DIR = re.compile(r"\.conductor/rc/[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
UNMARKED = "law-references-without-a-mark.txt"  # bpc lists it by this name under "Other evidence"
LAW = re.compile(r"[a-z0-9][a-z0-9.-]{0,63}")
COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
MAX_BYTES = 64 * 1024 * 1024
# What a JUnit file keeps in the dossier, by element: its attributes. A property is kept only when it names a commit.
JUNIT_KEPT = {"testsuites": (), "testsuite": ("timestamp",), "testcase": ("classname", "name", "status", "result"),
              "error": (), "failure": (), "skipped": (), "properties": (), "property": ("name", "value")}
# What a record of conductor-kernel's record-run.py keeps: its own fields, nothing somebody added.
CHECK_KEPT = ("format", "recorder", "check", "kind", "argv", "declared", "exit_code", "timed_out", "timeout_s", "verdict",
              "started_at", "finished_at", "duration_s", "output_file", "output_sha256", "output_bytes", "code",
              "code_changed_during_run")
RULE_KEPT = ("kind", "rule", "requirements", "legal_refs", "findings", "file", "test", "test_sha256", "already_met",
             "test_changed_after_red", "command_changed_after_red", "command", "result", "argv", "exit_code", "started_at",
             "duration_s", "output_file", "output_sha256", "code", "workflow")
SUMMARY_KEPT = ("format", "workflow", "judged_at", "code", "rules", "to_review", "dropped_by_operator", "files")
WORKFLOW_KEYS = ("workflow_id", "initiated_at", "session_started_at", "started_at", "created_at")  # as the recorder has it
BPC_TIMEOUT = 900
GET_BPC = ("install the bulletproof-compliance plugin, which provides bpc, or: pip install 'bulletproof-compliance @ "
           "git+https://github.com/BulletproofSoftwareAI/bulletproof-compliance'; or set BPC_BIN to it")
RECORD = 'python3 "$CONDUCTOR_KERNEL_ROOT/scripts/record-run.py"'
RESTORE = "restore the file as it was (the folder in which the release was made still has it), or run /conduct rc again"
WORDS = {"status": r"[A-Za-z _-]{0,14}", "result": r"[A-Za-z _-]{0,14}", "timestamp": r"[0-9TZ:.+ -]{1,40}"}  # never a sentence
SCANNERS = {"sast": "semgrep", "secrets": "gitleaks", "dependencies": "trivy"}
REPLACE = {".xml": "let the release gate's test run leave only JUnit XML with at least one test in $CONDUCTOR_JUNIT_DIR, "
                   "then /conduct rc", ".json": "record the design run again, then /conduct rc"}
GREEN = f"{RECORD} design --green (needs a conductor-kernel whose record-run.py has `design`)"


class Usage(Exception):
    pass


class Unreadable(Exception):
    pass


class Stop(Exception):
    """The evidence contradicts itself, or part of it is unknown: nothing may be signed. Stop(why, what to do)."""


def read(path: Path, base: Path) -> bytes:
    """A regular file under base, no symbolic link anywhere on the way (bpc sees only copies, so it cannot tell)."""
    if any(p.is_symlink() for p in [path, *path.parents] if p != base and p.is_relative_to(base)):
        raise Unreadable("is or sits under a symbolic link")
    if not path.is_file():
        raise Unreadable("is missing")
    if path.stat().st_size > MAX_BYTES:
        raise Unreadable(f"is over {MAX_BYTES // 1024 // 1024} MiB")
    try:
        return path.read_bytes()
    except OSError as exc:
        raise Unreadable(f"cannot be read ({exc.strerror})") from None


# What steers a terminal, hides, or turns the text around, by code point: controls, soft hyphen, zero width, direction, surrogates, tags.
STEERING = {n: f"[U+{n:04X}]" for first, last in (
    (0x00, 0x1F), (0x7F, 0x9F), (0xAD, 0xAD), (0x061C, 0x061C), (0x180E, 0x180E), (0x200B, 0x200F), (0x2028, 0x202E),
    (0x2060, 0x2069), (0xFEFF, 0xFEFF), (0xD800, 0xDFFF), (0xE0000, 0xE007F)) for n in range(first, last + 1)}


def one_line(text: str) -> str:
    """Foreign text for a terminal: each character of STEERING is shown as [U+001B]."""
    return text.translate(STEERING)


def as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def as_list(value: Any) -> list[Any]:
    return value if isinstance(value, list) else []


def parsed(raw: bytes | None) -> dict[str, Any]:
    """The JSON object in raw, or {} for anything else: every caller treats a missing field as a gap."""
    try:
        return as_dict(json.loads(raw or b""))
    except (ValueError, RecursionError):
        return {}


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def kept(record: dict[str, Any], fields: tuple[str, ...]) -> dict[str, Any]:
    return {k: ({c: v[c] for c in ("commit", "fingerprint") if c in v} if k == "code" and isinstance(v, dict) else v)
            for k, v in record.items() if k in fields}


def no_doctype(*_: Any) -> None:
    raise Unreadable("has a DOCTYPE declaration")


def reduced_junit(raw: bytes, commit: str | None = None) -> bytes:
    """The file's test names, outcomes and commits and nothing a test printed. A
    commit given is named for the whole file: the release gate ran these tests in a fresh checkout of it."""
    try:
        text = raw.decode("utf-8-sig")  # parsed as text, so no declared encoding can hide a DOCTYPE from this check
        parser = expat.ParserCreate("utf-8")
        parser.StartDoctypeDeclHandler = no_doctype  # a real one, not the HTML a test printed
        parser.Parse(text.encode("utf-8"), True)
        root = ET.fromstring(text)
    except (UnicodeError, ET.ParseError, expat.ExpatError):
        raise Unreadable("is not well-formed XML in UTF-8") from None
    for el in root.iter():  # `{urn:x}failure` is a failure
        el.tag = el.tag.rsplit("}", 1)[-1]
    if root.tag not in ("testsuites", "testsuite"):
        raise Unreadable("is not a JUnit file")
    if root.find(".//testcase") is None:
        raise Unreadable("holds no test")
    for el in list(root.iter()):
        el.text = el.tail = None
        el.attrib = {k: v if k not in WORDS or re.fullmatch(WORDS[k], v) else "unknown" for k, v in el.attrib.items()
                     if k in JUNIT_KEPT.get(el.tag, ())}  # an unknown status is no pass
        for child in list(el):
            if child.tag not in JUNIT_KEPT or (child.tag == "property" and child.get("name") != "commit"):
                el.remove(child)
        if el.tag == "property" and not re.fullmatch(r"[0-9a-fA-F]{7,64}", el.get("value") or ""):
            el.set("value", "not a commit id")
    if commit:
        properties = ET.Element("properties")
        ET.SubElement(properties, "property", {"name": "commit", "value": commit})
        root.insert(0, properties)
    try:
        return ET.tostring(root, encoding="utf-8", xml_declaration=True)
    except RecursionError:
        raise Unreadable("nests its suites too deeply") from None


def without_text(raw: bytes) -> bytes:
    """A SARIF report as the proof needs it (rule, message, file, line, commit), without the source lines it quotes and
    without a commit's author, mail address, date and message: a dossier is handed to other people."""
    def clean(value: Any) -> Any:
        if isinstance(value, dict):
            return {k: {c: v[c] for c in ("commitSha",) if c in as_dict(v)} if k == "partialFingerprints" else clean(v)
                    for k, v in value.items() if k not in ("snippet", "contextRegion", "fixes", "codeFlows", "contents")}
        return [clean(v) for v in value] if isinstance(value, list) else value
    report = parsed(raw)
    if not report:
        raise Unreadable("is not a JSON object")
    return (json.dumps(clean(report), indent=1) + "\n").encode()


def kernel_version() -> str:
    try:
        manifest = Path(os.environ.get("CONDUCTOR_KERNEL_ROOT") or "-", ".claude-plugin", "plugin.json").read_bytes()
    except (OSError, ValueError):
        manifest = None
    return f"conductor-kernel {str(parsed(manifest).get('version') or 'of an unknown version')[:20]}"


STATE_FILES = ("conductor-state.json", "workflow-state.json")  # in the order the release gate reads them
RUN_KEYS = ("workflow_id", "initiated_at", "session_started_at", "current_phase", "tier", "review_budget")  # rc-gate.py: these name a run


class Run:
    def __init__(self, root: Path, work: Path):
        self.root, self.work = root, work
        self.gaps: list[dict[str, str]] = []
        self.args: list[str] = []
        self.proof = False  # something that shows a test's outcome
        self.commit = self.name = ""
        self.release: Path | None = None  # the release gate's evidence folder
        self.bound = False  # a tag binds the evidence; without one it serves only the list for a refused release
        self.state_file, self.no_run = STATE_FILES[0], False  # no_run: a person released without the record of the run
        self.listed: dict[str, str] = {}  # the files the tagged manifest lists, with their hashes
        self.fingerprint: str | None = None
        self.workflows: list[str] = []
        self.must_fixes: list[dict[str, Any]] = []
        self.sources: dict[str, dict[str, str]] = {}  # the approved PRD and design that the released commit holds
        self.settled: set[str] = set()  # the result files that were used, or left out with a stated reason
        self.open_rules: dict[str, str] = {}  # requirement: a design rule for it that did not plainly pass and is left out

    def gap(self, item: str, detail: str, fix: str | None = None) -> None:
        self.gaps.append({"item": item, "detail": detail, **({"fix": fix} if fix else {})})

    def git(self, *args: str) -> bytes | None:
        r = subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=self.root, capture_output=True,
                           env={**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"})
        return r.stdout if r.returncode == 0 else None

    def commit_of(self, ref: str) -> str:
        return (self.git("rev-parse", "--verify", "--quiet", ref + "^{commit}") or b"").decode().strip()

    def add(self, flag: str, name: str, raw: bytes) -> None:
        path = self.work / f"{len(self.args):04d}" / name
        path.parent.mkdir()
        path.write_bytes(raw)
        self.args += [flag, str(path)]

    # ---------- the release ----------

    def find_release(self) -> dict[str, Any]:
        """The release gate's result, or {}. Without a tag for it, a gap: then nothing is bound to a release."""
        # The state file says only where to look; the tag decides.
        named = next((n for n in STATE_FILES if self.names_run(n)), None)
        self.state_file = named or STATE_FILES[0]
        try:
            rc = as_dict(parsed(read(self.root / self.state_file, self.root)).get("release_candidate"))
        except Unreadable as exc:
            rc = {} if named else self.last_tagged()
            if not rc:
                raise Stop(f"{self.state_file} {exc}: this is not a Conductor project, or its run left no state") from None
        rc = rc or ({} if named else self.last_tagged())  # a state file can be there without a run, with a scan's verdict
        where, gate = str(rc.get("evidence_dir")), {}
        if EVIDENCE_DIR.fullmatch(where):
            try:
                gate = parsed(read(self.root / where / "gate-result.json", self.root))
            except Unreadable:
                pass
        self.commit = str(gate.get("commit"))
        if COMMIT.fullmatch(self.commit) and self.commit_of(self.commit):
            self.release, self.name = self.root / where, Path(where).name
            if gate.get("status") == "tagged":
                if rc.get("commit") != self.commit:
                    raise Stop(f"{self.state_file}'s release candidate is of another commit than {where}/gate-result.json")
                self.check_manifest(f"refs/tags/{gate.get('tag')}")
                return gate
        else:
            self.commit, gate = self.commit_of("HEAD"), {}
        missing = [str(as_dict(m).get("item") or m)[:60] for m in as_list(gate.get("missing")) or as_list(rc.get("missing"))]
        what = f"the release gate refused this release; missing: {', '.join(missing) or 'not stated'}" \
            if "refused" in (gate.get("status"), rc.get("status")) else "no usable release gate result was recorded"
        if self.git("rev-parse", "--show-prefix") not in (b"\n", None):
            self.gap("release", what + ". The release gate only takes a project that is the top folder of its repository, and "
                                       "this one is in a subfolder, so it can get no dossier")
        else:
            self.gap("release", what + ". Only a tag binds evidence to a release, so there is no dossier", "/conduct rc")
        return gate

    def names_run(self, name: str) -> bool:
        """Whether that state file names a run, as rc-gate.py's names_run says: another tool's file of that name does not. A broken
        conductor-state.json is not passed over."""
        try:
            raw = read(self.root / name, self.root)
            state = parsed(raw)
            broken = not state and b"".join(raw.split()) != b"{}"
        except Unreadable:
            state, broken = {}, os.path.lexists(self.root / name)
        return (broken and name == STATE_FILES[0]) or any(state.get(k) not in (None, "") for k in RUN_KEYS)

    def last_tagged(self) -> dict[str, Any]:
        """Where the newest tagged release is, for a project without a state file; {} when there is none."""
        found = []
        for path in self.root.glob(".conductor/rc/*/gate-result.json"):
            try:
                gate = parsed(read(path, self.root))
            except Unreadable:
                continue
            if gate.get("status") == "tagged":
                found.append((str(gate.get("finished_at")), path.parent.relative_to(self.root).as_posix(), gate.get("commit")))
        return dict(zip(("evidence_dir", "commit"), max(found)[1:])) if found else {}

    def check_manifest(self, ref: str) -> None:
        if not self.commit_of(ref):
            raise Stop(f"the tag {ref} is not in this repository", "git fetch --tags, or make the release again: /conduct rc")
        if self.commit_of(ref) != self.commit:
            raise Stop(f"the tag {ref} is not on the commit the release gate tagged")
        try:
            raw = read(self.release / "rc-manifest.json", self.root)
        except Unreadable as exc:
            raise Stop(f"the tagged release's rc-manifest.json {exc}") from None
        message = (self.git("cat-file", "tag", ref) or b"").decode("utf-8", "replace")
        # the gate's own line, its last: other lines quote foreign text, which could hold another file's hash
        if re.findall(r"^manifest: .* sha256 ([0-9a-f]{64})$", message, re.MULTILINE)[-1:] != [sha(raw)]:
            raise Stop("rc-manifest.json changed after the release was tagged")
        manifest = parsed(raw)
        self.listed = {str(f.get("path")): str(f.get("sha256")) for f in map(as_dict, as_list(manifest.get("files")))}
        if manifest.get("code_hardener"):  # who released without a scan, and why
            self.gap("scan", str(manifest["code_hardener"]))
        if manifest.get("run_record"):  # who released without the record of the run, and why
            self.gap("run_record", str(manifest["run_record"]))
            self.no_run = f"{self.release.relative_to(self.root).as_posix()}/{STATE_FILES[0]}" not in self.listed
        self.bound = True
        self.add("--attach", "rc-manifest.json", raw)

    def evidence(self, path: Path) -> bytes:
        """A file the tagged manifest lists, byte for byte as it was then; as found when there is no tag."""
        raw, rel = read(path, self.root), path.relative_to(self.root).as_posix()
        if not self.bound:
            return raw
        if rel not in self.listed:
            raise Unreadable("is not in the tagged release's manifest")
        if self.listed[rel] != sha(raw):
            raise Unreadable("changed after the release was tagged")
        return raw

    def on_disk_or_listed(self, folder: Path, end: str) -> list[Path]:
        """The files under a folder, with those the manifest lists there and that are gone."""
        listed = {self.root / rel for rel in self.listed if rel.endswith(end) and folder in (self.root / rel).parents}
        return sorted(listed | set(folder.rglob("*" + end)))

    def needed(self, path: Path, use: Any) -> Any:
        """use(the file's bytes). A listed file that cannot be used stops the dossier: what it showed is not known, and
        without it a requirement it left unproven would look proven. That holds for an intact file too: the gate lists
        what is in these folders without a look inside."""
        todo = RESTORE
        try:
            raw = self.evidence(path)
            todo = REPLACE[path.suffix]  # it is as it was, so there is nothing to restore
            return use(raw)
        except Unreadable as exc:
            rel = path.relative_to(self.root).as_posix()
            if rel in self.listed:
                raise Stop(f"{rel} {exc}, so what it showed is not known", todo) from None
            self.gap("test_results" if path.suffix == ".xml" else "recorded_run", f"{rel} {exc}; left out")
            return None

    def collect_tests(self) -> None:
        # Only the folder the gate gives its test runs. An XML file anywhere else, such as a build artifact, is no run.
        for path in self.on_disk_or_listed(self.release / "junit", ".xml") if self.release else ():
            junit = self.needed(path, lambda raw: reduced_junit(raw, self.commit))
            if junit:
                self.add("--run", path.name, junit)
                self.settled.add(path.relative_to(self.root).as_posix())
                self.proof = True

    def collect_scans(self, gate: dict[str, Any]) -> None:
        scans, counted = as_dict(as_dict(gate.get("checks")).get("scans")), set()
        for kind in ("sast", "secrets", "dependencies"):
            tool = str(as_dict(scans.get("covered")).get(kind))
            if tool.startswith("codehardener"):  # `codehardener scan <id>`
                self.gap("scan", f"{kind}: Code Hardener covered it, but its report can quote code and secrets, so it is "
                                 "not copied into the dossier")
            elif tool != SCANNERS[kind]:
                self.gap("scan", f"{kind}: no scan of the release was recorded", "/conduct rc")
            else:
                counted.add(tool)
                try:
                    raw = self.evidence(self.release / "scans" / f"{tool}.sarif")
                    self.add("--scan", f"{tool}.sarif", without_text(raw))
                except Unreadable as exc:
                    self.gap("scan", f"{kind}: {tool}'s report {exc}", "/conduct rc")
        for tool in sorted(set(SCANNERS.values()) - counted):  # the tag binds the manifest, but not gate-result.json
            if self.release and (self.release / "scans" / f"{tool}.sarif").relative_to(self.root).as_posix() in self.listed:
                self.gap("scan", f"scans/{tool}.sarif is in the tagged release's manifest, but gate-result.json does not count it; left out")

    # ---------- recorded runs ----------

    def released_fingerprint(self) -> str | None:
        """The released commit's code fingerprint, with the kernel recorder's own exclusions."""
        script = Path(os.environ.get("CONDUCTOR_KERNEL_ROOT") or "/nonexistent") / "scripts" / "record-run.py"
        sys.dont_write_bytecode = True
        try:
            spec = importlib.util.spec_from_file_location("record_run", script)
            kernel = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(kernel)
            tree = {}
            for item in filter(None, (self.git("ls-tree", "-r", "-z", self.commit, "--", ".") or b"").split(b"\0")):
                meta, _, path = item.partition(b"\t")
                mode, _, oid = meta.decode().split(" ")
                tree[path.decode("utf-8", "surrogateescape")] = f"{mode} {oid}"
            lines = [f"{k}\0{v}" for k, v in sorted(tree.items()) if not kernel._excluded(k)]
        except Exception:  # no kernel, or one that cannot be used: every recorded run is then named as untied
            return None
        return "sha256:" + sha(("tree\n" + "\n".join(lines)).encode("utf-8", "surrogateescape"))

    def untied(self, record: dict[str, Any]) -> str | None:
        """Why a recorded run does not count for the release, or None."""
        if self.fingerprint is None:
            return "cannot be tied to the release: CONDUCTOR_KERNEL_ROOT does not name a usable conductor-kernel"
        if as_dict(record.get("code")).get("fingerprint") != self.fingerprint:
            return ("ran on code that is not the released code (what an earlier release attempt left in .conductor/rc/ counts "
                    "as code too: commit or remove it, then record again, then run the release gate)")
        try:
            output = read(self.root / RUNS / Path(str(record.get("output_file"))).name, self.root)
        except Unreadable as exc:
            return f"has an output that {exc}"
        return None if sha(output) == record.get("output_sha256") else "has an output that is not the one it recorded"

    def recorded(self, name: str) -> bytes | None:
        """A file of the runs folder that the release binds, or None (and a gap, when there is one)."""
        try:
            return self.evidence(self.root / RUNS / name)
        except Unreadable as exc:
            if os.path.lexists(self.root / RUNS / name):
                self.gap("recorded_run", f"{name} {exc}; left out")
            return None

    def kernel_refs(self) -> bool:
        """Whether design-refs.json is wholly the kernel's own record of the references that rules named, and no check's result."""
        path = self.root / RUNS / "design-refs.json"
        try:
            record = parsed(self.evidence(path) if path.relative_to(self.root).as_posix() in self.listed else read(path, self.root))
        except Unreadable:
            return False
        named = record.get("requirements")
        return set(record) == {"format", "requirements"} and record["format"] == "bulletproof.design-refs.v1" and isinstance(named, dict) and all(
            isinstance(v, dict) and set(v) == {"workflow", "legal_refs"} and isinstance(v["workflow"], str) and isinstance(v["legal_refs"], list)
            and all(isinstance(x, str) for x in v["legal_refs"]) for v in named.values())

    def collect_checks(self) -> None:
        declared = as_dict(parsed(self.git("show", f"{self.commit}:./.conductor/checks.json")).get("checks"))
        declared = {k: as_dict(v).get("argv") for k, v in declared.items()}
        runs = self.root / RUNS
        found = {p.relative_to(runs).as_posix()[:-5] for p in self.on_disk_or_listed(runs, ".json")} - set(KERNEL_FILES)
        found -= {f"design-{n}" for n in ("red", "green", "summary", "plans", "answers", "status")}  # the design gate's own
        if self.kernel_refs():
            found.discard("design-refs")
            self.settled.add(f"{RUNS}/design-refs.json")
        unlisted = "says that it was declared, but the released .conductor/checks.json does not list it"
        for name in sorted(found | set(declared)):
            raw = self.recorded(f"{name}.json")
            record = parsed(raw)
            why = "has no recorded run that the release binds" if raw is None else \
                "is a hook's run, which needs its output" if record.get("kind") == "hook" else \
                f"holds the record of another check, {str(record.get('check'))[:32]}" if record.get("check") != name else \
                "is mixed with the kernel's own record of references" if name == "design-refs" and "requirements" in record else \
                "was recorded with another command than the released .conductor/checks.json declares" \
                if name in declared and (record.get("declared") is not True or record.get("argv") != declared[name]) else \
                unlisted if name not in declared and record.get("declared") is True else \
                self.untied(record)
            self.settled.add(f"{RUNS}/{name}.json")  # a check proves no requirement, so a gap is enough
            if name.startswith("design-") and record and record.get("check") != name:
                self.gap("design_rule", f"{name}.json is a file of the design gate that this script does not know, so nothing in "
                                        f"it counts here. {kernel_version()} may be newer than this conductor-dev",
                         "update conductor-dev, then build the dossier again")
                continue
            if why:
                again = f"add {name} to .conductor/checks.json, commit, and record all checks again, or remove its record" if why == unlisted else \
                    f"{RECORD} record --project . --check {name}"
                self.gap("check", f"{name} {why}", f"{again}, then /conduct rc")
            else:
                self.add("--check-record", f"{name}.json", json.dumps(kept(record, CHECK_KEPT), indent=1).encode())

    def design_file(self, name: str) -> dict[str, Any]:
        """A record of the design gate, or {} when there is none."""
        path = self.root / RUNS / name
        if path.relative_to(self.root).as_posix() not in self.listed and not os.path.lexists(path):
            return {}

        def use(raw: bytes) -> dict[str, Any]:
            rec, rules = parsed(raw), as_dict(parsed(raw).get("rules"))
            if name == "design-red.json" and rec.get("run") == "red" and rec.get("rules") == {} and not self.design_applies():
                self.gap("design_rule", "design-red.json holds no rule; the design tests do not apply to this run")
                return {}
            whole = isinstance(rec.get("files"), list) and isinstance(rec.get("dropped_by_operator"), list) \
                if name == "design-summary.json" else rec.get("run") == name[7:-5] and rules and all(
                    isinstance(as_dict(r).get("result"), str) for r in rules.values())
            if not whole:
                raise Unreadable("is no record of what its name says")
            return rec
        return self.needed(path, use) or {}

    def design_applies(self) -> bool:
        """Whether the design gate's status or its summary says that design tests were meant for this run. In doubt, yes."""
        for name in ("design-status.json", "design-summary.json"):
            path = self.root / RUNS / name
            if path.relative_to(self.root).as_posix() not in self.listed and not os.path.lexists(path):
                continue
            try:
                rec = parsed(self.evidence(path))
            except Unreadable:
                return True
            flows = rec.get("workflows") if name == "design-status.json" else {"": {**rec, "status": "judged"}}
            if not isinstance(flows, dict) or any(as_dict(v).get("workflow", self.workflows[0]) in self.workflows
                                                  and as_dict(v).get("status") != "seen" for v in flows.values()):
                return True
        return False

    def design_record(self, name: str) -> bytes | None:
        record = self.design_file(name)
        if not record:
            return None
        rules = {k: kept(as_dict(v), RULE_KEPT) for k, v in as_dict(record.get("rules")).items()}
        revised = {k: kept(as_dict(v), ("id", "change")) for k, v in as_dict(record.get("revised")).items()}
        return json.dumps({**kept(record, ("format", "run", "recorder", "code_changed_during_run")), "rules": rules,
                           **({"revised": revised} if revised else {})}, indent=1).encode()

    def collect_beside(self, judged: set[str] | None) -> None:
        """What the design gate's other files say that stands nowhere else. They prove nothing, so gaps are enough.
        `judged`: the files its last judgement of this run looked at, None when there is none."""
        for name in ("status", "plans", "answers"):
            rel = f"{RUNS}/design-{name}.json"
            self.settled.add(rel)
            if rel not in self.listed and not os.path.lexists(self.root / rel):
                continue
            try:
                rec = parsed(self.evidence(self.root / rel))
            except Unreadable as exc:
                self.gap("design_rule", f"design-{name}.json {exc}")
                continue
            flows = [as_dict(v) for v in as_dict(rec.get("workflows")).values()]
            if rec.get("format") != f"bulletproof.design-{name}.v1" or name == "status" and not all(flows or [{}]):
                self.gap("design_rule", f"design-{name}.json is no record of what its name says")
            elif name != "status":
                if judged is not None and rel not in judged:
                    self.gap("design_rule", f"design-{name}.json came after the last judgement of the design", RECORD
                             + " gate --gate pre_release, then /conduct rc")
            else:
                states = {str(v.get("status")) for v in flows if v.get("workflow") in self.workflows}
                if not states and judged is None or states - {"applies", "seen"}:
                    self.gap("design_rule", "design tests not applied to this run, as far as design-status.json shows "
                                            f"({', '.join(sorted(states))[:40] or 'no entry for it'})")
                if "applies" in states and judged is None:
                    self.gap("design_rule", "design-status.json says that design tests apply, and there is no judgement of them",
                             RECORD + " gate --gate pre_release, then /conduct rc")
        for path in sorted((self.root / RUNS).glob("*.tampered-*")):
            self.gap("design_rule", f"{path.name[:80]}: the kernel set aside a record that something wrote by hand")

    def collect_summary(self) -> set[str] | None:
        """What the design gate judged (design-summary.json), if the kernel wrote one: what an operator dropped is named
        and never counts as met. Returns the files it judged."""
        summary = self.design_file("design-summary.json")
        if not summary:
            return None
        self.settled.add(f"{RUNS}/design-summary.json")
        ours = summary.get("workflow") in self.workflows
        for d in map(as_dict, summary["dropped_by_operator"]):
            said = {k: str(d[k]) if d.get(k) not in (None, "") else None for k in ("severity", "at", "words")}
            words = "words not recorded" if said["words"] is None else f'"{said["words"]}"' if len(said["words"]) <= 1000 else \
                f'"{said["words"][:1000]}…" (cut, all of it is in design-summary.json)'
            self.gap("design_rule", f"dropped, by a recorded answer: {str(d.get('finding'))[:80]} ({(said['severity'] or 'severity not recorded')[:30]}), "
                                    f"{(said['at'] or 'time not recorded')[:30]}: {words}{'' if ours else ', in another workflow'}")
        if not ours:
            self.gap("design_rule", "design-summary.json is of another workflow; left out")
            return None
        if self.fingerprint is None or as_dict(summary.get("code")).get("fingerprint") != self.fingerprint:
            self.gap("design_rule", "the design was not judged on the released code, as far as design-summary.json shows")
        for f in map(as_dict, as_list(summary.get("files"))):
            path = str(f.get("path"))
            copy = self.git("show", f"{self.commit}:./{path}")
            now = self.listed.get(path) or copy is not None and sha(copy)
            if now != f.get("sha256"):
                self.gap("design_rule", f"{path[:80]} " + ("is not the file the design gate judged" if now else
                                                           "is not bound to the release: commit it before /conduct rc"))
        self.add("--attach", "design-summary.json", json.dumps(kept(summary, SUMMARY_KEPT), indent=1).encode())
        return {str(as_dict(f).get("path")) for f in summary["files"]}

    def collect_design(self) -> None:
        self.collect_beside(self.collect_summary())
        again, (red, green) = GREEN, (self.design_record(f"design-{run}.json") for run in ("red", "green"))
        rules = {k: as_dict(v) for k, v in as_dict(parsed(green).get("rules")).items()}
        for rule in sorted(set(as_dict(parsed(red).get("rules"))) - set(rules)):
            self.gap("design_rule", f"{rule} has a red run and no green run", again)
        self.settled |= {f"{RUNS}/design-{run}.json" for run, record in (("red", red), ("green", green))}  # {} is a stop or a gap
        def foreign(record: Any) -> bool:
            return as_dict(record).get("workflow", "") not in ["", *self.workflows]
        if red:  # of whatever workflow: a red run can only keep a requirement unproven
            self.add("--design", "design-red.json", red)
            old = [k for k, v in sorted(as_dict(parsed(red).get("rules")).items()) if foreign(v)]
            if old:
                self.gap("design_rule", f"design-red.json holds rules of another workflow: {', '.join(old[:20])}")
        why = {k: "is of another workflow" if foreign(v) else self.untied(v) for k, v in sorted(rules.items())}
        if any(why.values()):
            # One process ran them all, so they count together or not at all. What did not plainly pass must not vanish
            # with them: its requirement would look proven by its other tests.
            open_ = [k for k, v in sorted(rules.items()) if v.get("result") != "passed" or type(v.get("exit_code")) is not int
                     or v["exit_code"] or v.get("test_changed_after_red") or v.get("command_changed_after_red")
                     or parsed(green).get("code_changed_during_run") is not False]
            rule, reason = next((k, v) for k, v in why.items() if v)
            if open_ and self.bound:
                raise Stop(f"design-green.json does not count ({rule} {reason}), and it holds rules that did not plainly pass: "
                           f"{', '.join(open_[:20])}", f"{'restore that output, or ' if 'output' in reason else ''}{again}, then "
                           "/conduct rc" if self.fingerprint else "set CONDUCTOR_KERNEL_ROOT to the installed conductor-kernel")
            self.open_rules = {q: k for k in open_ for q in as_list(rules[k].get("requirements")) if isinstance(q, str)}
            for rule, reason in why.items():
                self.gap("design_rule", f"design-green.json is left out: {rule} {reason or 'counts only with the others'}", again)
            return
        for rule, record in sorted(rules.items()):
            if record.get("result") != "passed":
                self.gap("design_rule", f"{rule}: its test did not pass ({str(record.get('result'))[:20]})", again)
            if record.get("test_changed_after_red"):
                self.gap("design_rule", f"{rule}: its test changed after the red run, and no review of that is recorded; a person must look at it")
        if rules:
            if parsed(green).get("code_changed_during_run") is not False:
                self.gap("design_rule", "the green run changed the code while it ran, so it proves nothing", again)
            self.add("--design", "design-green.json", green)
            self.proof = True

    def collect_sources(self, state: dict[str, Any]) -> None:
        """The approved PRD and design the run was started from (docs/APPROVED-SOURCES.md), compared with the released commit."""
        sources = state.get("approved_sources")
        try:
            check = runpy.run_path(str(Path(__file__).resolve().parent / "prd-intake.py"))["source_problems"]
            problems = check(state, str(self.root), self.commit)
        except Exception as exc:  # a check that did not run is no pass
            problems = [f"prd-intake.py beside this script could not check them: {type(exc).__name__}: {exc}"]
        for problem in problems:
            self.gap("approved_sources", f"compared with the released commit: {problem}", "put the approved version back, then /conduct rc")
        if sources and not problems:
            self.sources = {k: {"path": v["path"], "sha256": v["sha256"]} for k, v in sources.items()}
            self.add("--attach", "approved-sources.json", json.dumps({"format": "conductor-dev.approved-sources/v1",
                                                                      "approved_sources": self.sources}, indent=1).encode())

    def released_project(self) -> Path:
        """A folder with the requirements as the released commit holds them and the run's state as the gate copied it.
        What changed since then cannot change a verdict; a changed requirement is named."""
        def rows(raw: bytes) -> dict[str, Any]:
            data = json.loads(raw)
            both = [*data["requirements"], *as_list(data.get("integrations"))] if isinstance(data, dict) else data
            return {str(q["id"]): {k: v for k, v in q.items() if k != "status"} for q in both if q.get("id")}
        broken = (ValueError, KeyError, TypeError, AttributeError, RecursionError)
        released, where = self.git("show", f"{self.commit}:./BRD-tracker.json"), f"commit {self.commit[:12]}"
        if released is None:
            raise Stop(f"{where} holds no BRD-tracker.json, so nothing says what was asked for", "commit it, then /conduct rc")
        try:
            then = rows(released)
        except broken:
            raise Stop(f"the BRD-tracker.json of {where} cannot be read as a list of requirements", "correct it, commit it, "
                       "then /conduct rc") from None
        try:
            state = b"{}" if self.no_run else self.evidence(self.release / STATE_FILES[0] if self.bound else self.root / self.state_file)
        except Unreadable as exc:
            raise Stop(f"the release gate's copy of conductor-state.json {exc}", RESTORE + "; a release gate that keeps no "
                       "copy is too old for a dossier") from None
        self.workflows = [v for k in WORKFLOW_KEYS if (v := parsed(state).get(k)) and isinstance(v, str)] or [""]
        self.must_fixes = must_fixes(parsed(state))
        for m in self.must_fixes:
            if m.get("reason"):
                self.gap("must_fix", f"{json.dumps(m['id'])} ({m['severity']}) counts as open: {m['reason']}",
                         "a person looks at the reviews of its gate in conductor-state.json")
            elif m["status"] == "open":
                self.gap("must_fix", f"{json.dumps(m['id'])} ({m['severity']}) is still open, so the release stays refused", "fix it, then record a "
                         "closing review of its gate (conductor-kernel scripts/review-budget.py round --closing), then /conduct rc")
        if self.must_fixes:
            self.add("--attach", "must-fixes.json", json.dumps({"format": "conductor-dev.must-fixes/v1",
                                                                "must_fixes": self.must_fixes}, indent=1).encode())
        self.collect_sources(parsed(state))
        asked = json.loads(released)
        nameless = [str(n) for n, q in enumerate(asked["requirements"] if isinstance(asked, dict) else asked, 1) if not q.get("id")]
        if nameless:
            self.gap("requirements", f"BRD-tracker.json: entry {', '.join(nameless[:20])} has no id, so nothing can be joined to it",
                     "give it an id, commit it, then /conduct rc")
        more = [str(as_dict(q).get("id")) for q in as_list(parsed(released).get("integrations"))]
        if more:
            self.gap("integrations", f"{', '.join(more[:20])}{' and more' if more[20:] else ''}: not covered, because the "
                                     "dossier joins only requirements to tests; check them yourself")
        folder = self.work / "project"
        folder.mkdir()
        (folder / "BRD-tracker.json").write_bytes(released)
        (folder / "conductor-state.json").write_bytes(state)
        try:
            today = rows(read(self.root / "BRD-tracker.json", self.root))
            changed = sorted(i for i in then.keys() | today.keys() if then.get(i) != today.get(i))
        except (Unreadable, *broken):
            changed = ["cannot be compared"]
        if changed:
            self.gap("requirements", f"BRD-tracker.json changed since the released commit ({', '.join(changed)}); the "
                                     "dossier shows it as released")
        return folder


def must_fixes(state: dict[str, Any]) -> list[dict[str, Any]]:
    """The findings that blocked the release while the run went on (conductor-kernel docs/UNATTENDED.md): open, or closed
    by which review and on which commit. The kernel marks such an item for good (was_must_fix) and records which entry of
    its gate's history closed it (closed_by_entry). A marked item is open unless that entry says so. A state without the
    mark, of an earlier build or edited, cannot say which item it was: all with an id that a cap hit names are open."""
    budget, out = as_dict(state.get("review_budget")), {}
    named = {f"{h.get('phase')}:{h.get('gate')}:{i}" for h in map(as_dict, as_list(budget.get("cap_hits")))
             if h.get("action") in ("repair_round", "must_fix") for i in as_list(h.get("finding_ids"))}
    items = [(f"{i.get('phase')}:{i.get('gate')}:{i.get('id')}", i) for i in map(as_dict, as_list(budget.get("open_items")))]
    marked = {name for name, i in items if i.get("was_must_fix") is True}
    for name, item in items:
        mark, blocks = item.get("was_must_fix") is True, item.get("status") == "blocks_run"
        this = (name, str(item.get("id_digest")), str(item.get("severity")))
        if not (mark or name in named - marked or blocks and (name in named or not budget.get("stopped"))) \
                or as_dict(out.get(this)).get("status") == "open":
            continue
        history = as_list(as_dict(as_dict(budget.get("gates")).get(name[:-len(str(item.get("id"))) - 1])).get("history"))
        n = item.get("closed_by_entry") if mark and item.get("status") == "resolved" else None
        h = as_dict(history[n - 1]) if type(n) is int and 0 < n <= len(history) else {}
        closed = item.get("id") in as_list(h.get("resolved")) and not h.get("over_cap")
        by = f"closing review {h['closing']}" if "closing" in h else f"review round {h.get('round')}"
        out[this] = {"id": name[:200], "severity": this[2][:20], "status": "closed" if closed else "open",
                     "closed_by": by if closed else None, "commit": str(h["commit"])[:64] if closed and h.get("commit") else None,
                     **({} if closed or blocks else {"reason": "no review confirms that it was closed"})}
    return list(out.values())


# ---------- bpc ----------

def call(*argv: str) -> tuple[int, str]:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=BPC_TIMEOUT)
    except subprocess.TimeoutExpired:
        return 124, f"no answer from bpc in {BPC_TIMEOUT // 60} minutes"
    return r.returncode, r.stdout if r.stdout.strip() else r.stderr


def write_new(path: Path, text: str) -> None:
    """Only ever a new file: never through a link, never over a file that is there."""
    with open(path, "x", encoding="utf-8") as f:
        f.write(text)


def signing(root: Path) -> tuple[str, str] | None:
    key, public = os.environ.get("BPC_DOSSIER_KEY"), os.environ.get("BPC_DOSSIER_PUBLIC_KEY")
    if not key and not public:
        return None
    if not key or not public:
        raise Usage("set both BPC_DOSSIER_KEY (the key file) and BPC_DOSSIER_PUBLIC_KEY (what `bpc dossier keygen` "
                    "printed), or neither for an unsigned dossier")
    try:
        path = Path(key).expanduser().resolve()
        there = path.is_file()
    except (OSError, ValueError, RuntimeError):  # the message could hold the text of a key given in place of its path
        there = False
    if not there:
        raise Usage("BPC_DOSSIER_KEY does not name a file")
    top = subprocess.run(["git", "rev-parse", "--show-toplevel"], cwd=root, capture_output=True, text=True).stdout.strip()
    if path.is_relative_to(root) or top and path.is_relative_to(Path(top).resolve()):
        raise Usage("the signing key is inside the project's repository, where it could be committed; keep it elsewhere")
    return str(path), public


def find_bpc(run: Run) -> str | None:
    bpc = shutil.which(os.environ.get("BPC_BIN") or "bpc")
    if bpc is None:
        run.gap("bpc", "bpc is not installed (not on PATH, or BPC_BIN is not an executable file), so no dossier can be "
                       "built", GET_BPC)
    elif "--fingerprint" not in call(bpc, "dossier", "build", "--help")[1]:
        run.gap("bpc", "this bpc is too old for the build dossier (`bpc dossier build` has no --fingerprint)", GET_BPC)
        return None
    return bpc


def cited_laws(project: Path) -> list[str]:
    """The laws the requirements cite in legal_refs, for the command line of bpc. A name that no law can have is left out
    here only: bpc reads the same tracker and refuses a reference to no entry by name."""
    data = json.loads((project / "BRD-tracker.json").read_bytes())
    refs = [ref for q in as_list(data.get("requirements") if isinstance(data, dict) else data) for ref in as_list(as_dict(q).get("legal_refs"))]
    laws = {ref.partition(":")[0] for ref in refs if isinstance(ref, str) and ":" in ref}
    return sorted(law for law in laws if LAW.fullmatch(law))[:100]  # far more than there are, and short enough for any command line


def unrecorded_origin(project: Path) -> list[str]:
    """The requirements with legal_refs and no legal_refs_proposed list: the kernel (from 0.6.0) keeps that list for what an
    agent proposed, so without it nothing shows whether an agent or a person chose the references."""
    data = json.loads((project / "BRD-tracker.json").read_bytes())
    return [str(q.get("id")) for q in map(as_dict, as_list(data.get("requirements") if isinstance(data, dict) else data))
            if as_list(q.get("legal_refs")) and not isinstance(q.get("legal_refs_proposed"), list)]


def unmarked_references(project: Path) -> str:
    """The lines of UNMARKED: each requirement with its references that are not listed as proposed by an agent."""
    data = json.loads((project / "BRD-tracker.json").read_bytes())
    rows = [(q.get("id"), [r for r in as_list(q.get("legal_refs")) if r not in as_list(q.get("legal_refs_proposed"))])
            for q in map(as_dict, as_list(data.get("requirements") if isinstance(data, dict) else data))]
    return "".join(f"{one_line(str(q))}: {', '.join(one_line(str(r)) for r in refs)}\n" for q, refs in rows if refs)


def make(run: Run, bpc: str, keys: tuple[str, str] | None, project: Path, out: Path) -> bool:
    rc, text = call(bpc, "dossier", "build", "--path", str(project), "--out", str(out), "--commit", run.commit,
                    *(["--fingerprint", run.fingerprint] if run.fingerprint else []),
                    *(["--key", keys[0]] if keys else ["--unsigned"]),
                    *(f"--framework={law}" for law in cited_laws(project)), *run.args)
    if rc != 0:
        run.gap("bpc", f"bpc dossier build refused: {' '.join(text.split())[:600]}")
    return rc == 0


def rule_tests(model: dict[str, Any]) -> tuple[set[str], set[str]]:
    """Of the tests of design rules: those whose command changed after the first run, and those with a run that did not
    pass, was killed, was of other code or is contradicted by a first run on the same code."""
    rules = [(r["test"] if r["test"].startswith(r["file"] + "::") else f"{r['file']}::{r['test']}", r)
             for run in model.get("design", []) if run["run"] == "green" for r in run["rules"]]
    return {t for t, r in rules if r.get("command_changed_after_red")}, \
        {t for t, r in rules if r["result"] != "passed" or r.get("ended_badly") or r.get("other_code") or r.get("contradicted")}


def standing(r: dict[str, Any], commands: set[str], stopped: set[str]) -> tuple[str, str]:
    """(what one requirement of bpc's model has, what to do next). `commands`, `stopped`: see rule_tests()."""
    tests = r["tests"]
    if r["verdict"] == "proven":
        return "its tests passed", "nothing for this requirement; the release itself is what is missing"
    bad = sorted({t["test"] for t in tests if t["outcome"] in ("failed", "error")})
    if bad:
        return f"a test for it failed: {', '.join(bad[:3])}", "make it pass"
    passed = {t["test"] for t in tests if t["outcome"] == "passed"}
    changed = {t["test"] for t in tests if t["outcome"] == "passed_but_test_changed"}
    idle = {t["test"] for t in tests} - passed | {*r["unseen_test_files"], *r["unsettled_rule_tests"]}
    parts = [(f"{what}: {', '.join(sorted(names)[:3])}", todo) for what, names, todo in (
        ("passed, test changed, review not recorded", changed - commands,
         "a person looks at what changed in that test since its first run; no record can show that yet"),
        ("its test command changed after the first run", idle & commands,
         "a person looks at what changed in that command since the first run; no record can show that yet"),
        ("no passing run of", idle - changed - commands, "make every test for it run and pass"),
        ("a run of it did not pass or does not count", idle & stopped & (changed | commands), "make every test for it run and pass")) if names]
    if parts:
        return "; ".join(has for has, _ in parts), "; ".join(dict.fromkeys(todo for _, todo in parts))
    return ("no test checks it", f"write a test whose name carries {r['id']}, or name its file in test_files") if not tests else \
        ("a test of its name was skipped as well as passed", "make every test for it run and pass")


def changed_tests(rows: list[dict[str, Any]]) -> str:
    n = sum(r["verdict"] == "unreviewed" for r in rows)
    return f", {n} passed with a changed test (review not recorded)" if n else ""


def without_release(run: Run, project: Path) -> tuple[str, list[dict[str, str]]]:
    """(headline, what each requirement has and needs) when no tag binds the evidence. bpc works the verdicts out in a
    folder that is thrown away: nothing is signed and nothing is kept."""
    bpc, draft = find_bpc(run), run.work / "draft"
    head = "NOT A DOSSIER, nothing is signed."
    if bpc and run.proof and make(run, bpc, None, project, draft):
        model = json.loads((draft / "dossier.json").read_text(encoding="utf-8"))
        rows, told = model["requirements"], rule_tests(model)
        count = sum(r["verdict"] == "proven" for r in rows)
        doubt = run.open_rules
        count -= sum(r["verdict"] == "proven" and r["id"] in doubt for r in rows)
        return f"{head} The tests of {count} of {len(rows)} requirements passed{changed_tests(rows)}, but no release binds them.", [
            dict(zip(("id", "has", "next"), (r["id"], *(standing(r, *told) if r["id"] not in doubt else
                 (f"its design rule {doubt[r['id']]} did not plainly pass, and that run does not count", GREEN))))) for r in rows]
    has, todo = ("no result per test was recorded", "see test_results below") if bpc and not run.proof else \
        ("not known: a usable bpc is needed to work it out", "see bpc below")
    data = json.loads((project / "BRD-tracker.json").read_bytes())
    return head, [{"id": str(as_dict(q).get("id")), "has": has, "next": todo}
                  for q in as_list(data.get("requirements") if isinstance(data, dict) else data)]


def build(run: Run, keys: tuple[str, str] | None, project: Path) -> Path | None:
    """The dossier's folder, put in place only after bpc verified it."""
    bpc = find_bpc(run)
    if bpc is None or not run.proof:
        return None
    out_root = run.root / OUT_ROOT
    if out_root.is_symlink() or out_root.exists() and not out_root.is_dir():
        raise Usage(f"{OUT_ROOT} is a symbolic link or not a folder")
    out_root.mkdir(exist_ok=True)
    if not os.path.lexists(out_root / ".gitignore"):
        try:
            write_new(out_root / ".gitignore", "*\n")
        except FileExistsError:  # another run at the same time
            pass
    if run.git("check-ignore", "-q", f"{OUT_ROOT}/x/dossier.md") is None:
        run.gap("output", f"{OUT_ROOT} is not ignored by git, so the next release gate would find an unclean project",
                f"put * into {OUT_ROOT}/.gitignore")
    with tempfile.TemporaryDirectory(prefix=".draft-", dir=out_root) as tmp:
        draft = Path(tmp) / "dossier"
        if not make(run, bpc, keys, project, draft):
            return None
        rc, out = call(bpc, "dossier", "verify", str(draft), *([f"--anchor={keys[1]}"] if keys else ["--unsigned"]))
        if rc != (0 if keys else 3):  # 3: consistent, but unsigned
            run.gap("verification", f"the dossier did not verify and was not kept: {' '.join(out.split())[:600]}")
            return None
        for n in range(1, 10000):
            if not any(os.path.lexists(out_root / f"{run.name}-{n}{end}") for end in ("", ".gaps.json")):
                try:
                    return draft.rename(out_root / f"{run.name}-{n}")
                except OSError:  # another run took the number in between
                    continue
        raise Usage(f"{OUT_ROOT} is full")


def execute(root: Path, work: Path) -> dict[str, Any]:
    keys = signing(root)
    run = Run(root, work)
    result: dict[str, Any] = {"status": "not_built", "headline": "NO DOSSIER", "dossier": None, "signed": False,
                              "law_references_without_origin": [], "gaps": run.gaps}
    folder = None
    try:
        gate = run.find_release()
        run.fingerprint = run.released_fingerprint()
        project = run.released_project()
        result["law_references_without_origin"] = unrecorded_origin(project)
        if unmarked := unmarked_references(project):
            run.add("--attach", UNMARKED, f"References without a mark: no record shows whether a person confirmed them.\n\n{unmarked}"
                    .encode("utf-8", "replace"))
        run.collect_tests()
        run.collect_scans(gate)
        run.collect_checks()
        run.collect_design()
        # The net under the steps above: no listed result may vanish without a word.
        results = re.compile(rf"{re.escape(run.release.relative_to(root).as_posix() if run.release else '-')}/junit/.*\.xml"
                             rf"|{re.escape(RUNS)}/(?!(?:{'|'.join(KERNEL_FILES)})\.json).*\.json")
        lost = sorted(rel for rel in run.listed if results.fullmatch(rel) and rel not in run.settled)
        if lost:
            raise Stop(f"{', '.join(lost[:20])}: neither used nor left out for a stated reason", "report this as a fault of "
                       "build-dossier.py")
        if not run.proof:
            run.gap("test_results", "no result per test was recorded, so no requirement can be proven",
                    "let the release gate's test run write JUnit XML into the folder $CONDUCTOR_JUNIT_DIR, one file per run "
                    "(the gate's own pytest run does; a test_command has to, for example sh -c 'pytest "
                    f"--junitxml=$CONDUCTOR_JUNIT_DIR/pytest.xml'), or {GREEN}; then /conduct rc")
        if run.bound and keys is None:
            run.gap("signature", "no signing key is set up, so the dossier is UNSIGNED and does not show who made it",
                    "bpc dossier keygen <file outside the project>, then set BPC_DOSSIER_KEY to that file and "
                    "BPC_DOSSIER_PUBLIC_KEY to the public key it prints")
        if run.bound:
            folder = build(run, keys, project)
        else:
            result["headline"], result["requirements"] = without_release(run, project)
    except Stop as exc:
        why, *todo = exc.args
        run.gap("release_evidence", f"{why}; nothing was built", todo[0] if todo else "/conduct rc")
        if not run.bound and run.release is None:
            result["headline"] = "NOT A DOSSIER, nothing is signed."
    result["commit"], result["must_fixes"] = run.commit, run.must_fixes
    if run.sources:
        result["approved_sources"] = run.sources
    if folder:
        model = json.loads((folder / "dossier.json").read_text(encoding="utf-8"))
        for r in model["requirements"]:
            if r["verdict"] != "proven":
                has, todo = standing(r, *rule_tests(model))
                run.gap("requirement", f"{r['id']} {'failing' if r['verdict'] == 'failing' else 'not proven'}: {has}", todo)
        for c in model.get("checks", []):
            if c["verdict"] != "passed":
                run.gap("check", f"{c['check']} did not pass")
        for r in model["runs"]:
            bad = r["counts"]["failed"] + r["counts"]["error"]
            if bad:
                run.gap("test_results", f"{Path(r['path']).name}: {bad} tests failed, whether or not a requirement names them")
        for scan in model["scans"]:
            if scan["completed"] is not True:
                run.gap("scan", f"{Path(scan['path']).name}: the report does not show a scan that ran cleanly")
        for note in model["notes"]:
            run.gap("note", note)
        s = model["summary"]
        result.update(status="built", signed=keys is not None, dossier=folder.relative_to(root).as_posix(),
                      headline=("" if keys else "UNSIGNED: ") + f"{s['proven']} of {s['requirements']} requirements proven"
                      + changed_tests(model["requirements"]))
        write_new(folder.with_name(folder.name + ".gaps.json"), json.dumps(result, indent=2) + "\n")
    return result


def render(result: dict[str, Any]) -> str:
    lines = [result["headline"]]
    if result["dossier"]:
        lines.append(f"Dossier: {result['dossier']}/dossier.md, checked by bpc, commit {result['commit'][:12]}")
    lines += [f"Started from the approved {kind}: {s['path']}, SHA-256 {s['sha256']}"
              for kind, s in sorted(result.get("approved_sources", {}).items(), reverse=True)]
    if result.get("requirements"):
        lines += ["What each requirement has, and what to do next:",
                  *(f"  - {q['id']}: {q['has']}. Next: {q['next']}" for q in result["requirements"])]
    if result.get("must_fixes"):
        lines += ["Findings that blocked the release until a review closed them:", *(
            f"  - {json.dumps(m['id'])} ({m['severity']}): " + (", ".join(filter(None, ("open", m.get("reason")))) if m["status"] == "open" else
            f"closed by {m['closed_by']}, commit {m['commit'][:12] if m['commit'] else 'not recorded'}") for m in result["must_fixes"])]
    if ids := result["law_references_without_origin"]:
        lines.append(f"Law references of {', '.join(ids[:10])}{f' and {len(ids) - 10} more' if ids[10:] else ''}: origin not recorded. The dossier shows them "
                     "without a mark, but nothing shows that a person confirmed them.")
    lines.append(f"Missing ({len(result['gaps'])}):" if result["gaps"] else "Nothing is missing.")
    seen = Counter()
    for g in result["gaps"]:
        seen[g["item"]] += 1
        if seen[g["item"]] <= 10:
            lines.append(f"  - {g['item']}: {g['detail']}" + (f". Do: {g['fix']}" if g.get("fix") else ""))
    lines += [f"  - {item}: {n - 10} more; --format json lists all" for item, n in seen.items() if n > 10]
    return "\n".join(map(one_line, lines)) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="Build and check the proof dossier of a finished run, and name every gap.")
    ap.add_argument("--project", default=".", help="the built project's directory (default: here)")
    ap.add_argument("--format", choices=("text", "json"), default="text")
    args = ap.parse_args()
    root = Path(args.project).resolve()
    try:
        if not root.is_dir():
            raise Usage(f"{args.project} is not a directory")
        with tempfile.TemporaryDirectory(prefix="build-dossier.") as work:
            result = execute(root, Path(work))
    except Usage as exc:
        print(one_line(f"build-dossier: {exc}"), file=sys.stderr)
        return 2
    except Exception as exc:  # a crash would exit 1, which says that a dossier was built
        print(one_line(f"build-dossier: stopped by an unexpected error, {type(exc).__name__}: {exc}"), file=sys.stderr)
        return 3
    text = json.dumps(result, indent=2) + "\n" if args.format == "json" else render(result)
    sys.stdout.buffer.write(text.encode("utf-8", "replace"))  # whatever encoding the terminal claims
    return 3 if result["status"] != "built" else 1 if result["gaps"] else 0


if __name__ == "__main__":
    sys.exit(main())
