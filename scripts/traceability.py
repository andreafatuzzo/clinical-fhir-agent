"""Generate and check the requirements traceability matrix.

Sources (docs/adr/0004-traceability-gates.md):
- requirements: `### SRS-NNN: Title` headings in docs/regulatory/srs.md, with the fields
  `**Software item:**`, `**Milestone:**`, `**Verification level:**`, `**Risk controls:**`;
- hazards and risk controls: `HAZ-NNN` / `RC-NNN` defined in docs/regulatory/risk-analysis.md
  as a heading (`### RC-001: ...`) or as the first cell of a table row (`| RC-001 | ...`);
- open points: rows `| OP-NNN | ... |` of docs/regulatory/open-points.md;
- milestones: rows `| Mn | ... |` of docs/regulatory/milestones.md;
- implementation: IDs cited in src/ and scripts/;
- verification: `@pytest.mark.requirement(...)` markers in tests/ (functions, classes, pytestmark).

`--check` fails when an ID is undefined, a marker is outside tests/requirements or tests/system or
in the folder of the wrong verification level, an implemented requirement has no verifying test,
a requirement names an unknown milestone or level, or docs/regulatory/traceability.md is stale.
"""

from __future__ import annotations

import argparse
import ast
import re
import sys
from collections import defaultdict
from dataclasses import dataclass, field
from pathlib import Path

ID_RE = re.compile(r"\b(SRS|HAZ|RC|OP)-(\d{3})\b")
SRS_HEADING = re.compile(r"^### (SRS-\d{3}): (.+?)\s*$", re.M)
RISK_DEF = re.compile(r"^(?:### |\| )((?:HAZ|RC)-\d{3})\b", re.M)
OP_ROW = re.compile(r"^\| (OP-\d{3}) \|(.*)$", re.M)
MILESTONE_ROW = re.compile(r"^\| (M\d+) \|", re.M)
FIELD = r"^\*\*{name}:\*\*\s*(.+?)\s*$"
LEVEL_FOLDERS = {"Requirement": "tests/requirements", "System": "tests/system"}
ITEMS = {"agent", "eval", "data"}
MATRIX = "docs/regulatory/traceability.md"
# Files that define IDs or are generated: not scanned for citations.
NOT_SCANNED = {Path("scripts/traceability.py")}


@dataclass
class Requirement:
    id: str
    title: str
    item: str = ""
    milestone: str = ""
    level: str = ""
    risk_controls: list[str] = field(default_factory=list)
    deleted: bool = False


@dataclass
class Model:
    requirements: dict[str, Requirement]
    risk_ids: set[str]
    open_points: dict[str, tuple[str, bool]]  # id -> (row text, is open)
    milestones: set[str]
    implemented: dict[str, set[str]]  # SRS id -> files
    verified: dict[str, set[str]]  # SRS id -> test files
    errors: list[str]


def _field(block: str, name: str) -> str:
    m = re.search(FIELD.format(name=re.escape(name)), block, re.M)
    return m.group(1) if m else ""


def parse_srs(text: str) -> dict[str, Requirement]:
    reqs: dict[str, Requirement] = {}
    matches = list(SRS_HEADING.finditer(text))
    for i, m in enumerate(matches):
        end = matches[i + 1].start() if i + 1 < len(matches) else len(text)
        block = text[m.end() : end].split("\n## ", 1)[0]
        req = Requirement(id=m.group(1), title=m.group(2))
        req.deleted = "_Deleted_" in req.title or "_Deleted_" in block
        req.item = _field(block, "Software item")
        req.milestone = _field(block, "Milestone")
        req.level = _field(block, "Verification level").split(" ", 1)[0]
        req.risk_controls = sorted(set(re.findall(r"\bRC-\d{3}\b", _field(block, "Risk controls"))))
        reqs[req.id] = req
    return reqs


def _rel(path: Path, root: Path) -> str:
    return path.relative_to(root).as_posix()


def _py_files(root: Path, *dirs: str) -> list[Path]:
    out: list[Path] = []
    for d in dirs:
        base = root / d
        if base.exists():
            out.extend(p for p in sorted(base.rglob("*.py")) if ".venv" not in p.parts)
    return out


def _marker_ids(tree: ast.AST) -> list[str]:
    ids: list[str] = []
    for node in ast.walk(tree):
        if not isinstance(node, ast.Call):
            continue
        func = node.func
        if isinstance(func, ast.Attribute) and func.attr == "requirement":
            ids.extend(
                a.value
                for a in node.args
                if isinstance(a, ast.Constant) and isinstance(a.value, str)
            )
    return ids


