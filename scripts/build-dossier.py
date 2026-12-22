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
without its output (the record holds its SHA-256), and the gate's result is reduced to its verdicts.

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
from pathlib import Path
from typing import Any

OUT_ROOT = ".conductor-dossier"
RUNS = ".conductor/runs"
EVIDENCE_DIR = re.compile(r"\.conductor/rc/[A-Za-z0-9][A-Za-z0-9._-]{0,99}")
COMMIT = re.compile(r"[0-9a-f]{40}|[0-9a-f]{64}")
MAX_BYTES = 64 * 1024 * 1024
CATEGORIES = ("sast", "secrets", "dependencies")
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
    """A regular file under base, no symbolic link anywhere on the way."""
    rel = path.relative_to(base)
    for part in [base.joinpath(*rel.parts[:n]) for n in range(1, len(rel.parts) + 1)]:
        if part.is_symlink():
            raise Unreadable("is or sits under a symbolic link")
    if not path.is_file():
        raise Unreadable("is missing")
    if path.stat().st_size > MAX_BYTES:
        raise Unreadable(f"is over {MAX_BYTES // 1024 // 1024} MiB")
    try:
        return path.read_bytes()
    except OSError as exc:
        raise Unreadable(f"cannot be read ({exc.strerror})") from None


def read_json(path: Path, base: Path) -> dict[str, Any]:
    try:
        data = json.loads(read(path, base).decode("utf-8"))
    except (ValueError, RecursionError):
        raise Unreadable("is not valid JSON") from None
    if not isinstance(data, dict):
        raise Unreadable("is not a JSON object")
    return data


def sha(raw: bytes) -> str:
    return hashlib.sha256(raw).hexdigest()


def as_dict(value: Any) -> dict[str, Any]:
    return value if isinstance(value, dict) else {}


def reduced_junit(raw: bytes) -> bytes | None:
    """The file's test names and outcomes and nothing a test printed; None when it is not a JUnit file."""
    try:
        text = raw.decode("utf-8-sig")  # parsed as text, so no declared encoding can hide a DOCTYPE from this check
        if re.search(r"<!\s*(DOCTYPE|ENTITY)", text, re.IGNORECASE):
            raise Unreadable("has a DOCTYPE or an ENTITY declaration")
        root = ET.fromstring(text)
    except (UnicodeDecodeError, ET.ParseError):
        raise Unreadable("is not well-formed XML in UTF-8") from None
    if root.tag not in ("testsuites", "testsuite"):
        return None
    if not any(True for _ in root.iter("testcase")):
        raise Unreadable("holds no test")
    first = root if root.tag == "testsuite" else root.find("testsuite")
    out = ET.Element("testsuites")
    suite = ET.SubElement(out, "testsuite", {k: v for k, v in (first.attrib if first is not None else {}).items()
                                             if k == "timestamp"})
    for case in root.iter("testcase"):
        kept = ET.SubElement(suite, "testcase", {k: case.get(k) or "" for k in ("classname", "name")})
        for child in case:
            if child.tag in ("error", "failure", "skipped"):
                ET.SubElement(kept, child.tag)
    return ET.tostring(out, encoding="utf-8", xml_declaration=True)


