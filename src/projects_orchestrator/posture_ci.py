"""What a repository's CI really runs: linter and type-checker invocations, found by parsing, not by word search.

``ci.lint-wired`` and ``rust.clippy`` ask whether CI RUNS a tool. A word search
answers a different question (is the name written somewhere): ``pip install
ruff``, ``ruff format --check``, ``mypy --version``, a comment, a step's display
name and a devDependency all contain the word. This module reads the workflow
files as YAML, takes the ``run`` commands of the steps that gate (a step or job
with ``continue-on-error`` does not, nor does ``cmd || true``, nor the left side
of a pipe), tokenises each command, and counts only a real checking invocation:

- ``eslint`` (not ``--version`` or ``--init``), ``tsc`` (not ``--version`` or ``--init``),
- ``ruff check`` (not ``ruff format``, not ``--exit-zero``), ``mypy`` with a target,
- ``golangci-lint run`` (or its GitHub action), ``cargo clippy``.

A command that calls a task runner is followed into the file that defines the
target it names: a ``justfile`` recipe (and its dependencies), a ``Makefile``
target, a ``package.json`` script, a shell script inside the repository. A tool
that appears only in a Makefile variable or a ``devDependencies`` entry is not
run. A runner this module cannot read (``tox``, ``pre-commit``, a reusable
workflow from another repository, an unparseable workflow) is reported in
``unresolved`` or ``problems``, which the judge turns into UNKNOWN, never PASS.

The strength of this check: it recognises the spellings above. A tool run in a
way it does not recognise is reported missing (FAIL, or UNKNOWN when a hidden
runner is present), never found.
"""

from __future__ import annotations

import json
import logging
import re
import shlex
from collections.abc import Iterator
from dataclasses import dataclass
from pathlib import Path
from typing import Any

import yaml

_log = logging.getLogger(__name__)

_MAX_DEPTH = 8
_RUNNER_PAIRS = {
    ("uv", "run"),
    ("poetry", "run"),
    ("pipenv", "run"),
    ("pdm", "run"),
    ("rye", "run"),
    ("pipx", "run"),
    ("pnpm", "exec"),
    ("pnpm", "dlx"),
    ("yarn", "exec"),
    ("yarn", "dlx"),
    ("npm", "exec"),
    ("bun", "x"),
}
_RUNNER_SOLO = {"uvx", "npx", "bunx", "time", "exec", "command", "nohup", "sudo"}
_VALUE_OPTIONS = {
    "--with",
    "--group",
    "--python",
    "-p",
    "--directory",
    "--project",
    "--extra",
    "--only-group",
    "--env-file",
    "--package",
    "-w",
    "--workspace",
    "--filter",
    "-F",
    "--prefix",
    "-C",
    "--cwd",
    "-c",
    "--call",
}
_KEYWORDS = {"if", "then", "else", "elif", "do", "while", "until", "!", "{", "}", "fi", "done"}
_OPAQUE = {"tox", "nox", "pre-commit", "mise", "task", "gradle", "hatch", "rake"}
_SHELLS = {"bash", "sh", "zsh", "dash"}
_JUSTFILES = ("justfile", "Justfile", ".justfile")
_MAKEFILES = ("Makefile", "makefile", "GNUmakefile")
_NPM_BUILTINS = {
    "install", "i", "ci", "add", "remove", "rm", "update", "up", "publish", "pack", "init",
    "audit", "outdated", "link", "unlink", "config", "cache", "prune", "dedupe", "rebuild",
    "exec", "dlx", "x", "run", "run-script", "test", "t", "start", "why", "list", "ls", "info",
}  # fmt: skip
_REDIRECT = re.compile(r"\d*[<>]+&?\s*[\w./-]*")