def build(root: Path) -> Model:
    reg = root / "docs" / "regulatory"
    errors: list[str] = []
    reqs = parse_srs((reg / "srs.md").read_text(encoding="utf-8"))
    risk_text = (reg / "risk-analysis.md").read_text(encoding="utf-8")
    risk_ids = set(RISK_DEF.findall(risk_text))
    op_text = (reg / "open-points.md").read_text(encoding="utf-8")
    ops: dict[str, tuple[str, bool]] = {}
    for m in OP_ROW.finditer(op_text):
        cells = [c.strip() for c in m.group(2).split("|")]
        ops[m.group(1)] = (m.group(2), not (cells and cells[-2:-1] == ["Closed"]))
    milestones = set(MILESTONE_ROW.findall((reg / "milestones.md").read_text(encoding="utf-8")))
    defined = set(reqs) | risk_ids | set(ops)

    def check_ids(text: str, where: str) -> None:
        for kind, num in ID_RE.findall(text):
            ident = f"{kind}-{num}"
            if ident not in defined:
                errors.append(f"{where}: undefined ID {ident}")

    for name in ("srs.md", "risk-analysis.md", "open-points.md"):
        check_ids((reg / name).read_text(encoding="utf-8"), f"docs/regulatory/{name}")

    for req in reqs.values():
        if req.deleted:
            continue
        if req.item not in ITEMS:
            errors.append(f"{req.id}: software item {req.item!r} not one of {sorted(ITEMS)}")
        if req.milestone not in milestones:
            errors.append(f"{req.id}: milestone {req.milestone!r} not in milestones.md")
        if req.level not in LEVEL_FOLDERS:
            errors.append(
                f"{req.id}: verification level {req.level!r} not one of {sorted(LEVEL_FOLDERS)}"
            )

    implemented: dict[str, set[str]] = defaultdict(set)
    for path in _py_files(root, "src", "scripts"):
        src_rel = Path(_rel(path, root))
        if src_rel in NOT_SCANNED:
            continue
        text = path.read_text(encoding="utf-8")
        check_ids(text, src_rel.as_posix())
        for kind, num in ID_RE.findall(text):
            if kind == "SRS":
                implemented[f"SRS-{num}"].add(src_rel.as_posix())

    verified: dict[str, set[str]] = defaultdict(set)
    for path in _py_files(root, "tests"):
        rel = _rel(path, root)
        text = path.read_text(encoding="utf-8")
        check_ids(text, rel)
        for ident in _marker_ids(ast.parse(text, filename=rel)):
            marked = reqs.get(ident)
            if marked is None:
                errors.append(f"{rel}: requirement marker cites undefined {ident}")
                continue
            folder = LEVEL_FOLDERS.get(marked.level, "")
            if not rel.startswith(tuple(f + "/" for f in LEVEL_FOLDERS.values())):
                errors.append(
                    f"{rel}: requirement marker for {ident} outside tests/requirements or tests/system"
                )
            elif folder and not rel.startswith(folder + "/"):
                errors.append(
                    f"{rel}: {ident} has verification level {marked.level}, expected under {folder}/"
                )
            verified[ident].add(rel)

    for ident in sorted(implemented):
        cited = reqs.get(ident)
        if cited and not cited.deleted and ident not in verified:
            errors.append(
                f"{ident}: implemented ({', '.join(sorted(implemented[ident]))}) but no verifying test"
            )

    return Model(reqs, risk_ids, ops, milestones, implemented, verified, errors)


def render(model: Model) -> str:
    lines = [
        "# Traceability matrix",
        "",
        "_Generated by `scripts/traceability.py` from `srs.md`, `risk-analysis.md`, `open-points.md`, "
        "the sources in `src/` and `scripts/`, and the test markers in `tests/`. Do not edit by hand._",
        "",
        "| Requirement | Title | Item | Milestone | Level | Implemented in | Verified by | Risk controls | Open points |",
        "|---|---|---|---|---|---|---|---|---|",
    ]
    for ident in sorted(model.requirements):
        req = model.requirements[ident]
        if req.deleted:
            lines.append(f"| {ident} | _Deleted_ | | | | | | | |")
            continue
        impl = "<br>".join(f"`{f}`" for f in sorted(model.implemented.get(ident, ()))) or "—"
        ver = "<br>".join(f"`{f}`" for f in sorted(model.verified.get(ident, ()))) or "—"
        ops = sorted(
            o for o, (row, is_open) in model.open_points.items() if is_open and ident in row
        )
        lines.append(
            f"| {ident} | {req.title} | {req.item} | {req.milestone} | {req.level} | {impl} | {ver} | "
            f"{', '.join(req.risk_controls) or '—'} | {', '.join(ops) or '—'} |"
        )
    if not model.requirements:
        lines.append("| — | No requirements defined yet | | | | | | | |")
    return "\n".join(lines) + "\n"


def main(argv: list[str] | None = None, root: Path | None = None) -> int:
    parser = argparse.ArgumentParser(description=__doc__.splitlines()[0] if __doc__ else None)
    parser.add_argument("--check", action="store_true", help="verify only; do not write the matrix")
    args = parser.parse_args(argv)
    root = root or Path(__file__).resolve().parents[1]
    model = build(root)
    matrix = render(model)
    target = root / MATRIX
    errors = list(model.errors)
    if args.check:
        current = target.read_text(encoding="utf-8") if target.exists() else ""
        if current != matrix:
            errors.append(f"{MATRIX} is stale: run `uv run python scripts/traceability.py`")
    else:
        target.write_text(matrix, encoding="utf-8", newline="\n")
        print(f"wrote {MATRIX}")
    for e in errors:
        print(f"ERROR: {e}", file=sys.stderr)
    return 1 if errors else 0


if __name__ == "__main__":
    sys.exit(main())