class Run:
    def __init__(self, root: Path, work: Path):
        self.root, self.work = root, work
        self.gaps: list[dict[str, str]] = []
        self.args: list[str] = []
        self.proof = False  # something that shows a test's outcome
        self.commit: str | None = None
        self.name = ""
        self.release: Path | None = None
        self.listed: dict[str, str] | None = None  # the tagged release's manifest
        self.fingerprint: str | None = None

    def gap(self, item: str, detail: str, fix: str | None = None) -> None:
        self.gaps.append({"item": item, "detail": detail, **({"fix": fix} if fix else {})})

    def git(self, *args: str) -> bytes | None:
        try:
            r = subprocess.run(["git", "-c", "core.fsmonitor=false", *args], cwd=self.root, capture_output=True, timeout=120,
                               env={**os.environ, "GIT_NO_REPLACE_OBJECTS": "1"})
        except (OSError, subprocess.TimeoutExpired):
            return None
        return r.stdout if r.returncode == 0 else None

    def add(self, flag: str, name: str, raw: bytes) -> None:
        path = self.work / f"{len(self.args):04d}" / re.sub(r"[^A-Za-z0-9._-]", "_", name)
        path.parent.mkdir()
        path.write_bytes(raw)
        self.args += [flag, str(path)]

    # ---------- the release ----------

    def find_release(self, state: dict[str, Any]) -> dict[str, Any]:
        """The gate's result; sets the commit everything else is held to."""
        rc = as_dict(state.get("release_candidate"))
        where = rc.get("evidence_dir")
        gate: dict[str, Any] = {}
        why = "the run recorded no release gate result"
        if isinstance(where, str) and EVIDENCE_DIR.fullmatch(where):
            self.release = self.root / where
            try:
                gate = read_json(self.release / "gate-result.json", self.root)
            except Unreadable as exc:
                why, self.release = f"{where}/gate-result.json {exc}", None
        commit = gate.get("commit")
        if self.release and not (isinstance(commit, str) and COMMIT.fullmatch(commit)
                                 and self.git("cat-file", "-e", commit + "^{commit}") is not None):
            why, self.release, gate = "the release gate's result names no commit of this repository", None, {}
        if self.release is None:
            head = (self.git("rev-parse", "--verify", "HEAD^{commit}") or b"").decode().strip()
            if not head:
                raise Stop("the project has no commit, so nothing can be tied to a release")
            self.commit, self.name = head, head[:12]
            self.gap("release", f"{why}; this dossier is of the current commit {head[:12]}, which is not a release", "/conduct rc")
            return {}
        self.commit, self.name = commit, self.release.name
        if rc.get("commit") != commit:
            raise Stop(f"conductor-state.json's release candidate is of another commit than {where}/gate-result.json")
        missing = [str(as_dict(m).get("item"))[:60] for m in gate.get("missing") or []]
        if gate.get("status") == "tagged":
            self.check_manifest(gate)
        else:
            self.gap("release", f"the release gate refused {self.name}; missing: {', '.join(missing) or 'not stated'}. Its "
                                "evidence is used as found: only a tag pins it", "/conduct rc")
        summary = {"status": gate.get("status"), "candidate_tag": gate.get("candidate_tag"), "commit": commit,
                   "version": gate.get("version"), "finished_at": gate.get("finished_at"), "missing": missing,
                   "tests": [{k: as_dict(t).get(k) for k in ("suite", "counts", "coverage_percent")}
                             for t in as_dict(gate.get("checks")).get("tests") or []],
                   "scans": as_dict(as_dict(gate.get("checks")).get("scans")).get("covered")}
        self.add("--attach", "release-gate.json", (json.dumps(summary, indent=2, sort_keys=True) + "\n").encode())
        return gate

    def check_manifest(self, gate: dict[str, Any]) -> None:
        assert self.release is not None
        tag = str(gate.get("tag"))
        ref = f"refs/tags/{tag}"
        on = (self.git("rev-parse", "--verify", f"{ref}^{{commit}}") or b"").decode().strip()
        if on != self.commit:
            raise Stop(f"the tag {tag} is not on the commit the release gate tagged")
        try:
            raw = read(self.release / "rc-manifest.json", self.root)
            files = json.loads(raw)["files"]
            self.listed = {f["path"]: f["sha256"] for f in files}
        except (Unreadable, ValueError, KeyError, TypeError):
            raise Stop("the tagged release's rc-manifest.json is missing or cannot be read") from None
        if sha(raw) not in (self.git("cat-file", "tag", ref) or b"").decode("utf-8", "replace"):
            raise Stop("rc-manifest.json changed after the release was tagged")
        self.add("--attach", "rc-manifest.json", raw)

    def evidence(self, path: Path) -> bytes:
        """One file of the release gate's evidence, held to the tag's manifest when there is one."""
        raw = read(path, self.root)
        if self.listed is not None:
            rel = path.relative_to(self.root).as_posix()
            if rel not in self.listed:
                raise Unreadable("is not in the tagged release's manifest")
            if self.listed[rel] != sha(raw):
                raise Stop(f"{rel} changed after the release was tagged")
        return raw

    def collect_tests(self, by_hand: list[str]) -> None:
        for path in sorted(self.release.rglob("*.xml")) if self.release else ():
            rel = path.relative_to(self.root).as_posix()
            try:
                junit = reduced_junit(self.evidence(path))
            except Unreadable as exc:
                self.gap("test_results", f"{rel} {exc}; left out")
                continue
            if junit is not None:  # otherwise another report, such as coverage
                self.add("--run", path.name, junit)
                self.proof = True
        for given in by_hand:
            path = Path(given).absolute()
            try:
                junit = reduced_junit(read(path, path.parent))
            except Unreadable as exc:
                raise Usage(f"--run {given} {exc}") from None
            if junit is None:
                raise Usage(f"--run {given} is not a JUnit XML file")
            self.add("--run", path.name, junit)
            self.proof = True
            self.gap("test_results", f"{path.name} was given by hand; nothing ties it to commit {str(self.commit)[:12]}")

    def collect_scans(self, gate: dict[str, Any]) -> None:
        scans = as_dict(as_dict(gate.get("checks")).get("scans"))
        for cat in CATEGORIES:
            source = as_dict(scans.get("covered")).get(cat)
            report = as_dict(as_dict(scans.get("local")).get(str(source))).get("report")
            if source == "codehardener":
                self.gap("scan", f"{cat}: Code Hardener covered it, but its report can quote code and secrets, so it is "
                                 "not copied into the dossier")
            elif not (self.release and isinstance(report, str) and
                      re.fullmatch(re.escape(self.release.relative_to(self.root).as_posix()) + r"/scans/[A-Za-z0-9._-]+", report)):
                self.gap("scan", f"{cat}: no scan of the release was recorded", "/conduct rc")
            else:
                try:
                    self.add("--scan", Path(report).name, self.evidence(self.root / report))
                except Unreadable as exc:
                    self.gap("scan", f"{cat}: {report} {exc}", "/conduct rc")

    # ---------- recorded runs ----------

    def released_fingerprint(self) -> str | None:
        """The released commit's code fingerprint, with the kernel recorder's own exclusions."""
        script = Path(os.environ.get("CONDUCTOR_KERNEL_ROOT") or "/nonexistent") / "scripts" / "record-run.py"
        tree = self.git("ls-tree", "-r", "-z", str(self.commit), "--", ".")
        if tree is None or not script.is_file():
            return None
        sys.dont_write_bytecode = True
        try:
            spec = importlib.util.spec_from_file_location("record_run", script)
            kernel = importlib.util.module_from_spec(spec)
            spec.loader.exec_module(kernel)
            entries = {}
            for item in filter(None, tree.split(b"\0")):
                meta, _, path = item.partition(b"\t")
                name = path.decode("utf-8", "surrogateescape")
                if not kernel._excluded(name):
                    mode, _, oid = meta.decode().split(" ")
                    entries[name] = f"{mode} {oid}"
        except Exception:  # a kernel that cannot be used: the runs cannot be tied, which the caller reports
            return None
        text = "tree\n" + "\n".join(f"{k}\0{v}" for k, v in sorted(entries.items()))
        return "sha256:" + sha(text.encode("utf-8", "surrogateescape"))

    def untied(self, record: dict[str, Any]) -> str | None:
        """Why a recorded run does not count for the release, or None."""
        if self.fingerprint is None:
            return "cannot be tied to the release: CONDUCTOR_KERNEL_ROOT does not name a usable conductor-kernel"
        if as_dict(record.get("code")).get("fingerprint") != self.fingerprint:
            return "ran on code that is not the released code"
        name = record.get("output_file")
        try:
            if not (isinstance(name, str) and re.fullmatch(r"[A-Za-z0-9][A-Za-z0-9._-]{0,99}", name)
                    and sha(read(self.root / RUNS / name, self.root)) == record.get("output_sha256")):
                return "has an output that is not the one it recorded"
        except Unreadable as exc:
            return f"has an output that {exc}"
        return None

    def collect_checks(self) -> None:
        folder = self.root / RUNS
        usable = set()
        for path in sorted(folder.glob("*.json")) if folder.is_dir() else ():
            if path.name in ("gate-status.json", "design-red.json", "design-green.json"):
                continue
            again = f"{RECORD} record --project . --check {path.stem}"
            try:
                raw = read(path, self.root)
                record = read_json(path, self.root)
            except Unreadable as exc:
                self.gap("check", f"{path.name} {exc}; left out", again)
                continue
            why = "is a hook's run, which needs its output" if record.get("kind") == "hook" else self.untied(record)
            if why:
                self.gap("check", f"{path.stem} {why}; left out", again)
                usable.add(path.stem)  # named already
                continue
            self.add("--check-record", path.name, raw)
            usable.add(path.stem)
        declared = self.git("show", f"{self.commit}:./.conductor/checks.json")
        try:
            names = sorted(as_dict(json.loads(declared)["checks"])) if declared else []
        except (ValueError, KeyError, TypeError):
            names = []
            self.gap("check", ".conductor/checks.json in the released commit cannot be read")
        for name in names:
            if name not in usable:
                self.gap("check", f"{name} is declared but has no recorded run", f"{RECORD} record --project . --check {name}")

    def collect_design(self) -> None:
        folder = self.root / RUNS
        runs: dict[str, dict[str, Any]] = {}
        again = f"{RECORD} design --green"
        for kind in ("red", "green"):
            path = folder / f"design-{kind}.json"
            if not os.path.lexists(path):
                continue
            try:
                raw, data = read(path, self.root), read_json(path, self.root)
            except Unreadable as exc:
                self.gap("design_rule", f"{path.name} {exc}; left out", again)
                continue
            rules = {str(k): as_dict(v) for k, v in as_dict(data.get("rules")).items()}
            runs[kind] = rules
            if kind == "green":
                whys = {r: why for r, v in rules.items() if (why := self.untied(v))}
                if data.get("code_changed_during_run") is not False:
                    whys = whys or {"the whole run": "changed the code while it ran"}
                if whys:
                    rule, why = next(iter(sorted(whys.items())))
                    self.gap("design_rule", f"the green run is left out: {rule} {why}", again)
                    continue
                self.proof = self.proof or bool(rules)
                for rule, v in sorted(rules.items()):
                    if v.get("result") != "passed":
                        self.gap("design_rule", f"{rule}: its test did not pass ({str(v.get('result'))[:20]})", again)
                    elif v.get("test_changed_after_red"):
                        self.gap("design_rule", f"{rule}: its test changed after the red run; a person must look at it")
            self.add("--design", path.name, raw)
        for rule in sorted(set(runs.get("red", {})) - set(runs.get("green", {}))):
            self.gap("design_rule", f"{rule} has a red run and no green run", again)

    def check_tracker(self) -> None:
        """The requirements the dossier lists must still be the ones that were released."""
        def ids(raw: bytes) -> dict[str, Any]:
            data = json.loads(raw)
            reqs = data["requirements"] if isinstance(data, dict) else data
            return {str(r["id"]): r.get("description") for r in reqs if isinstance(r, dict) and r.get("id")}
        released = self.git("show", f"{self.commit}:./BRD-tracker.json")
        if released is None:
            self.gap("requirements", "BRD-tracker.json is not in the released commit, so the list may have changed since")
            return
        try:
            then, now = ids(released), ids(read(self.root / "BRD-tracker.json", self.root))
        except (Unreadable, ValueError, KeyError, TypeError):
            self.gap("requirements", "BRD-tracker.json cannot be compared with the released commit's")
            return
        changed = sorted(i for i in then.keys() | now.keys() if i not in then or i not in now or then[i] != now[i])
        if changed:
            self.gap("requirements", f"added, removed or reworded since the released commit: {', '.join(changed)}")


