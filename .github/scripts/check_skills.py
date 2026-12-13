#!/usr/bin/env python3
"""Free checks for every skill in this repo. Run from the repo root:

    pip install skills-ref==0.1.1 PyYAML==6.0.4
    python .github/scripts/check_skills.py

1. <skill>/SKILL.md frontmatter is strict YAML (no duplicate keys); name equals the
   folder name; description is a string of at most 1024 characters with no < or >.
2. Every key is an Agent Skills spec key or a known Claude Code key, so a typo fails.
3. A temp copy with only the Claude Code-only keys removed passes `agentskills validate`.
4. With .claude-plugin/marketplace.json: `claude plugin validate --strict` passes with
   no README advice, every skill has an entry, every entry's folder has a SKILL.md, the
   bundle depends on all entries, and all entries share one version.
5. No leftovers from the project konmari was first written for, and every relative
   link in a tracked Markdown file points at a file that exists.
6. Skills listed in USER_INVOKED keep `disable-model-invocation: true`; no other skill has it.
7. Eval case files (<skill>/evals/**/case.yaml, and the frontmatter of prompt.md and
   graders/*.md) are strict YAML, and prompt.md uses only documented keys.
Exits 1 if any check fails.
"""
import difflib
import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
from pathlib import Path

import yaml

SPEC_KEYS = {"name", "description", "license", "compatibility", "metadata", "allowed-tools"}
# Claude Code-only keys (https://code.claude.com/docs/en/skills, Claude Code 2.1.346).
# The temp copy drops them before `agentskills validate`; the real files keep them.
CLAUDE_CODE_KEYS = {
    "when_to_use", "argument-hint", "arguments", "disable-model-invocation",
    "user-invocable", "disallowed-tools", "model", "effort", "context", "agent",
    "background", "paths", "hooks", "shell",
}
# Known keys this repo decided not to use.
NOT_ADOPTED = {
    "when_to_use": "keep trigger phrases in description; other agents ignore when_to_use",
    "context": "skills here run inline, not in a forked subagent",
}
INJECTION = re.compile(r"!`|^```!", re.M)  # dynamic context injection: a failing command aborts the skill
# Plugin component paths stay out of the root: every entry's source is "./".
RESERVED_ROOT = ["skills", "commands", "agents", "hooks", "output-styles", "workflows",
                 "themes", "monitors", "bin", ".mcp.json", ".lsp.json", ".claude-plugin/plugin.json"]
BUNDLE = "craft"
LEAK = re.compile(r"HARMONIZATION|[Hh]armoni[sz]|\bHorizon\b|horizon@|5913520|6296c4a|payment-icon|Typekit|[Gg]urmeo|trial[- ]fonts?")
LEAK_EXEMPT = {"LICENSE", ".github/scripts/check_skills.py"}
LEAK_SKIP_DIRS = {"konmari"}  # remove in the konmari reshape PR: the slim konmari must pass
USER_INVOKED = set()  # each reshape PR adds its skill: kintsugi (PR4), konmari (PR5), shokunin (PR6)
PROMPT_KEYS = {"schema_version", "name", "description", "tags", "plugins", "runs", "expected_outcome",
               "model", "max_turns", "timeout_seconds", "allowed_tools", "disallowed_tools",
               "append_system_prompt", "env"}
LINK = re.compile(r"\]\(([^)\s]+)\)")  # Markdown links; only relative ones are checked, offline

errors = []


def fail(where, msg):
    errors.append(f"{where}: {msg}")


class StrictLoader(yaml.SafeLoader):
    pass


def _mapping_no_duplicates(loader, node, deep=False):
    seen = set()
    for key_node, _ in node.value:
        key = loader.construct_object(key_node, deep=deep)
        if key in seen:
            raise yaml.constructor.ConstructorError(None, None, f"duplicate key '{key}'", key_node.start_mark)
        seen.add(key)
    return loader.construct_mapping(node, deep)


StrictLoader.add_constructor(yaml.resolver.BaseResolver.DEFAULT_MAPPING_TAG, _mapping_no_duplicates)


def split_frontmatter(text):
    lines = text.splitlines(keepends=True)
    if not lines or lines[0].strip() != "---":
        return None, None
    for i in range(1, len(lines)):
        if lines[i].strip() == "---":
            return lines[1:i], lines[i + 1:]
    return None, None


