#!/usr/bin/env python3
"""build-dossier.py: the proof dossier of a finished run, from what the run recorded. No agent, no model call.

    python3 build-dossier.py [--project DIR] [--run JUNIT.xml ...] [--format text|json]

It collects requirement -> test -> run -> scan -> release commit from the project, has `bpc dossier`
(bulletproof-compliance) build and sign the dossier, has `bpc` verify it, and names every gap. A proof that is
missing is listed as missing; nothing here can turn a gap into a pass.

What it reads:
  BRD-tracker.json, conductor-state.json   the requirements and the run's own state
  .conductor/rc/<tag>/                     the release gate's evidence (scripts/rc-gate.py): gate-result.json, the
                                           scan reports, and every JUnit XML file, whatever wrote it
  .conductor/runs/                         recorded checks and design rules (conductor-kernel's record-run.py)

What ties it to the release: the gate's evidence is of the commit it names, and when that commit was tagged,
every file must still be what the manifest named in the tag lists. A recorded check or design rule counts only
when its code fingerprint is the released commit's, worked out with the kernel's own rules (CONDUCTOR_KERNEL_ROOT).
Without a gate result the dossier is of the current commit, and says that it is not a release.

What stays out: log text. A JUnit file is reduced to test names and outcomes, a recorded check or rule is cited
without its output (the record holds its SHA-256), and the gate's result is not copied (the state file names its
outcome).

Signing: BPC_DOSSIER_KEY names the private key file (`bpc dossier keygen FILE` makes one) and
BPC_DOSSIER_PUBLIC_KEY holds the public key it printed. With neither, the dossier is UNSIGNED and says so.
This script never makes a key.

The dossier goes to .conductor-dossier/<tag or commit>-<n>/ in the project, ignored by git, with the full list of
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
import shutil
import subprocess
import sys
import tempfile
import xml.etree.ElementTree as ET
from collections import Counter
from pathlib import Path
from typing import Any

OUT_ROOT = ".conductor-dossier"
RUNS = ".conductor/runs"
EVIDENCE_DIR = re.compile(r"\.conductor/rc/[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
MAX_BYTES = 64 * 1024 * 1024
# What a JUnit file keeps in the dossier, by element: its attributes. A property is kept only when it names a commit.
JUNIT_KEPT = {"testsuites": (), "testsuite": ("timestamp",), "testcase": ("classname", "name"), "error": (),
              "failure": (), "skipped": (), "properties": (), "property": ("name", "value")}
GET_BPC = ("install the bulletproof-compliance plugin, which provides bpc, or: pip install 'bulletproof-compliance @ "
           "git+https://github.com/BulletproofSoftwareAI/bulletproof-compliance'; or set BPC_BIN to it")
RECORD = 'python3 "$CONDUCTOR_KERNEL_ROOT/scripts/record-run.py"'


class Usage(Exception):
    pass


class Unreadable(Exception):
    pass


class Stop(Exception):
    """The evidence contradicts itself: nothing may be signed."""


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


def as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def parsed(raw: bytes | None) -> dict[str, Any]:
    """The JSON object in raw, or {} for anything else: every caller treats a missing field as a gap."""
    try:
        return as_dict(json.loads(raw or b""))
    except (ValueError, RecursionError):
        return {}


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def reduced_junit(raw: bytes, commit: str | None = None) -> bytes | None:
    """The file's test names, outcomes and commits and nothing a test printed; None when it is not a JUnit file. A
    commit given is named for the whole file: the release gate ran these tests in a fresh checkout of it."""
    try:
        text = raw.decode("utf-8-sig")  # parsed as text, so no declared encoding can hide a DOCTYPE from this check
        if re.search(r"<!\s*(DOCTYPE|ENTITY)", text, re.IGNORECASE):
            raise Unreadable("has a DOCTYPE or an ENTITY declaration")
        root = ET.fromstring(text)
    except (UnicodeDecodeError, ET.ParseError):
        raise Unreadable("is not well-formed XML in UTF-8") from None
    if root.tag not in ("testsuites", "testsuite"):
        return None
    if root.find(".//testcase") is None:
        raise Unreadable("holds no test")
    for el in list(root.iter()):
        el.text = el.tail = None
        el.attrib = {k: v for k, v in el.attrib.items() if k in JUNIT_KEPT.get(el.tag, ())}
        for child in list(el):
            if child.tag not in JUNIT_KEPT or (child.tag == "property" and child.get("name") != "commit"):
                el.remove(child)
        if el.tag == "property" and not re.fullmatch(r"[0-9a-fA-F]{7,64}", el.get("value") or ""):
            el.set("value", "not a commit id")
    if commit:
        properties = ET.Element("properties")
        ET.SubElement(properties, "property", {"name": "commit", "value": commit})
        root.insert(0, properties)
    return ET.tostring(root, encoding="utf-8", xml_declaration=True)


def without_people(raw: bytes) -> bytes:
    """A gitleaks SARIF report as the proof needs it (rule, file, line, commit), without the commit's author, mail
    address, date and message: a dossier is handed to other people."""
    report = parsed(raw)
    for run in report.get("runs") or []:
        for result in as_dict(run).get("results") or []:
            marks = as_dict(as_dict(result).get("partialFingerprints"))
            as_dict(result)["partialFingerprints"] = {k: v for k, v in marks.items() if k == "commitSha"}
    if not report:
        raise Unreadable("is not a JSON object")
    return (json.dumps(report, indent=1) + "\n").encode()


class Run:
    def __init__(self, root: Path, work: Path):
        self.root, self.work = root, work
        self.gaps: list[dict[str, str]] = []
        self.args: list[str] = []
        self.proof = False  # something that shows a test's outcome
        self.commit = self.name = ""
        self.release: Path | None = None  # the release gate's evidence folder
        self.listed: dict[str, str] | None = None  # the files a tagged release's manifest lists
        self.fingerprint: str | None = None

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

    def find_release(self, state: dict[str, Any]) -> dict[str, Any]:
        """The release gate's result; sets the commit everything else is held to."""
        rc = as_dict(state.get("release_candidate"))
        where, gate = str(rc.get("evidence_dir")), {}
        if EVIDENCE_DIR.fullmatch(where):
            try:
                gate = parsed(read(self.root / where / "gate-result.json", self.root))
            except Unreadable:
                pass
        commit = str(gate.get("commit"))
        if not (COMMIT.fullmatch(commit) and self.commit_of(commit)):
            self.commit = self.commit_of("HEAD")
            if not self.commit:
                raise Stop("the project has no commit, so nothing can be tied to a release")
            self.name = self.commit[:12]
            self.gap("release", "no usable release gate result was recorded; this dossier is of the current commit "
                                f"{self.name}, which is not a release", "/conduct rc")
            return {}
        self.commit, self.release, self.name = commit, self.root / where, Path(where).name
        if rc.get("commit") != commit:
            raise Stop(f"conductor-state.json's release candidate is of another commit than {where}/gate-result.json")
        if gate.get("status") == "tagged":
            self.check_manifest(f"refs/tags/{gate.get('tag')}")
        else:
            missing = ", ".join(str(as_dict(m).get("item"))[:60] for m in gate.get("missing") or []) or "not stated"
            self.gap("release", f"the release gate refused {self.name}; missing: {missing}. Its evidence is used as "
                                "found: only a tag pins it", "/conduct rc")
        return gate

    def check_manifest(self, ref: str) -> None:
        if self.commit_of(ref) != self.commit:
            raise Stop(f"the tag {ref} is not on the commit the release gate tagged")
        try:
            raw = read(self.release / "rc-manifest.json", self.root)
        except Unreadable as exc:
            raise Stop(f"the tagged release's rc-manifest.json {exc}") from None
        if sha(raw) not in (self.git("cat-file", "tag", ref) or b"").decode("utf-8", "replace"):
            raise Stop("rc-manifest.json changed after the release was tagged")
        self.listed = {f["path"]: f["sha256"] for f in parsed(raw)["files"]}
        self.add("--attach", "rc-manifest.json", raw)

    def evidence(self, path: Path) -> bytes:
        """One file of the release gate's evidence, held to the tag's manifest when there is one."""
        raw, rel = read(path, self.root), path.relative_to(self.root).as_posix()
        if self.listed is not None and rel not in self.listed:
            raise Unreadable("is not in the tagged release's manifest")
        if self.listed is not None and self.listed[rel] != sha(raw):
            raise Stop(f"{rel} changed after the release was tagged")
        return raw

    def collect_tests(self, by_hand: list[str]) -> None:
        for path in sorted(self.release.rglob("*.xml")) if self.release else ():
            try:
                junit = reduced_junit(self.evidence(path), self.commit)
            except Unreadable as exc:
                self.gap("test_results", f"{path.relative_to(self.root)} {exc}; left out")
                continue
            if junit is not None:  # otherwise another report, such as coverage
                self.add("--run", path.name, junit)
        for path in [Path(p).absolute() for p in by_hand]:
            try:
                junit = reduced_junit(read(path, path.parent))
            except Unreadable as exc:
                raise Usage(f"--run {path} {exc}") from None
            if junit is None:
                raise Usage(f"--run {path} is not a JUnit XML file")
            self.add("--run", path.name, junit)
            self.gap("test_results", f"{path.name} was given by hand; nothing ties it to commit {self.commit[:12]}")
        self.proof = "--run" in self.args

    def collect_scans(self, gate: dict[str, Any]) -> None:
        scans = as_dict(as_dict(gate.get("checks")).get("scans"))
        for kind in ("sast", "secrets", "dependencies"):
            tool = str(as_dict(scans.get("covered")).get(kind))
            if tool == "codehardener":
                self.gap("scan", f"{kind}: Code Hardener covered it, but its report can quote code and secrets, so it is "
                                 "not copied into the dossier")
            elif tool not in ("semgrep", "gitleaks", "trivy"):
                self.gap("scan", f"{kind}: no scan of the release was recorded", "/conduct rc")
            else:
                try:
                    raw = self.evidence(self.release / "scans" / f"{tool}.sarif")
                    self.add("--scan", f"{tool}.sarif", without_people(raw) if tool == "gitleaks" else raw)
                except Unreadable as exc:
                    self.gap("scan", f"{kind}: {tool}'s report {exc}", "/conduct rc")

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
            return "ran on code that is not the released code"
        try:
            output = read(self.root / RUNS / Path(str(record.get("output_file"))).name, self.root)
        except Unreadable as exc:
            return f"has an output that {exc}"
        return None if sha(output) == record.get("output_sha256") else "has an output that is not the one it recorded"

    def recorded(self, name: str) -> bytes | None:
        """A file of the runs folder, or None (and a gap, when it is there but cannot be read)."""
        try:
            return read(self.root / RUNS / name, self.root)
        except Unreadable as exc:
            if os.path.lexists(self.root / RUNS / name):
                self.gap("recorded_run", f"{name} {exc}; left out")
            return None

    def collect_checks(self) -> None:
        declared = as_dict(parsed(self.git("show", f"{self.commit}:./.conductor/checks.json")).get("checks"))
        found = {p.stem for p in (self.root / RUNS).glob("*.json")} - {"gate-status", "design-red", "design-green"}
        for name in sorted(found | set(declared)):
            raw = self.recorded(f"{name}.json")
            record = parsed(raw)
            why = "is declared but has no recorded run" if raw is None else \
                "is a hook's run, which needs its output" if record.get("kind") == "hook" else self.untied(record)
            if why:
                self.gap("check", f"{name} {why}", f"{RECORD} record --project . --check {name}")
            else:
                self.add("--check-record", f"{name}.json", raw)

    def collect_design(self) -> None:
        again = f"{RECORD} design --green"
        red, green = self.recorded("design-red.json"), self.recorded("design-green.json")
        rules = {k: as_dict(v) for k, v in as_dict(parsed(green).get("rules")).items()}
        for rule in sorted(set(as_dict(parsed(red).get("rules"))) - set(rules)):
            self.gap("design_rule", f"{rule} has a red run and no green run", again)
        if red:
            self.add("--design", "design-red.json", red)
        for rule, record in sorted(rules.items()):
            why = self.untied(record)
            if why:
                self.gap("design_rule", f"the green run is left out: {rule} {why}", again)
                return
            if record.get("result") != "passed":
                self.gap("design_rule", f"{rule}: its test did not pass ({str(record.get('result'))[:20]})", again)
            if record.get("test_changed_after_red"):
                self.gap("design_rule", f"{rule}: its test changed after the red run; a person must look at it")
        if rules:
            if parsed(green).get("code_changed_during_run") is not False:
                self.gap("design_rule", "the green run changed the code while it ran, so it proves nothing", again)
            self.add("--design", "design-green.json", green)
            self.proof = True

    def check_tracker(self) -> None:
        """The requirements the dossier lists must still be the ones that were released."""
        def ids(raw: bytes | None) -> dict[str, Any]:
            data = json.loads(raw or b"")
            return {str(r["id"]): r.get("description") for r in (data["requirements"] if isinstance(data, dict) else data)}
        try:
            then = ids(self.git("show", f"{self.commit}:./BRD-tracker.json"))
            now = ids(read(self.root / "BRD-tracker.json", self.root))
        except (Unreadable, ValueError, KeyError, TypeError, AttributeError):
            self.gap("requirements", "BRD-tracker.json cannot be compared with the released commit's, so the list may have "
                                     "changed since")
            return
        changed = sorted(i for i in then.keys() | now.keys() if i not in then or i not in now or then[i] != now[i])
        if changed:
            self.gap("requirements", f"added, removed or reworded since the released commit: {', '.join(changed)}")


