"""Run items through the agent, with a cost cap, run sets and the ledger; selection of items
and the guard of the ``test`` split (SRS-022, SRS-024).

Architecture.md sections 4.4.5 and 4.4.7. ``run_items`` calls ``agent.run`` sequentially: each
call is a separate run with its own record (SRS-017). Spending is recorded in the ledger
before the next question starts, so an interrupted run set still counts against the budget.
"""

from __future__ import annotations

import hashlib
import json
import subprocess
from collections.abc import Callable, Collection, Mapping, Sequence
from dataclasses import dataclass
from datetime import UTC, datetime
from decimal import Decimal
from pathlib import Path
from typing import Any, Literal, Protocol

from fhir_agent.agent.loop import RunResult
from fhir_agent_eval.budget import (
    Budget,
    BudgetExceeded,
    JsonObject,
    Prices,
    append_ledger,
    record_cost,
)
from fhir_agent_eval.items import Item, dump_items, read_items

PROVIDER_ERROR_LIMIT = 3


class AgentLike(Protocol):
    async def run(self, question: str) -> RunResult: ...


@dataclass(frozen=True)
class RunSetResult:
    status: Literal["complete", "incomplete"]
    stop_reason: str | None
    runs: int
    cost_usd: Decimal


def _utc_now() -> datetime:
    return datetime.now(UTC)


def stamp(moment: datetime) -> str:
    return moment.astimezone(UTC).strftime("%Y-%m-%dT%H:%M:%SZ")


def run_set_id_for(moment: datetime, split: str) -> str:
    return f"{moment.astimezone(UTC).strftime('%Y%m%dT%H%M%SZ')}-{split}"


def git_state(cwd: Path | None = None) -> tuple[str, bool | None]:
    """(commit, dirty) from git, or ("unknown", None) without git."""
    try:
        commit = subprocess.run(
            ["git", "rev-parse", "HEAD"], cwd=cwd, capture_output=True, text=True, check=True
        ).stdout.strip()
        porcelain = subprocess.run(
            ["git", "status", "--porcelain", "--untracked-files=no"],
            cwd=cwd,
            capture_output=True,
            text=True,
            check=True,
        ).stdout
    except (OSError, subprocess.CalledProcessError):
        return "unknown", None
    return commit, bool(porcelain.strip())


def order_items(items: Sequence[Item]) -> list[Item]:
    """Interleave categories: order by SHA-256 of the item ID (section 4.4.7)."""
    return sorted(items, key=lambda i: hashlib.sha256(i.item_id.encode()).hexdigest())


def selection_text(selection: object) -> str:
    """One-line description of a selection (templates, per-template, items) for the ledger."""
    if not isinstance(selection, dict):
        return "all"
    parts = [f"{key}={value}" for key, value in selection.items() if value]
    return ";".join(parts) if parts else "all"


def estimate_usd(items: int, n: int, budget: Budget) -> Decimal:
    return items * n * budget.per_run_estimate_usd


def _write_json(path: Path, obj: Mapping[str, Any]) -> None:
    text = json.dumps(obj, indent=2, ensure_ascii=False) + "\n"
    with path.open("w", encoding="utf-8", newline="\n") as handle:
        handle.write(text)