@dataclass(frozen=True)
class CiScan:
    """What CI runs.

    Attributes:
        tools: Names of the checking invocations found: ``eslint``, ``tsc``, ``ruff``, ``mypy``,
            ``golangci-lint``, ``cargo clippy``.
        commands: Every command reached, as tokens after any runner prefix (``cargo`` keeps ``clippy`` and its flags).
        rustflags: ``RUSTFLAGS`` values set anywhere in the workflows.
        unresolved: Runners or targets whose invocations could not be read.
        problems: Workflow files that could not be parsed.
        has_workflows: Whether any workflow file exists.
        reusable: Whether a workflow calls a reusable workflow of another repository.
    """

    tools: frozenset[str]
    commands: tuple[tuple[str, ...], ...]
    rustflags: tuple[str, ...]
    unresolved: tuple[str, ...]
    problems: tuple[str, ...]
    has_workflows: bool
    reusable: bool


def _read(path: Path) -> str | None:
    """File text, ``None`` when it cannot be read."""
    try:
        return path.read_text(encoding="utf-8", errors="replace")
    except OSError as exc:
        _log.debug("cannot read %s: %r", path, exc)
        return None


def _first_file(root: Path, names: tuple[str, ...]) -> str | None:
    """Text of the first of ``names`` that exists in ``root``."""
    for name in names:
        if (root / name).is_file():
            return _read(root / name)
    return None


def _joined_lines(text: str) -> list[str]:
    """Lines of ``text`` with backslash continuations joined."""
    return re.sub(r"\\\r?\n[ \t]*", " ", text).splitlines()


_HEREDOC = re.compile(r"<<-?\s*['\"]?([A-Za-z_]\w*)['\"]?")


def _open_quote(text: str) -> str:
    """The quote character still open at the end of ``text`` (``""`` when none); ``#`` comments are skipped."""
    quote = ""
    index = 0
    while index < len(text):
        char = text[index]
        if quote:
            if char == "\\" and quote == '"':
                index += 1
            elif char == quote:
                quote = ""
        elif char in {"'", '"'}:
            quote = char
        elif char == "#" and (index == 0 or text[index - 1].isspace()):
            index = text.find("\n", index) - 1 if "\n" in text[index:] else len(text)
        index += 1
    return quote


def _logical_lines(text: str) -> list[str]:
    """Commands of a shell block: continuations joined, a quoted string spanning lines kept whole, heredoc bodies dropped."""
    out: list[str] = []
    buffer = ""
    until = ""
    for raw in _joined_lines(text):
        if until:
            until = "" if raw.strip() == until else until
            continue
        buffer = f"{buffer}\n{raw}" if buffer else raw
        if _open_quote(buffer):
            continue
        out.append(buffer)
        heredoc = _HEREDOC.search(buffer)
        until = heredoc.group(1) if heredoc else ""
        buffer = ""
    if buffer:
        out.append(buffer)
    return out


def _tokens(line: str) -> list[tuple[list[str], str]] | None:
    """Split a shell line into ``(command tokens, operator that follows)``; ``None`` when it does not tokenise."""
    lexer = shlex.shlex(_REDIRECT.sub(" ", line), posix=True, punctuation_chars=True)
    lexer.whitespace_split = True
    lexer.commenters = "#"
    try:
        tokens = list(lexer)
    except ValueError:
        # expected: a line that does not tokenise is reported by the caller as unresolved, never skipped silently
        return None
    groups: list[tuple[list[str], str]] = []
    current: list[str] = []
    for token in tokens:
        if all(c in "();|&" for c in token):
            groups.append((current, token))
            current = []
        else:
            current.append(token)
    groups.append((current, ""))
    return groups


def _certain_failure(tokens: list[str]) -> bool:
    """Whether a command certainly ends the step in failure: ``false``, a bare ``exit``, ``exit $?`` or ``exit N`` with N not 0."""
    tokens = [t for t in tokens if t not in {"{", "}"}]
    if tokens[:1] == ["false"]:
        return True
    if tokens[:1] != ["exit"]:
        return False
    argument = tokens[1] if len(tokens) > 1 else ""
    return argument in {"", "$?"} or (argument.isdigit() and int(argument) != 0)


