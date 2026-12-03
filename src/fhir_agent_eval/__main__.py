"""CLI: ``python -m fhir_agent_eval {build,run,report}`` (SRS-021 to SRS-026).

Architecture.md section 4.4.10. Logging goes to stderr at WARNING; no LLM SDK exception text
is ever printed (SRS-018).

``build``: 0 done (or ``--check`` equal), 2 usage, 3 cohort or table invalid, 7 ``--check``
found a difference, 1 unexpected.
``run``: 0 complete, 2 usage (also ``test`` without ``--allow-test``, unknown template or
item), 3 configuration, 4 budget (nothing run), 5 FHIR server not ready or MCP server failed,
6 stopped incomplete, 1 unexpected.
``report``: 0, 2 usage, 3 run set (or, with ``--history-only``, ledger) invalid, 7 ``--check``
differs, 1 unexpected. ``report --history-only`` regenerates ``eval-history.md`` from the ledger.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import logging
import sys
from collections import Counter
from collections.abc import AsyncIterator, Callable, Sequence
from contextlib import AbstractAsyncContextManager, asynccontextmanager
from datetime import datetime
from decimal import Decimal, InvalidOperation
from pathlib import Path
from typing import Any, NoReturn

import anyio

from fhir_agent import __version__ as product_version
from fhir_agent.fhir.manifest import read_manifest
from fhir_agent.interactions.table import TABLE_SHA256
from fhir_agent.llm.settings import MODELS, ModelSettings
from fhir_agent.llm.types import ConfigurationError
from fhir_agent_eval import __version__ as eval_version
from fhir_agent_eval.budget import (
    Budget,
    BudgetExceeded,
    load_budget_config,
    per_run_estimate,
    read_ledger,
    spent_usd,
)
from fhir_agent_eval.build import FILE_NAMES, build_datasets
from fhir_agent_eval.items import Category, DatasetError
from fhir_agent_eval.report import (
    RunSetInvalid,
    check_reports,
    write_history,
    write_reports,
)
from fhir_agent_eval.runner import (
    AgentLike,
    SelectionError,
    TestSplitNotAllowed,
    estimate_usd,
    git_state,
    run_items,
    run_set_id_for,
    select_items,
)

DEFAULT_BUNDLES = Path("data") / "bundles"
DEFAULT_OUT = Path("evals") / "datasets"
DEFAULT_RUNS_OUT = Path("runs") / "eval"
DEFAULT_BUDGET = Path("evals") / "budget.json"
DEFAULT_LEDGER = Path("evals") / "ledger.jsonl"
DEFAULT_REPORT_RUNS = Path("evals") / "runs"
DEFAULT_DOCS = Path("docs") / "validation"
DEFAULT_MODEL = "claude-haiku-5-5"

AgentFactory = Callable[[ModelSettings, Path], AbstractAsyncContextManager[AgentLike]]


class FhirNotReady(Exception):
    """The FHIR server is unreachable, not loaded with the cohort, or the MCP server failed."""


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

    run = sub.add_parser("run", help="run a split through the agent (paid; needs a key and HAPI)")
    run.add_argument("--split", choices=["dev", "test"], required=True)
    run.add_argument("--allow-test", action="store_true")
    run.add_argument("--n", type=int, default=3)
    run.add_argument("--model", default=DEFAULT_MODEL)
    run.add_argument("--templates", default=None, help="comma-separated template IDs")
    run.add_argument("--per-template", type=int, default=None)
    run.add_argument("--items", default=None, help="comma-separated item IDs")
    run.add_argument("--max-cost", default=None, help="refuse to start above this estimate (USD)")
    run.add_argument("--out", type=Path, default=DEFAULT_RUNS_OUT)
    run.add_argument("--dry-run", action="store_true")
    run.add_argument("--datasets-dir", type=Path, default=DEFAULT_OUT)
    run.add_argument("--manifest", type=Path, default=DEFAULT_BUNDLES / "manifest.json")
    run.add_argument("--budget", type=Path, default=DEFAULT_BUDGET)
    run.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER)

    report = sub.add_parser("report", help="write the report of a run set, or check the reports")
    report.add_argument("run_set_dir", nargs="?", type=Path)
    report.add_argument("--check", action="store_true")
    report.add_argument(
        "--history-only", action="store_true", help="regenerate eval-history.md from the ledger"
    )
    report.add_argument("--docs-dir", type=Path, default=DEFAULT_DOCS)
    report.add_argument("--runs-dir", type=Path, default=DEFAULT_REPORT_RUNS)
    report.add_argument("--ledger", type=Path, default=DEFAULT_LEDGER)
    report.add_argument("--budget", type=Path, default=DEFAULT_BUDGET)
    return parser


# ---- build -------------------------------------------------------------------------------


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


# ---- run ---------------------------------------------------------------------------------


@asynccontextmanager
async def _real_agent(settings: ModelSettings, manifest_path: Path) -> AsyncIterator[AgentLike]:
    """Provider from the environment, FHIR server verified against the manifest, one MCP
    session for the whole run set (section 4.4.7)."""
    from fhir_agent.agent.loop import Agent
    from fhir_agent.agent.session import ToolTransportError, stdio_tool_session
    from fhir_agent.fhir.client import FhirClient, FhirSettings
    from fhir_agent.fhir.errors import FhirClientError
    from fhir_agent.fhir.loader import verify_cohort
    from fhir_agent.llm.anthropic_provider import AnthropicProvider

    manifest = read_manifest(manifest_path)
    provider = AnthropicProvider.from_env(settings)  # ConfigurationError -> exit 3
    fhir = FhirSettings.from_env()
    try:
        with FhirClient(fhir) as client:
            report = verify_cohort(client, manifest)
    except FhirClientError as exc:
        raise FhirNotReady("the FHIR server is not reachable") from exc
    if not report.ok:
        raise FhirNotReady(f"cohort verification failed for {list(report.mismatched_types)}")
    try:
        async with stdio_tool_session(fhir.base_url) as session:
            yield Agent(
                provider,
                session,
                reference_date=manifest.reference_date,
                fhir_base_url=fhir.base_url,
            )
    except ToolTransportError as exc:
        raise FhirNotReady("the MCP tool server failed to start or stopped") from exc


def _sha256_file(path: Path) -> str:
    return hashlib.sha256(path.read_bytes()).hexdigest()


def _csv(text: str | None) -> list[str] | None:
    return None if text is None else [t for t in text.split(",") if t]


def _check_consistency(args: argparse.Namespace) -> dict[str, Any]:
    """Dataset, manifest, reference date and table must equal the build record (exit 3)."""
    try:
        build = json.loads((args.datasets_dir / "build.json").read_text("utf-8"))
        manifest = read_manifest(args.manifest)
        manifest_sha = _sha256_file(args.manifest)
        dataset_sha = _sha256_file(args.datasets_dir / f"{args.split}.jsonl")
    except (OSError, ValueError, KeyError) as exc:
        raise DatasetError(f"datasets or manifest cannot be read: {exc}") from exc
    except Exception as exc:  # ManifestError
        raise DatasetError(str(exc)) from exc
    problems = []
    if build["files"][f"{args.split}.jsonl"]["sha256"] != dataset_sha:
        problems.append("the dataset file differs from build.json")
    if build["cohort_manifest_sha256"] != manifest_sha:
        problems.append("the cohort manifest differs from build.json")
    if build["reference_date"] != manifest.reference_date.isoformat():
        problems.append("the reference date differs from build.json")
    if build["interaction_table_sha256"] != TABLE_SHA256:
        problems.append("the interaction table differs from build.json")
    if problems:
        raise DatasetError("; ".join(problems))
    return {
        "dataset_sha256": dataset_sha,
        "build_json_sha256": _sha256_file(args.datasets_dir / "build.json"),
        "dataset_version": build["dataset_version"],
        "cohort_manifest_sha256": manifest_sha,
        "generator": {"name": manifest.generator.name, "version": manifest.generator.version},
        "seed": manifest.seed,
        "reference_date": manifest.reference_date.isoformat(),
        "interaction_table_sha256": TABLE_SHA256,
        "table_version": build["table_version"],
    }


def _run(
    args: argparse.Namespace,
    agent_factory: AgentFactory | None,
    clock: Callable[[], datetime] | None,
) -> int:
    if not 1 <= args.n <= 10 or (args.per_template is not None and args.per_template < 1):
        print("--n must be 1 to 10 and --per-template at least 1", file=sys.stderr)
        return 2
    try:
        max_cost = None if args.max_cost is None else Decimal(args.max_cost)
    except InvalidOperation:
        print("--max-cost must be a number", file=sys.stderr)
        return 2
    selection = {
        "templates": args.templates,
        "per_template": args.per_template,
        "item_ids": args.items,
    }
    try:
        items = select_items(
            args.datasets_dir,
            args.split,
            allow_test=args.allow_test,
            templates=_csv(args.templates),
            per_template=args.per_template,
            item_ids=_csv(args.items),
        )
    except (TestSplitNotAllowed, SelectionError) as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 2
    except DatasetError as exc:
        print(f"error: {exc}", file=sys.stderr)
        return 3
    try:
        config = load_budget_config(args.budget)
        facts = _check_consistency(args)
        ledger = read_ledger(args.ledger)
    except DatasetError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 3
    settings = MODELS.get(args.model)
    prices = config.prices.get(args.model)
    if settings is None or prices is None:
        print(f"configuration error: no settings or prices for model {args.model}", file=sys.stderr)
        return 3
    commit, dirty = git_state()
    if args.split == "test" and dirty is not False:
        print("configuration error: a test run needs a clean working tree", file=sys.stderr)
        return 3

    spent = spent_usd(ledger, config.budget_id)
    per_run = per_run_estimate(
        ledger, config.budget_id, settings.model_id, config.per_run_prior_usd
    )
    budget = Budget(config.budget_id, config.cap_usd, spent, per_run)
    estimate = estimate_usd(len(items), args.n, budget)
    over_budget = spent + estimate > config.cap_usd or (
        max_cost is not None and estimate > max_cost
    )

    if args.dry_run:
        per_category = Counter(i.category.value for i in items)
        print(f"plan: split={args.split} items={len(items)} n={args.n} runs={len(items) * args.n}")
        for category in Category:
            if per_category[category.value]:
                print(f"  {category.value}: {per_category[category.value]}")
        print(
            f"estimate_usd={estimate} per_run_usd={per_run} spent_usd={spent} "
            f"remaining_usd={config.cap_usd - spent}"
        )
        return 4 if over_budget else 0
    if over_budget:
        print(
            f"budget: estimate USD {estimate} exceeds the remaining budget or --max-cost; nothing run",
            file=sys.stderr,
        )
        return 4

    moment = (clock or (lambda: datetime.now().astimezone()))()
    run_set_id = run_set_id_for(moment, args.split)
    run_set_dir = args.out / run_set_id
    meta = {
        "eval_version": eval_version,
        "product_version": product_version,
        "split": args.split,
        "selection": selection,
        "model_id": settings.model_id,
        "git_commit": commit,
        "git_dirty": dirty,
        **facts,
        "fhir_verify": True,
        "python": sys.version.split()[0],
    }
    factory = agent_factory or _real_agent

    async def main() -> Any:
        async with factory(settings, args.manifest) as agent:
            return await run_items(
                items,
                agent,
                n=args.n,
                budget=budget,
                prices=prices,
                run_set_dir=run_set_dir,
                ledger_path=args.ledger,
                meta=meta,
                max_cost=max_cost,
                **({"clock": clock} if clock else {}),
            )

    try:
        result = anyio.run(main)
    except BudgetExceeded as exc:
        print(f"budget: {exc}", file=sys.stderr)
        return 4
    except ConfigurationError as exc:
        print(f"configuration error: {exc}", file=sys.stderr)
        return 3
    except FhirNotReady as exc:
        print(f"FHIR server not ready: {exc}", file=sys.stderr)
        return 5
    print(
        f"run_set={run_set_id} status={result.status} runs={result.runs} "
        f"cost_usd={result.cost_usd} path={run_set_dir}"
    )
    return 0 if result.status == "complete" else 6


# ---- report ------------------------------------------------------------------------------


def _report(args: argparse.Namespace) -> int:
    if args.check:
        problems = check_reports(args.docs_dir, args.runs_dir, args.ledger, args.budget)
        for problem in problems:
            print(f"differs: {problem}", file=sys.stderr)
        return 7 if problems else 0
    if args.history_only:
        if args.run_set_dir is not None:
            print("--history-only takes no RUN_SET_DIR", file=sys.stderr)
            return 2
        try:
            print(f"wrote {write_history(args.docs_dir, args.ledger, args.budget)}")
        except DatasetError as exc:
            print(f"ledger invalid: {exc}", file=sys.stderr)
            return 3
        return 0
    if args.run_set_dir is None:
        print("report needs RUN_SET_DIR, --history-only or --check", file=sys.stderr)
        return 2
    try:
        target = write_reports(args.run_set_dir, args.docs_dir, args.ledger, args.budget)
    except (RunSetInvalid, DatasetError) as exc:
        print(f"run set invalid: {exc}", file=sys.stderr)
        return 3
    print(f"wrote {target}")
    return 0


def main(
    argv: Sequence[str] | None = None,
    *,
    agent_factory: AgentFactory | None = None,
    clock: Callable[[], datetime] | None = None,
) -> int:
    logging.basicConfig(level=logging.WARNING, stream=sys.stderr)
    try:
        args = _parser().parse_args(argv)
    except SystemExit as exc:
        return int(exc.code) if isinstance(exc.code, int) else 2
    try:
        if args.command == "build":
            return _build(args.bundles_dir, args.out, args.check)
        if args.command == "run":
            return _run(args, agent_factory, clock)
        return _report(args)
    except Exception as exc:  # no exception text: it may come from the SDK (SRS-018)
        print(f"unexpected error: {type(exc).__name__}", file=sys.stderr)
        return 1


if __name__ == "__main__":
    raise SystemExit(main())
