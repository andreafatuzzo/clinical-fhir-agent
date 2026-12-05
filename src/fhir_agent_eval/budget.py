"""Prices, run cost, budget and the append-only ledger (SRS-024, SRS-022 history).

Architecture.md section 4.4.7. Money is ``Decimal`` throughout. The ledger
(``evals/ledger.jsonl``) is the record of spending and of every run set that started,
including every ``test`` run (SRS-022).
"""

from __future__ import annotations

import json
from collections.abc import Mapping, Sequence
from dataclasses import dataclass, field
from decimal import ROUND_HALF_UP, Decimal, InvalidOperation
from pathlib import Path
from typing import Any, Final

from fhir_agent_eval.items import DatasetError

JsonObject = dict[str, Any]

MICRO: Final = Decimal("0.000001")
USAGE_FIELDS: Final = (
    "input_tokens",
    "output_tokens",
    "cache_creation_input_tokens",
    "cache_read_input_tokens",
)
# The price list charges five times the base prices for a request whose prompt is over
# 100,000 tokens (all four prices); checked 2026-12-03 (evals/budget.json).
LONG_PROMPT_TOKENS: Final = 100_000
LONG_PROMPT_FACTOR: Final = 5
MIN_RUNS_FOR_MEASURED_ESTIMATE: Final = 20


class BudgetExceeded(Exception):
    """The estimate of a run set is above the remaining budget or the given maximum."""


@dataclass(frozen=True)
class Prices:
    input_per_mtok: Decimal
    output_per_mtok: Decimal
    cache_write_per_mtok: Decimal
    cache_read_per_mtok: Decimal

    def to_json(self) -> JsonObject:
        return {
            "input_per_mtok": str(self.input_per_mtok),
            "output_per_mtok": str(self.output_per_mtok),
            "cache_write_per_mtok": str(self.cache_write_per_mtok),
            "cache_read_per_mtok": str(self.cache_read_per_mtok),
        }

    @classmethod
    def from_json(cls, obj: Mapping[str, Any]) -> Prices:
        try:
            return cls(
                Decimal(obj["input_per_mtok"]),
                Decimal(obj["output_per_mtok"]),
                Decimal(obj["cache_write_per_mtok"]),
                Decimal(obj["cache_read_per_mtok"]),
            )
        except (KeyError, TypeError, InvalidOperation) as exc:
            raise DatasetError("prices: four decimal strings are required") from exc


@dataclass(frozen=True)
class Budget:
    budget_id: str
    cap_usd: Decimal
    spent_usd: Decimal
    per_run_estimate_usd: Decimal


@dataclass(frozen=True)
class BudgetConfig:
    """Contents of ``evals/budget.json``."""

    budget_id: str
    cap_usd: Decimal
    per_run_prior_usd: Decimal
    prices: Mapping[str, Prices]
    sources: Mapping[str, JsonObject]
    # caps of earlier budget IDs, kept so the history still shows them (Milestone 4 onwards)
    earlier_caps_usd: Mapping[str, Decimal] = field(default_factory=dict)

    def caps(self) -> dict[str, Decimal]:
        """Cap of every budget ID: the earlier ones and the current one."""
        return {**self.earlier_caps_usd, self.budget_id: self.cap_usd}


def run_cost(usage: Mapping[str, int], prices: Prices) -> Decimal:
    """USD of one usage record, quantized to 0.000001 (section 4.4.7)."""
    total = (
        usage.get("input_tokens", 0) * prices.input_per_mtok
        + usage.get("output_tokens", 0) * prices.output_per_mtok
        + usage.get("cache_creation_input_tokens", 0) * prices.cache_write_per_mtok
        + usage.get("cache_read_input_tokens", 0) * prices.cache_read_per_mtok
    ) / Decimal(1_000_000)
    return total.quantize(MICRO, rounding=ROUND_HALF_UP)


def record_cost(record: Mapping[str, Any], prices: Prices) -> Decimal:
    """Cost of a run record. Normally ``run_cost(usage_total)``; when a turn's prompt was over
    100,000 tokens that request is charged at the long-prompt prices (five times)."""
    turns = record.get("turns")
    if isinstance(turns, list) and turns:
        usages = [t.get("usage", {}) for t in turns if isinstance(t, dict)]
        if any(_prompt_tokens(u) > LONG_PROMPT_TOKENS for u in usages):
            total = Decimal(0)
            for usage in usages:
                factor = LONG_PROMPT_FACTOR if _prompt_tokens(usage) > LONG_PROMPT_TOKENS else 1
                total += run_cost(usage, prices) * factor
            return total.quantize(MICRO, rounding=ROUND_HALF_UP)
    usage_total = record.get("usage_total")
    return run_cost(usage_total if isinstance(usage_total, dict) else {}, prices)