# ---------- bpc ----------

def call(*argv: str) -> tuple[int, str]:
    r = subprocess.run(argv, capture_output=True, text=True, errors="replace")
    return r.returncode, r.stdout if r.stdout.strip() else r.stderr


def signing(root: Path) -> tuple[str, str] | None:
    key, public = os.environ.get("BPC_DOSSIER_KEY"), os.environ.get("BPC_DOSSIER_PUBLIC_KEY")
    if not key and not public:
        return None
    if not key or not public:
        raise Usage("set both BPC_DOSSIER_KEY (the key file) and BPC_DOSSIER_PUBLIC_KEY (what `bpc dossier keygen` "
                    "printed), or neither for an unsigned dossier")
    path = Path(key).expanduser().resolve()
    if not path.is_file():
        raise Usage("BPC_DOSSIER_KEY does not name a file")
    if path.is_relative_to(root):
        raise Usage("the signing key is inside the project, where it could be committed; keep it elsewhere")
    return str(path), public


def build(run: Run, keys: tuple[str, str] | None) -> Path | None:
    """The dossier's folder, put in place only after bpc verified it."""
    bpc = shutil.which(os.environ.get("BPC_BIN") or "bpc")
    if bpc is None:
        run.gap("bpc", "bpc is not installed (not on PATH, or BPC_BIN is not an executable file), so no dossier can be "
                       "built", GET_BPC)
        return None
    if "--fingerprint" not in call(bpc, "dossier", "build", "--help")[1]:
        run.gap("bpc", "this bpc is too old for the build dossier (`bpc dossier build` has no --fingerprint)", GET_BPC)
        return None
    if not run.proof:
        return None
    out_root = run.root / OUT_ROOT
    if out_root.is_symlink():
        raise Usage(f"{OUT_ROOT} is a symbolic link")
    out_root.mkdir(exist_ok=True)
    (out_root / ".gitignore").write_text("*\n", encoding="utf-8")
    with tempfile.TemporaryDirectory(prefix=".draft-", dir=out_root) as tmp:
        draft = Path(tmp) / "dossier"
        rc, out = call(bpc, "dossier", "build", "--path", str(run.root), "--out", str(draft), "--commit", run.commit,
                       *(["--fingerprint", run.fingerprint] if run.fingerprint else []),
                       *(["--key", keys[0]] if keys else ["--unsigned"]), *run.args)
        if rc != 0:
            run.gap("bpc", f"bpc dossier build refused: {' '.join(out.split())[:600]}")
            return None
        rc, out = call(bpc, "dossier", "verify", str(draft), *([f"--anchor={keys[1]}"] if keys else ["--unsigned"]))
        if rc != (0 if keys else 3):  # 3: consistent, but unsigned
            run.gap("verification", f"the dossier did not verify and was not kept: {' '.join(out.split())[:600]}")
            return None
        n = 1
        while os.path.lexists(out_root / f"{run.name}-{n}"):
            n += 1
        return draft.rename(out_root / f"{run.name}-{n}")