# ---------- bpc ----------

def find_bpc(run: Run) -> str | None:
    given = os.environ.get("BPC_BIN")
    exe = shutil.which(given or "bpc")
    if exe is None:
        run.gap("bpc", f"bpc is not installed ({'BPC_BIN is not an executable file' if given else 'it is not on PATH'}), so "
                       "no dossier can be built", GET_BPC)
        return None
    rc, out = call([exe, "dossier", "build", "--help"])
    if rc != 0 or "--check-record" not in out or "--unsigned" not in out:
        run.gap("bpc", "this bpc is too old for the build dossier (`bpc dossier build` lacks --unsigned or --check-record)", GET_BPC)
        return None
    return exe


def call(argv: list[str]) -> tuple[int | None, str]:
    try:
        r = subprocess.run(argv, capture_output=True, text=True, errors="replace", timeout=900)
    except (OSError, subprocess.TimeoutExpired) as exc:
        return None, type(exc).__name__
    return r.returncode, r.stdout if r.returncode == 0 or r.stdout.strip() else r.stderr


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


def build(run: Run, bpc: str, keys: tuple[str, str] | None) -> tuple[Path, dict[str, Any]] | None:
    """The dossier's folder and model, put in place only after bpc verified it."""
    out_root = run.root / OUT_ROOT
    if out_root.is_symlink():
        raise Usage(f"{OUT_ROOT} is a symbolic link")
    out_root.mkdir(exist_ok=True)
    (out_root / ".gitignore").write_text("*\n", encoding="utf-8")
    draft = out_root / f".draft-{os.getpid()}"
    try:
        rc, out = call([bpc, "dossier", "build", "--path", str(run.root), "--out", str(draft), "--commit", str(run.commit),
                        *(["--key", keys[0]] if keys else ["--unsigned"]), *run.args])
        if rc != 0:
            run.gap("bpc", f"bpc dossier build refused: {' '.join(out.split())[:600]}")
            return None
        rc, out = call([bpc, "dossier", "verify", str(draft), "--json", *(["--anchor=" + keys[1]] if keys else ["--unsigned"])])
        try:
            verdict = json.loads(out)
        except ValueError:
            verdict = {}
        if rc != 0 or verdict.get("ok") is not True:
            errors = [f"{e.get('code')}: {e.get('message')}" for e in verdict.get("errors") or []]
            run.gap("verification", f"the dossier did not verify and was not kept: {'; '.join(errors)[:600] or out[:300]}")
            return None
        n = 1
        while os.path.lexists(out_root / f"{run.name}-{n}"):
            n += 1
        final = out_root / f"{run.name}-{n}"
        draft.rename(final)
        return final, json.loads((final / "dossier.json").read_text(encoding="utf-8"))
    finally:
        shutil.rmtree(draft, ignore_errors=True)  # only ever the draft this call made