async def run_items(
    items: Sequence[Item],
    agent: AgentLike,
    *,
    n: int,
    budget: Budget,
    prices: Prices,
    run_set_dir: Path,
    ledger_path: Path,
    meta: JsonObject,
    max_cost: Decimal | None = None,
    clock: Callable[[], datetime] = _utc_now,
) -> RunSetResult:
    """Run every item ``n`` times; stop at the cap, on repeated provider errors or on interrupt.

    ``BudgetExceeded`` is raised before any file, ledger line or agent call when the estimate
    of the whole run set is above the remaining budget or ``max_cost`` (SRS-024)."""
    ordered = order_items(items)
    estimate = estimate_usd(len(ordered), n, budget)
    if budget.spent_usd + estimate > budget.cap_usd:
        raise BudgetExceeded(
            f"estimate USD {estimate} exceeds the remaining budget USD {budget.cap_usd - budget.spent_usd}"
        )
    if max_cost is not None and estimate > max_cost:
        raise BudgetExceeded(f"estimate USD {estimate} exceeds --max-cost USD {max_cost}")

    run_set_id = run_set_dir.name
    run_set_dir.mkdir(parents=True, exist_ok=True)
    (run_set_dir / "items.jsonl").write_bytes(dump_items(ordered))
    started = clock()
    full_meta: JsonObject = {
        "run_set_id": run_set_id,
        **meta,
        "n": n,
        "budget_id": budget.budget_id,
        "prices": prices.to_json(),
        "cap_usd": str(budget.cap_usd),
        "per_run_estimate_usd": str(budget.per_run_estimate_usd),
        "estimate_usd": str(estimate),
        "started_at": stamp(started),
        "finished_at": None,
        "status": "running",
        "stop_reason": None,
        "runs": 0,
        "cost_usd": "0",
    }
    _write_json(run_set_dir / "meta.json", full_meta)
    append_ledger(
        ledger_path,
        {
            "type": "start",
            "run_set_id": run_set_id,
            "budget_id": budget.budget_id,
            "split": meta.get("split"),
            "model_id": meta.get("model_id"),
            "selection": selection_text(meta.get("selection")),
            "n": n,
            "items": len(ordered),
            "estimate_usd": str(estimate),
            "git_commit": meta.get("git_commit"),
            "at": stamp(started),
        },
    )

    spent = budget.spent_usd
    runs = 0
    total = Decimal(0)
    stop_reason: str | None = None
    consecutive_errors = 0
    with (run_set_dir / "records.jsonl").open("a", encoding="utf-8", newline="\n") as records:
        for item in ordered:
            if spent + n * budget.per_run_estimate_usd > budget.cap_usd:
                stop_reason = "cost_cap"
                break
            question_runs = 0
            question_cost = Decimal(0)
            for repeat in range(n):
                try:
                    result = await agent.run(item.question)
                except KeyboardInterrupt:
                    stop_reason = "interrupted"
                    break
                record = result.record.to_json()
                cost = record_cost(record, prices)
                records.write(
                    json.dumps(
                        {"item_id": item.item_id, "repeat": repeat, "record": record},
                        ensure_ascii=False,
                        separators=(",", ":"),
                    )
                    + "\n"
                )
                records.flush()
                runs += 1
                question_runs += 1
                question_cost += cost
                total += cost
                spent += cost
                consecutive_errors = consecutive_errors + 1 if record.get("provider_error") else 0
                if spent > budget.cap_usd:
                    stop_reason = "cost_cap"
                    break
                if consecutive_errors >= PROVIDER_ERROR_LIMIT:
                    stop_reason = "provider_errors"
                    break
            if question_runs:
                append_ledger(
                    ledger_path,
                    {
                        "type": "question",
                        "run_set_id": run_set_id,
                        "budget_id": budget.budget_id,
                        "item_id": item.item_id,
                        "runs": question_runs,
                        "cost_usd": str(question_cost),
                        "at": stamp(clock()),
                    },
                )
            if stop_reason is not None:
                break

    status: Literal["complete", "incomplete"] = "incomplete" if stop_reason else "complete"
    finished = clock()
    full_meta.update(
        finished_at=stamp(finished),
        status=status,
        stop_reason=stop_reason,
        runs=runs,
        cost_usd=str(total),
    )
    _write_json(run_set_dir / "meta.json", full_meta)
    append_ledger(
        ledger_path,
        {
            "type": "end",
            "run_set_id": run_set_id,
            "status": status,
            "stop_reason": stop_reason,
            "runs": runs,
            "cost_usd": str(total),
            "at": stamp(finished),
        },
    )
    return RunSetResult(status, stop_reason, runs, total)


class TestSplitNotAllowed(Exception):
    """The ``test`` split was requested without the explicit request (SRS-022)."""

    __test__ = False  # not a pytest test class


class SelectionError(ValueError):
    """An unknown template or item was named in the selection."""


def select_items(
    datasets_dir: Path,
    split: str,
    *,
    allow_test: bool,
    templates: Collection[str] | None = None,
    per_template: int | None = None,
    item_ids: Collection[str] | None = None,
) -> tuple[Item, ...]:
    """Items of one split, in ``item_id`` order, narrowed by the optional selectors.

    Raises ``TestSplitNotAllowed`` before opening any file when ``split`` is ``test`` and
    ``allow_test`` is false.
    """
    if split == "test" and not allow_test:
        raise TestSplitNotAllowed("the test split runs only on explicit request (--allow-test)")
    if split not in ("dev", "test"):
        raise SelectionError(f"unknown split {split!r}")
    items = sorted(read_items(datasets_dir / f"{split}.jsonl"), key=lambda i: i.item_id)
    if templates is not None:
        unknown = set(templates) - {i.template for i in items}
        if unknown:
            raise SelectionError(f"unknown template(s) in this split: {sorted(unknown)}")
        items = [i for i in items if i.template in templates]
    if item_ids is not None:
        unknown = set(item_ids) - {i.item_id for i in items}
        if unknown:
            raise SelectionError(f"unknown item(s) in this split: {sorted(unknown)}")
        items = [i for i in items if i.item_id in item_ids]
    if per_template is not None:
        taken: dict[str, int] = {}
        kept: list[Item] = []
        for item in items:
            taken[item.template] = taken.get(item.template, 0) + 1
            if taken[item.template] <= per_template:
                kept.append(item)
        items = kept
    return tuple(items)