def _right_side_fails(groups: list[tuple[list[str], str]], start: int) -> bool:
    """Whether the right side of an ``||`` (a command, a ``( )`` or a ``{ }`` block) certainly fails the step."""
    index = start
    while index < len(groups) and not groups[index][0]:
        index += 1
    if index >= len(groups):
        return False
    if groups[index][0][:1] != ["{"]:
        return _certain_failure(groups[index][0])
    for tokens, _ in groups[index:]:
        if _certain_failure(tokens):
            return True
        if "}" in tokens:
            break
    return False


def _gating(groups: list[tuple[list[str], str]]) -> Iterator[list[str]]:
    """The commands of a line whose failure fails the line.

    Not a command before ``|`` (the pipeline's status is the right side's), not one after ``||`` (it
    only runs when the left failed), and not one before an ``||`` unless that right side certainly
    fails the step: ``cmd || echo ok`` and ``cmd || exit 0`` mask the failure, ``cmd || exit 1`` does not.
    """
    previous = ""
    for index, (tokens, operator) in enumerate(groups):
        masked = operator == "||" and not _right_side_fails(groups, index + 1)
        if tokens and previous != "||" and operator != "|" and not masked:
            yield tokens
        previous = operator


def _strip_options(tokens: list[str]) -> list[str]:
    """Drop leading options (and the values of the ones that take one)."""
    index = 0
    while index < len(tokens) and tokens[index].startswith("-") and tokens[index] != "--":
        index += 2 if tokens[index] in _VALUE_OPTIONS else 1
    return tokens[index + 1 :] if index < len(tokens) and tokens[index] == "--" else tokens[index:]


def _strip_runner(tokens: list[str]) -> list[str]:
    """The command underneath env assignments, ``uv run``, ``npx``, ``python -m`` and the like."""
    tokens = list(tokens)
    while tokens:
        head = tokens[0]
        if head in _KEYWORDS or re.match(r"^[A-Za-z_]\w*=", head) or head == "env":
            tokens = tokens[1:]
        elif head in _RUNNER_SOLO:
            tokens = _strip_options(tokens[1:])
        elif len(tokens) > 1 and (head, tokens[1]) in _RUNNER_PAIRS:
            tokens = _strip_options(tokens[2:])
        elif head.rsplit("/", 1)[-1] in {"python", "python3", "py"} and tokens[1:2] == ["-m"]:
            tokens = tokens[2:]
        else:
            break
    return tokens


def _positional(args: list[str]) -> list[str]:
    """Arguments that are not options, skipping the values of options that take one."""
    out: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in {"--config", "--config-file", "--cache-dir", "--python-version", "--exclude"}:
            skip = True
        elif not arg.startswith("-"):
            out.append(arg)
    return out


def _no_run_flag(args: list[str], flags: set[str]) -> bool:
    """Whether none of ``flags`` is among ``args``."""
    return not any(a in flags for a in args)


def _recognise(tokens: list[str]) -> str:
    """The checking tool this command runs, ``""`` when it is none."""
    head = tokens[0].rsplit("/", 1)[-1]
    args = tokens[1:]
    info = {"--version", "-v", "-V", "--help", "-h"}
    if head == "eslint" and _no_run_flag(args, info | {"--init", "--print-config", "--env-info"}):
        return "eslint"
    if head == "tsc" and _no_run_flag(args, info | {"--init", "--showConfig", "--all"}):
        return "tsc"
    if (
        head == "ruff"
        and _positional(args)[:1] == ["check"]
        and _no_run_flag(args, info | {"--exit-zero", "--show-settings", "--show-files"})
    ):
        return "ruff"
    if (
        head == "mypy"
        and _no_run_flag(args, info)
        and (_positional(args) or {"-p", "-m", "-c", "--package", "--module"} & set(args))
    ):
        return "mypy"
    if (
        head == "golangci-lint"
        and _positional(args)[:1] == ["run"]
        and _no_run_flag(args, info | {"--issues-exit-code=0"})
    ):
        return "golangci-lint"
    if head == "cargo":
        rest = [a for a in args if not a.startswith("+")]
        if _positional(rest)[:1] == ["clippy"] and _no_run_flag(args, info):
            return "cargo clippy"
    return ""


