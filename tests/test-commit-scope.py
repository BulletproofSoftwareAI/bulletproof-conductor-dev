#!/usr/bin/env python3
"""The conductor commits only its own files: no instruction adds or commits everything, and the commands of the hardening
loop and of the project setup, run as they are written, leave the operator's files alone."""
import os
import re
import subprocess
import sys
import tempfile
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
GIT = r"\bgit(?:\s+(?:-C\s+\S+|-c\s+\S+|--[\w-]+(?:=\S+)?))*\s+"
BROAD = re.compile(GIT + r"(?:add\s+(?:\S+\s+)*?(?:-A|--all|-u|--update|\.|:/)(?=[\s`\"';&|)]|$)|commit\s+(?:[^\n`|;&]*?\s)?(?:-[b-zB-Z]*a[a-zA-Z]*|--all)(?=[\s`\"';&|)]|$))")
# Sentences that forbid it, each in the file that has it.
FORBIDS = {("workflows/hardening-loop.js", 'do NOT use "git add -A" or "git add ."')}
passed = failed = 0


def rec(what: str, ok: bool, detail: object = "") -> None:
    global passed, failed
    passed, failed = passed + bool(ok), failed + (not ok)
    print(f"PASS: {what}" if ok else f"FAIL: {what}: {str(detail)[:900]}")


def broad(text: str, name: str = "") -> list[str]:
    for file, sentence in FORBIDS:
        if file == name:
            text = text.replace(sentence, "")
    return [line.strip()[:160] for line in text.split("\n") if BROAD.search(line)]


for line in ("git add -A", "git add -A && git commit -m x", "git add --all", "`git add .`", "git -C /r add -A", "git add -v .", "git add -u", "git commit -am x", "git commit -a -m x",
             "git commit --all -m x", "git -C /r commit -qam x", "git commit -m x -a"):
    rec(f"the search finds: {line}", bool(broad(line)))
for line in ("git add src/a.py", "git add docs/api/", "git add .gitignore", "git commit -m 'add a thing'", "git commit --amend", "git commit --only --pathspec-from-file=x -m y", "git add -- a.b"):
    rec(f"the search leaves alone: {line}", not broad(line), broad(line))
for folder in ("commands", "agents", "workflows", "scripts", "skills", "hooks"):
    found = []
    for path in sorted((ROOT / folder).rglob("*")) if (ROOT / folder).is_dir() else ():
        if path.is_file() and path.suffix in (".md", ".js", ".mjs", ".py", ".sh", ".json", ".yaml", ".yml"):
            name = path.relative_to(ROOT).as_posix()
            found += [f"{name}: {line}" for line in broad(path.read_text(encoding="utf-8", errors="replace"), name)]
    rec(f"{folder}: no instruction adds or commits everything", not found, found)
for name, sentence in sorted(FORBIDS):
    rec(f"{name}: still forbids it: {sentence}", sentence in (ROOT / name).read_text(encoding="utf-8"))