def execute(root: Path, by_hand: list[str], work: Path) -> dict[str, Any]:
    keys = signing(root)
    run = Run(root, work)
    result: dict[str, Any] = {"status": "not_built", "headline": "NO DOSSIER", "dossier": None, "signed": False}
    made = None
    try:
        try:
            state = read_json(root / "conductor-state.json", root)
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
        bpc = find_bpc(run)
        if keys is None:
            run.gap("signature", "no signing key is set up, so the dossier is UNSIGNED and does not show who made it",
                    "bpc dossier keygen <file outside the project>, then set BPC_DOSSIER_KEY to that file and "
                    "BPC_DOSSIER_PUBLIC_KEY to the public key it prints")
        if bpc and run.proof:
            made = build(run, bpc, keys)
    except Stop as exc:
        run.gap("release_evidence", f"{exc}; nothing was built")
    if made:
        folder, model = made
        s = model["summary"]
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
        result.update(status="built", signed=keys is not None, dossier=folder.relative_to(root).as_posix(),
                      headline=("" if keys else "UNSIGNED: ") + f"{s['proven']} of {s['requirements']} requirements proven")
    result.update(commit=run.commit, gaps=run.gaps)
    if made:
        made[0].with_name(made[0].name + ".gaps.json").write_text(json.dumps(result, indent=2) + "\n", encoding="utf-8")
    return result


def render(result: dict[str, Any]) -> str:
    lines = [result["headline"]]
    if result["dossier"]:
        lines.append(f"Dossier: {result['dossier']}/dossier.md, checked by bpc, commit {result['commit'][:12]}")
    lines.append(f"Missing ({len(result['gaps'])}):" if result["gaps"] else "Nothing is missing.")
    shown: dict[str, int] = {}
    for g in result["gaps"]:
        shown[g["item"]] = shown.get(g["item"], 0) + 1
        if shown[g["item"]] <= 10:
            lines.append(f"  - {g['item']}: {g['detail']}" + (f". Do: {g['fix']}" if g.get("fix") else ""))
    lines += [f"  - {item}: {n - 10} more, in {result['dossier'] or 'the --format json output'}"
              f"{'.gaps.json' if result['dossier'] else ''}" for item, n in shown.items() if n > 10]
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