class _Scanner:
    """Walks the commands CI runs, following task runners into the files that define them."""

    def __init__(self, root: Path) -> None:
        self.root = root
        self.tools: set[str] = set()
        self.commands: list[tuple[str, ...]] = []
        self.unresolved: list[str] = []
        self._seen: set[tuple[str, str]] = set()
        self._just = _first_file(root, _JUSTFILES)
        self._make = _first_file(root, _MAKEFILES)
        self._scripts = self._package_scripts()

    def _package_scripts(self) -> dict[str, str]:
        text = _read(self.root / "package.json")
        try:
            scripts = json.loads(text or "{}").get("scripts", {})
        except (ValueError, AttributeError):
            # expected: an unreadable package.json has no scripts to follow; a script call then reports as unresolved
            return {}
        return (
            {k: v for k, v in scripts.items() if isinstance(v, str)}
            if isinstance(scripts, dict)
            else {}
        )

    # -- entry points ---------------------------------------------------------------------------------------------

    def line(self, text: str, depth: int = 0) -> None:
        """Analyse one shell line (or a multi-line ``run`` block)."""
        for raw in _logical_lines(text):
            groups = _tokens(raw)
            if groups is None:
                self.unresolved.append(f"a command that does not tokenise: {raw.strip()[:60]}")
                continue
            for command in _gating(groups):
                self.command(command, depth)

    def command(self, tokens: list[str], depth: int) -> None:
        """Analyse one command: record it, recognise a tool, or follow a runner."""
        tokens = _strip_runner(tokens)
        if not tokens or depth > _MAX_DEPTH:
            return
        tool = _recognise(tokens)
        if tool:
            self.tools.add(tool)
        head = tokens[0].rsplit("/", 1)[-1]
        if head == "cargo":
            tokens = [tokens[0], *(t for t in tokens[1:] if not t.startswith("+"))]
        self.commands.append(tuple(tokens))
        args = tokens[1:]
        if head == "just":
            self._just_call(args, depth)
        elif head in {"make", "gmake"}:
            self._make_call(args, depth)
        elif head in {"npm", "pnpm", "yarn", "bun"}:
            self._npm_call(head, args, depth)
        elif head in _SHELLS or head.endswith(".sh"):
            self._script_call(tokens, depth)
        elif head in _OPAQUE:
            self.unresolved.append(f"{head} hides the commands it runs")

    # -- just -----------------------------------------------------------------------------------------------------

    def _just_recipes(self) -> dict[str, tuple[list[str], list[str]]]:
        recipes: dict[str, tuple[list[str], list[str]]] = {}
        current: tuple[list[str], list[str]] | None = None
        header = re.compile(r"^@?([A-Za-z_][\w-]*)(?:[ \t]+[^:\n]*?)?[ \t]*:(?!=)[ \t]*(.*)$")
        for raw in (self._just or "").splitlines():
            if raw[:1] in {" ", "\t"}:
                if current is not None and raw.strip() and not raw.strip().startswith("#"):
                    current[1].append(raw.strip().lstrip("@-"))
                continue
            current = None
            match = header.match(raw)
            if match and not raw.startswith(("set ", "import ", "mod ", "alias ", "export ")):
                deps = [
                    d.strip("()")
                    for d in match.group(2).replace("&&", " ").split()
                    if d.strip("()")
                ]
                current = (deps, [])
                recipes[match.group(1)] = current
        return recipes

    def _just_call(self, args: list[str], depth: int) -> None:
        if self._just is None:
            self.unresolved.append("just is called but there is no justfile")
            return
        if any(
            a
            in {
                "-l",
                "--list",
                "--summary",
                "--fmt",
                "--dump",
                "--evaluate",
                "--choose",
                "--init",
                "--show",
                "-s",
            }
            for a in args
        ):
            return
        recipes = self._just_recipes()
        wanted = [a for a in _positional(args) if a in recipes] or (
            [next(iter(recipes))] if recipes and not _positional(args) else []
        )
        if not wanted:
            self.unresolved.append(f"just {' '.join(args)}: no such recipe in the justfile")
        for name in wanted:
            self._just_recipe(recipes, name, depth)

    def _just_recipe(
        self, recipes: dict[str, tuple[list[str], list[str]]], name: str, depth: int
    ) -> None:
        if ("just", name) in self._seen:
            return
        self._seen.add(("just", name))
        deps, body = recipes[name]
        for dep in deps:
            if dep in recipes:
                self._just_recipe(recipes, dep, depth + 1)
        self.line("\n".join(body), depth + 1)

    # -- make -----------------------------------------------------------------------------------------------------

    def _make_rules(self) -> dict[str, tuple[list[str], list[str]]]:
        rules: dict[str, tuple[list[str], list[str]]] = {}
        current: list[tuple[list[str], list[str]]] = []
        header = re.compile(r"^([^\s#:=\t][^:=]*?)[ \t]*:(?!=)[ \t]*([^;]*)(?:;(.*))?$")
        for raw in _joined_lines(self._make or ""):
            if raw.startswith("\t"):
                body = raw.strip().lstrip("@-+")
                if body and not body.startswith("#"):
                    for rule in current:
                        rule[1].append(body.replace("$(MAKE)", "make").replace("${MAKE}", "make"))
                continue
            current = []
            match = header.match(raw)
            if not match or match.group(1).startswith("."):
                continue
            rule = (
                match.group(2).split(),
                [match.group(3).strip()] if match.group(3) and match.group(3).strip() else [],
            )
            for target in match.group(1).split():
                rules[target] = rule
                current.append(rule)
        return rules

    def _make_call(self, args: list[str], depth: int) -> None:
        if self._make is None:
            self.unresolved.append("make is called but there is no Makefile")
            return
        if any(
            a in {"-C", "-f", "--directory", "--file"} or a.startswith(("-C", "-f")) for a in args
        ):
            self.unresolved.append("make -C/-f names a file this check does not follow")
            return
        rules = self._make_rules()
        targets = [a for a in args if not a.startswith("-") and "=" not in a]
        targets = targets or ([next(iter(rules))] if rules else [])
        for target in targets:
            if target not in rules:
                self.unresolved.append(f"make {target}: no such target in the Makefile")
            else:
                self._make_target(rules, target, depth)

    def _make_target(
        self, rules: dict[str, tuple[list[str], list[str]]], target: str, depth: int
    ) -> None:
        if ("make", target) in self._seen:
            return
        self._seen.add(("make", target))
        deps, body = rules[target]
        for dep in deps:
            if dep in rules:
                self._make_target(rules, dep, depth + 1)
        self.line("\n".join(body), depth + 1)

    # -- package scripts ------------------------------------------------------------------------------------------

    def _npm_call(self, manager: str, args: list[str], depth: int) -> None:
        words = _positional(_strip_options_keep(args))
        if not words:
            return
        sub = words[0]
        if sub in {"run", "run-script"} and len(words) > 1:
            script = words[1]
        elif sub in {"test", "t", "start"}:
            script = "test" if sub in {"test", "t"} else "start"
        elif manager != "npm" and sub not in _NPM_BUILTINS:
            script = sub
        else:
            return
        if script not in self._scripts:
            self.unresolved.append(f"{manager} {script}: no such script in package.json")
        elif ("npm", script) not in self._seen:
            self._seen.add(("npm", script))
            self.line(self._scripts[script], depth + 1)

    # -- shell scripts --------------------------------------------------------------------------------------------

    def _script_call(self, tokens: list[str], depth: int) -> None:
        head = tokens[0].rsplit("/", 1)[-1]
        if head in _SHELLS and "-c" in tokens[1:-1]:
            self.line(tokens[tokens.index("-c") + 1], depth + 1)
            return
        target = (
            tokens[0]
            if head not in _SHELLS
            else next((a for a in tokens[1:] if not a.startswith("-")), "")
        )
        if not target:
            return
        path = (self.root / target).resolve()
        if self.root.resolve() not in path.parents or not path.is_file():
            self.unresolved.append(f"script {target} is not a file inside the repository")
            return
        if ("sh", str(path)) in self._seen:
            return
        self._seen.add(("sh", str(path)))
        script = _read(path) or ""
        self.line(script.split("\n", 1)[1] if script.startswith("#!") else script, depth + 1)