def drop_keys(fm_lines, keys):
    """Remove top-level keys (with their indented or list continuation lines), keep the rest verbatim."""
    out, skipping = [], False
    for line in fm_lines:
        top = re.match(r"([A-Za-z0-9_-]+)\s*:", line)
        if top:
            skipping = top.group(1) in keys
        if not skipping:
            out.append(line)
    return out


def check_skill(skill_dir, tmp):
    name = skill_dir.name
    where = f"{name}/SKILL.md"
    text = (skill_dir / "SKILL.md").read_text(encoding="utf-8")
    fm_lines, body = split_frontmatter(text)
    if fm_lines is None:
        return fail(where, "must start with a --- frontmatter block closed by ---")
    try:
        fm = yaml.load("".join(fm_lines), Loader=StrictLoader)
    except yaml.YAMLError as e:
        mark = getattr(e, "problem_mark", None)  # 0-based, counted from the line after ---
        at = f":{mark.line + 2}:{mark.column + 1}" if mark else ""
        return fail(where + at, f"frontmatter is not strict YAML: {getattr(e, 'problem', None) or e}")
    if not isinstance(fm, dict):
        return fail(where, "frontmatter must be a YAML mapping")
    if fm.get("name") != name:
        fail(where, f"name {fm.get('name')!r} must equal the folder name {name!r}")
    desc = fm.get("description")
    if not isinstance(desc, str) or not desc.strip():
        fail(where, "description must be a non-empty string")
    else:
        if len(desc) > 1024:
            fail(where, f"description is {len(desc)} characters (max 1024)")
        if "<" in desc or ">" in desc:
            fail(where, "description must not contain < or >")
    for key in fm:
        if key in NOT_ADOPTED:
            fail(where, f"'{key}' is not used in this repo: {NOT_ADOPTED[key]}")
        elif key not in SPEC_KEYS | CLAUDE_CODE_KEYS:
            hint = difflib.get_close_matches(str(key), sorted(SPEC_KEYS | CLAUDE_CODE_KEYS), n=1)
            fail(where, f"unknown key '{key}'" + (f" (did you mean '{hint[0]}'?)" if hint else ""))
    flag = fm.get("disable-model-invocation") is True
    if name in USER_INVOKED and not flag:
        fail(where, "must keep 'disable-model-invocation: true' (user-invoked skill)")
    if name not in USER_INVOKED and flag:
        fail(where, "has disable-model-invocation; add it to USER_INVOKED or drop the key")
    if INJECTION.search("".join(body)):
        fail(where, "dynamic context injection (!`cmd`) is not used here: a failing command aborts the skill")
    copy = tmp / name
    shutil.copytree(skill_dir, copy, ignore=shutil.ignore_patterns("results"))
    (copy / "SKILL.md").write_text(
        "---\n" + "".join(drop_keys(fm_lines, CLAUDE_CODE_KEYS)) + "---\n" + "".join(body), encoding="utf-8")
    run = subprocess.run(["agentskills", "validate", str(copy)], capture_output=True, text=True)
    if run.returncode != 0:
        output = run.stdout + run.stderr
        problems = [line.strip()[2:] for line in output.splitlines() if line.strip().startswith("- ")]
        for problem in problems or [output.strip()[-300:]]:
            fail(where, f"agentskills: {problem}")


def check_marketplace(root, skills):
    where = ".claude-plugin/marketplace.json"
    path = root / where
    if not path.exists():
        print(f"skip: no {where}")
        return
    if shutil.which("claude") is None:
        if os.environ.get("CI"):
            fail(where, "claude is not installed: npm install -g @anthropic-ai/claude-code")
        else:
            print("skip: claude plugin validate (claude is not installed)")
    else:
        run = subprocess.run(["claude", "plugin", "validate", "--strict", "--json", "."],
                             cwd=root, capture_output=True, text=True)
        try:
            report = json.loads(run.stdout)
        except json.JSONDecodeError:
            report = None
        if run.returncode != 0 or not report or not report.get("success"):
            fail(where, "claude plugin validate --strict failed:\n" + (run.stdout or run.stderr))
        for advice in (report or {}).get("advice") or []:
            fail("README.md", f"add an install line: {advice.get('installLine')}")
    entries = {e.get("name"): e for e in json.loads(path.read_text(encoding="utf-8")).get("plugins", [])}
    for name, entry in entries.items():  # plugin validate does not read these paths
        for rel in entry.get("skills") or []:
            if not (root / rel / "SKILL.md").is_file():
                fail(where, f'entry "{name}" lists {rel}, which has no SKILL.md')
    for skill in skills:
        if entries.get(skill, {}).get("skills") != [f"./{skill}"]:
            fail(where, f'needs an entry "{skill}" with "skills": ["./{skill}"]')
    bundle = entries.get(BUNDLE)
    if bundle is None:
        fail(where, f'needs the bundle entry "{BUNDLE}"')
    elif sorted(bundle.get("dependencies", [])) != sorted(n for n in entries if n != BUNDLE):
        fail(where, f'"{BUNDLE}" must depend on every other entry')
    versions = {e.get("version") for e in entries.values()}
    if len(versions) != 1 or None in versions:
        fail(where, f"all entries need the same version, found {sorted(map(str, versions))}")


