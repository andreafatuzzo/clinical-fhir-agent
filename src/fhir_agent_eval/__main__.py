"""CLI: ``python -m fhir_agent_eval build [--bundles-dir D] [--out D] [--check]`` (SRS-021, SRS-022).

Architecture.md section 4.4.10. Exit codes of ``build``: 0 done (or ``--check`` equal), 2 usage,
3 cohort or table invalid, 7 ``--check`` found a difference, 1 unexpected. The ``run`` and
``report`` commands are added with the runner and the report.
"""

from __future__ import annotations

import argparse
import logging
import sys
from collections.abc import Sequence
from pathlib import Path
from typing import NoReturn

from fhir_agent_eval.build import FILE_NAMES, build_datasets
from fhir_agent_eval.items import DatasetError

DEFAULT_BUNDLES = Path("data") / "bundles"
DEFAULT_OUT = Path("evals") / "datasets"


class _Parser(argparse.ArgumentParser):
    def error(self, message: str) -> NoReturn:
        self.print_usage(sys.stderr)
        print(message, file=sys.stderr)
        raise SystemExit(2)


def _parser() -> argparse.ArgumentParser:
    parser = _Parser(prog="python -m fhir_agent_eval")
    sub = parser.add_subparsers(dest="command", required=True, parser_class=_Parser)
    build = sub.add_parser("build", help="build the datasets from the cohort bundles")
    build.add_argument("--bundles-dir", type=Path, default=DEFAULT_BUNDLES)
    build.add_argument("--out", type=Path, default=DEFAULT_OUT)
    build.add_argument("--check", action="store_true", help="compare with the committed files")
    return parser


def _build(bundles_dir: Path, out: Path, check: bool) -> int:
    try:
        output = build_datasets(bundles_dir)
    except DatasetError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    if check:
        differing = [
            name
            for name in FILE_NAMES
            if not (out / name).is_file() or (out / name).read_bytes() != output.files[name]
        ]
        for name in differing:
            print(f"differs: {out / name}", file=sys.stderr)
        return 7 if differing else 0
    out.mkdir(parents=True, exist_ok=True)
    for name in FILE_NAMES:
        (out / name).write_bytes(output.files[name])
    counts = ", ".join(
        f"{s}: {sum(1 for i in output.items if i.split == s)}" for s in ("dev", "test")
    )
    print(f"built {out} ({counts} items)")
    return 0


def main(argv: Sequence[str] | None = None) -> int:
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    try:
        return _build(args.bundles_dir, args.out, args.check)
    except Exception as exc:
        print(f"unexpected error: {type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