def _strip_options_keep(args: list[str]) -> list[str]:
    """``args`` with option flags (and the values of value options) removed, order kept."""
    out: list[str] = []
    skip = False
    for arg in args:
        if skip:
            skip = False
        elif arg in _VALUE_OPTIONS:
            skip = True
        elif arg == "--":
            break
        elif not arg.startswith("-"):
            out.append(arg)
    return out


def _env_values(node: object, found: list[str]) -> None:
    """Collect every ``RUSTFLAGS`` value under an ``env`` mapping."""
    if isinstance(node, dict):
        value = node.get("RUSTFLAGS")
        if isinstance(value, str):
            found.append(value)


def _workflow_docs(root: Path) -> tuple[list[dict[str, Any]], list[str], bool]:
    """``(parsed workflows, parse problems, any workflow file)``."""
    folder = root / ".github" / "workflows"
    try:
        files = sorted(p for p in folder.iterdir() if p.suffix in {".yml", ".yaml"})
    except OSError:
        # expected: no workflow folder means no workflow files, which the judge reports
        return [], [], False
    docs: list[dict[str, Any]] = []
    problems: list[str] = []
    for path in files:
        text = _read(path)
        try:
            doc = yaml.safe_load(text) if text is not None else None
        except yaml.YAMLError:
            # expected: an unparseable workflow is listed in `problems`, which makes a missing tool UNKNOWN
            doc = None
        if isinstance(doc, dict):
            docs.append(doc)
        else:
            problems.append(f"{path.name} is unreadable or does not parse as a workflow")
    return docs, problems, bool(files)