def execute(root: Path, by_hand: list[str], work: Path) -> dict[str, Any]:
    keys = signing(root)
    run = Run(root, work)
    result: dict[str, Any] = {"status": "not_built", "headline": "NO DOSSIER", "dossier": None, "signed": False,
                              "gaps": run.gaps}
    folder = None
    try:
        try:
            state = parsed(read(root / "conductor-state.json", root))
        except Unreadable as exc:
            raise Stop(f"conductor-state.json {exc}: this is not a Conductor project, or its run left no state") from None
        gate = run.find_release(state)
        run.fingerprint = run.released_fingerprint()
        run.check_tracker()
        run.collect_tests(by_hand)
        run.collect_scans(gate)
        run.collect_checks()
        run.collect_design()
        if not run.proof:
            run.gap("test_results", "no result per test was recorded for this commit, so no requirement can be proven",
                    f"{RECORD} design --green, or a JUnit XML file from the test runner with --run FILE")
        if keys is None:
            run.gap("signature", "no signing key is set up, so the dossier is UNSIGNED and does not show who made it",
                    "bpc dossier keygen <file outside the project>, then set BPC_DOSSIER_KEY to that file and "
                    "BPC_DOSSIER_PUBLIC_KEY to the public key it prints")
        folder = build(run, keys)
    except Stop as exc:
        run.gap("release_evidence", f"{exc}; nothing was built")
    result["commit"] = run.commit
    if folder:
        model = json.loads((folder / "dossier.json").read_text(encoding="utf-8"))
        words = {"failing": "failing: a test for it failed", "no_passing_run": "not proven: no passing test was recorded"}
        for r in model["requirements"]:
            if r["verdict"] != "proven":
                run.gap("requirement", f"{r['id']} {words[r['verdict']]}")
        for c in model.get("checks", []):
            if c["verdict"] != "passed":
                run.gap("check", f"{c['check']} did not pass")
        for scan in model["scans"]:
            if scan["completed"] is not True:
                run.gap("scan", f"{Path(scan['path']).name}: the report does not show a scan that ran cleanly")
        for note in model["notes"]:
            run.gap("note", note)
        s = model["summary"]
        result.update(status="built", signed=keys is not None, dossier=folder.relative_to(root).as_posix(),
                      headline=("" if keys else "UNSIGNED: ") + f"{s['proven']} of {s['requirements']} requirements proven")
        folder.with_name(folder.name + ".gaps.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def render(result: dict[str, Any]) -> str:
    lines = [result["headline"]]
    if result["dossier"]:
        lines.append(f"Dossier: {result['dossier']}/dossier.md, checked by bpc, commit {result['commit'][:12]}")
    lines.append(f"Missing ({len(result['gaps'])}):" if result["gaps"] else "Nothing is missing.")
    seen = Counter()
    for g in result["gaps"]:
        seen[g["item"]] += 1
        if seen[g["item"]] <= 10:
            lines.append(f"  - {g['item']}: {g['detail']}" + (f". Do: {g['fix']}" if g.get("fix") else ""))
    lines += [f"  - {item}: {n - 10} more; --format json lists all" for item, n in seen.items() if n > 10]
    return "\n".join(lines) + "\n"


def main() -> int:
    ap = argparse.ArgumentParser(description="Build and check the proof dossier of a finished run, and name every gap.")
    ap.add_argument("--project", default=".", help="the built project's directory (default: here)")
    ap.add_argument("--run", action="append", default=[], metavar="JUNIT",
                    help="a JUnit XML file the run did not record itself (repeatable; listed as given by hand)")
    ap.add_argument("--format", choices=("text", "json"), default="text")
    args = ap.parse_args()
    root = Path(args.project).resolve()
    try:
        if not root.is_dir():
            raise Usage(f"{args.project} is not a directory")
        with tempfile.TemporaryDirectory(prefix="build-dossier.") as work:
            result = execute(root, args.run, Path(work))
    except Usage as exc:
        print(f"build-dossier: {exc}", file=sys.stderr)
        return 2
    sys.stdout.write(json.dumps(result, indent=2) + "\n" if args.format == "json" else render(result))
    return 3 if result["status"] != "built" else 1 if result["gaps"] else 0


if __name__ == "__main__":
    sys.exit(main())