def check_evals(root, skills):
    """Eval case files are YAML too: claude plugin eval rejects what a strict parser rejects."""
    for skill in skills:
        for path in sorted((root / skill / "evals").rglob("*")):
            if "results" in path.relative_to(root / skill / "evals").parts or not path.is_file():
                continue
            rel = path.relative_to(root)
            if path.name == "case.yaml":
                text = path.read_text(encoding="utf-8")
            elif path.suffix == ".md" and (path.name == "prompt.md" or path.parent.name == "graders"):
                fm_lines, _ = split_frontmatter(path.read_text(encoding="utf-8"))
                if fm_lines is None:
                    fail(str(rel), "must start with a --- frontmatter block closed by ---")
                    continue
                text = "".join(fm_lines)
            else:
                continue
            try:
                data = yaml.load(text, Loader=StrictLoader)
            except yaml.YAMLError as e:
                fail(str(rel), f"not strict YAML: {getattr(e, 'problem', None) or e}")
                continue
            if path.name == "prompt.md" and isinstance(data, dict):
                for key in sorted(set(data) - PROMPT_KEYS):
                    fail(str(rel), f"unknown prompt.md key '{key}'")


def tracked_files(root):
    try:
        out = subprocess.run(["git", "ls-files", "-z"], cwd=root, capture_output=True, check=True).stdout
        return [Path(p) for p in out.decode().split("\0") if p]
    except (OSError, subprocess.CalledProcessError):
        return [p.relative_to(root) for p in root.rglob("*") if p.is_file() and ".git" not in p.parts]


def check_files(root):
    """Leftovers from another project, and relative Markdown links that point nowhere."""
    for rel in tracked_files(root):
        try:
            lines = (root / rel).read_text(encoding="utf-8").splitlines()
        except (UnicodeDecodeError, OSError):
            continue
        scan_leaks = rel.as_posix() not in LEAK_EXEMPT and rel.parts[0] not in LEAK_SKIP_DIRS
        for n, line in enumerate(lines, 1):
            if scan_leaks and LEAK.search(line):
                fail(f"{rel}:{n}", f"leftover from another project: {line.strip()[:80]}")
            if rel.suffix == ".md" and "/evals/" not in f"/{rel.as_posix()}":
                for target in LINK.findall(line):
                    path = target.split("#")[0]
                    if path and not re.match(r"[a-z]+:|<", path) and not (root / rel.parent / path).exists():
                        fail(f"{rel}:{n}", f"broken link: {target}")


def main():
    root = Path.cwd()
    if shutil.which("agentskills") is None:
        sys.exit("agentskills not found: pip install skills-ref==0.1.1")
    skills = sorted(p.parent.name for p in root.glob("*/SKILL.md"))
    if not skills:
        sys.exit("no */SKILL.md found: run from the repo root")
    for reserved in RESERVED_ROOT:
        if (root / reserved).exists():
            fail(reserved, "remove it: every plugin entry has source ./, so it would load into all of them")
    with tempfile.TemporaryDirectory() as tmp:
        for skill in skills:
            check_skill(root / skill, Path(tmp))
    check_marketplace(root, skills)
    check_evals(root, skills)
    check_files(root)
    for e in errors:
        print(f"FAIL {e}")
    print(f"{len(skills)} skills checked ({', '.join(skills)}): {len(errors)} problem(s)")
    sys.exit(1 if errors else 0)


if __name__ == "__main__":
    main()