def _action_tool(uses: str, with_: object) -> str:
    """The tool a well-known lint action runs, ``""`` otherwise."""
    name = uses.split("@", 1)[0]
    if name == "golangci/golangci-lint-action":
        return "golangci-lint"
    args = with_.get("args") if isinstance(with_, dict) else None
    if name == "astral-sh/ruff-action" and (args is None or str(args).split()[:1] == ["check"]):
        return "ruff"
    return ""


def scan_ci(root: Path) -> CiScan:
    """Read the workflows of ``root`` and report the checking commands CI runs; never raises."""
    docs, problems, has_workflows = _workflow_docs(root)
    scanner = _Scanner(root)
    rustflags: list[str] = []
    reusable = False
    for doc in docs:
        _env_values(doc.get("env"), rustflags)
        jobs = doc.get("jobs")
        for job in jobs.values() if isinstance(jobs, dict) else []:
            if not isinstance(job, dict) or job.get("continue-on-error") is True:
                continue
            uses = job.get("uses")
            if (
                isinstance(uses, str)
                and "/.github/workflows/" in uses
                and not uses.startswith("./")
            ):
                reusable = True
            _env_values(job.get("env"), rustflags)
            for step in job.get("steps") or []:
                if not isinstance(step, dict) or step.get("continue-on-error") is True:
                    continue
                _env_values(step.get("env"), rustflags)
                if isinstance(step.get("run"), str):
                    scanner.line(step["run"])
                if isinstance(step.get("uses"), str) and (
                    t := _action_tool(step["uses"], step.get("with"))
                ):
                    scanner.tools.add(t)
    return CiScan(
        tools=frozenset(scanner.tools),
        commands=tuple(scanner.commands),
        rustflags=tuple(rustflags),
        unresolved=tuple(dict.fromkeys(scanner.unresolved)),
        problems=tuple(problems),
        has_workflows=has_workflows,
        reusable=reusable,
    )