def _prompt_tokens(usage: Mapping[str, int]) -> int:
    return (
        usage.get("input_tokens", 0)
        + usage.get("cache_creation_input_tokens", 0)
        + usage.get("cache_read_input_tokens", 0)
    )


def _money(value: object, what: str) -> Decimal:
    try:
        number = Decimal(str(value))
    except InvalidOperation as exc:
        raise DatasetError(f"budget file: {what} is not a decimal") from exc
    if not number.is_finite() or number < 0:
        raise DatasetError(f"budget file: {what} must be a non-negative number")
    return number


def load_budget_config(path: Path) -> BudgetConfig:
    """Read ``evals/budget.json``; ``DatasetError`` when missing or invalid."""
    try:
        obj = json.loads(path.read_text("utf-8"))
        prices_raw = obj["prices"]
        budget_id = obj["budget_id"]
        cap = _money(obj["cap_usd"], "cap_usd")
        prior = _money(obj["per_run_prior_usd"], "per_run_prior_usd")
    except (OSError, ValueError, KeyError, TypeError) as exc:
        raise DatasetError(f"budget file {path} is missing or invalid") from exc
    if not isinstance(budget_id, str) or not isinstance(prices_raw, dict):
        raise DatasetError(f"budget file {path} is invalid")
    prices = {model: Prices.from_json(p) for model, p in prices_raw.items()}
    earlier_raw = obj.get("earlier_budgets", {})
    if not isinstance(earlier_raw, dict):
        raise DatasetError(f"budget file {path} is invalid")
    earlier = {str(k): _money(v, f"earlier_budgets.{k}") for k, v in earlier_raw.items()}
    return BudgetConfig(budget_id, cap, prior, prices, prices_raw, earlier)


def read_ledger(path: Path) -> list[JsonObject]:
    """Every line of the ledger; an absent file is an empty ledger."""
    if not path.is_file():
        return []
    lines: list[JsonObject] = []
    for number, text in enumerate(path.read_text("utf-8").splitlines(), start=1):
        if not text.strip():
            continue
        try:
            obj = json.loads(text)
        except ValueError as exc:
            raise DatasetError(f"ledger {path} line {number} is not JSON") from exc
        if not isinstance(obj, dict) or "type" not in obj:
            raise DatasetError(f"ledger {path} line {number} is not a ledger line")
        lines.append(obj)
    return lines


def append_ledger(path: Path, line: Mapping[str, Any]) -> None:
    """Append one line and flush it to disk before returning."""
    path.parent.mkdir(parents=True, exist_ok=True)
    text = json.dumps(line, ensure_ascii=False, separators=(",", ":")) + "\n"
    with path.open("a", encoding="utf-8", newline="\n") as handle:
        handle.write(text)
        handle.flush()


def spent_usd(ledger: Sequence[Mapping[str, Any]], budget_id: str) -> Decimal:
    """Sum of ``cost_usd`` of the ``question`` and ``judge_run`` lines of one budget: one budget
    covers the agent and the judge (SRS-029)."""
    return sum(
        (
            Decimal(str(line["cost_usd"]))
            for line in ledger
            if line.get("type") in ("question", "judge_run") and line.get("budget_id") == budget_id
        ),
        Decimal(0),
    )


def per_run_estimate(
    ledger: Sequence[Mapping[str, Any]], budget_id: str, model_id: str, prior: Decimal
) -> Decimal:
    """Measured USD per run for the model when at least 20 runs are recorded, else the prior."""
    sets = {
        line["run_set_id"]
        for line in ledger
        if line.get("type") == "start" and line.get("model_id") == model_id
    }
    lines = [
        line
        for line in ledger
        if line.get("type") == "question"
        and line.get("budget_id") == budget_id
        and line.get("run_set_id") in sets
    ]
    runs = sum(int(line["runs"]) for line in lines)
    if runs < MIN_RUNS_FOR_MEASURED_ESTIMATE:
        return prior
    return (sum((Decimal(str(line["cost_usd"])) for line in lines), Decimal(0)) / runs).quantize(
        MICRO, rounding=ROUND_HALF_UP
    )