with tempfile.TemporaryDirectory() as tmp:
    env = {k: v for k, v in os.environ.items() if not k.startswith("GIT_")} | {"GIT_CONFIG_NOSYSTEM": "1", "GIT_CONFIG_GLOBAL": os.devnull, **{
        f"GIT_{role}_{part}": value for role in ("AUTHOR", "COMMITTER") for part, value in (("NAME", "t"), ("EMAIL", "t@example.com"))}}

    def git(repo: Path, *args: str) -> str:
        return subprocess.run(["git", "-C", str(repo), *args], check=True, capture_output=True, text=True, env=env).stdout

    for what, name, begin, first in (("the hardening loop", "commands/conduct.md", "6. **Git checkpoint**", False), ("the project setup", "agents/conductor-project-setup.md", "2. **Commit", True)):
        text = (ROOT / name).read_text(encoding="utf-8")
        part = text.split(begin, 1)[1]
        command = part.split("```bash\n", 1)[1].split("```", 1)[0]
        repo = Path(tmp) / what.replace(" ", "-")
        repo.mkdir()
        git(repo, "init", "-q", "-b", "main")
        for file in ("own[1].py", "new file.py", "own1.py", "staged.py", "private.txt", "edited.py"):
            (repo / file).write_text(f"{file}\n")
        if not first:
            git(repo, "--literal-pathspecs", "add", "own[1].py", "own1.py", "edited.py")
            git(repo, "commit", "-qm", "base")
            for file in ("own[1].py", "own1.py", "edited.py"):
                (repo / file).write_text(f"{file} changed\n")
        git(repo, "add", "staged.py")
        run = lambda: subprocess.run(["bash", "-c", command.replace("FILE_LIST", str(files)).replace("HOST_PATH", str(repo))], cwd=repo / "sub",
                                     env={**env, "CLAUDE_PLUGIN_ROOT": str(ROOT)}, capture_output=True, text=True)
        files = Path(tmp) / "list"
        name_of, where = ("<path from the repository root>", "") if first else ("<hostFile>", f"{repo}/")
        form = part.split("one line per file", 1)[1].split("`", 2)[1]  # as the step writes it
        rec(f"{what}: the step names the form of a line", form.count(name_of) == 1, form)
        files.write_text("".join(form.replace(name_of, where + file) + "\n" for file in ("own[1].py", "new file.py")))
        (repo / "sub").mkdir()
        if not first:  # its script compares with what it noted before the fix agents
            for file in ("own[1].py", "new file.py"):
                (repo / file).rename(repo / f".git/{file}")
            git(repo, "--literal-pathspecs", "checkout", "-q", "--", "own[1].py")
            noted = subprocess.run([sys.executable, str(ROOT / "scripts/hardening-checkpoint.py"), str(repo), "--before"], env=env, capture_output=True, text=True)
            rec(f"{what}: its script notes what was changed before", noted.returncode == 0, noted)
            for file in ("own[1].py", "new file.py"):
                (repo / f".git/{file}").rename(repo / file)
        done = run()
        held = sorted(git(repo, "show", "--name-only", "--format=", "HEAD").split("\n")[:-1]) if done.returncode == 0 else None
        left = git(repo, "status", "--porcelain")
        rec(f"{what}: its commit has the listed files and nothing else, not even what is staged",
            held == ["new file.py", "own[1].py"] and "A  staged.py" in left and "?? private.txt" in left and "own1.py" in left and "edited.py" in left, (done, held, left))
        head = git(repo, "rev-parse", "HEAD") if held else ""
        files.write_text("")
        done = run()
        rec(f"{what}: with an empty list it commits nothing", bool(head) and done.returncode != 0 and git(repo, "rev-parse", "HEAD") == head, done)
        said = part.split("\n7. **", 1)[0] if not first else part.split("\n3. **", 1)[0]
        rec(f"{what}: the operator's other files are named and left alone", "name every other" in said and "leave them as they are" in said, said[:500])
        rec(f"{what}: files, never a folder, and no name with a control character", ("Files, never a folder" in said and "control character" in said) if first else "a name with a line break" in said, said[:900])
        rec(f"{what}: naming them is no question, so an unattended run does not wait", "no question: go on at once" in said, said[:500])
conduct = (ROOT / "commands/conduct.md").read_text(encoding="utf-8")
rec("the interactive loop tells its fix agents not to commit", "Do not stage or commit anything: the loop does that." in conduct.split("5. **Group findings by file**", 1)[1].split("6. **Git checkpoint**", 1)[0])
setup = (ROOT / "agents/conductor-project-setup.md").read_text(encoding="utf-8").split("2. **Commit", 1)[1].split("\n3. **", 1)[0]
rec("the project setup leaves out a state file that names no run", "Leave out `conductor-state.json` while it names no run" in setup, setup[:900])
print(f"{passed} passed, {failed} failed")
sys.exit(1 if failed else 0)
