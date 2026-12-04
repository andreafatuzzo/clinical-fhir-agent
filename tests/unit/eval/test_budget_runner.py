"""Unit tests of prices, budget, the ledger and run_items with a fake agent (SRS-024)."""

from __future__ import annotations

import hashlib
import json
from decimal import Decimal
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import anyio
import pytest

from fhir_agent_eval.budget import (
    Budget,
    BudgetExceeded,
    Prices,
    load_budget_config,
    per_run_estimate,
    read_ledger,
    record_cost,
    run_cost,
    spent_usd,
)
from fhir_agent_eval.items import Category, DatasetError, Expected, Item
from fhir_agent_eval.runner import run_items

REPO = Path(__file__).parents[3]


def make_items(count: int) -> list[Item]:
    return [
        Item(
            f"t.x-{n:08d}",
            "t.x",
            1,
            Category.LOOKUP,
            "dev",
            (f"p{n}",),
            f"question {n}",
            Expected("refuse", "refusal"),
            {},
        )
        for n in range(count)
    ]


class FakeAgent:
    """Stub agent: returns a fixed usage per run; ``script`` may override one run's record."""

    def __init__(self, make_record: Any, usage: dict[str, int], errors: int = 0) -> None:
        self.make_record, self.usage, self.errors = make_record, usage, errors
        self.questions: list[str] = []

    async def run(self, question: str) -> Any:
        self.questions.append(question)
        failing = len(self.questions) <= self.errors
        record = self.make_record(
            "",
            refused=True,
            cause="provider_error" if failing else "model",
            usage=self.usage,
            provider_error=failing,
        )
        return SimpleNamespace(record=SimpleNamespace(to_json=lambda: record))


def go(
    items: list[Item],
    agent: Any,
    tmp: Path,
    *,
    n: int = 2,
    cap: str = "1.00",
    est: str = "0.10",
    spent: str = "0",
    **kw: Any,
):
    budget = Budget("m3", Decimal(cap), Decimal(spent), Decimal(est))
    prices = Prices(Decimal("1"), Decimal("1"), Decimal("1"), Decimal("1"))
    meta = {"split": "dev", "model_id": "fake", "git_commit": "abc"}
    return anyio.run(
        lambda: run_items(
            items,
            agent,
            n=n,
            budget=budget,
            prices=prices,
            run_set_dir=tmp / "runs" / "set-dev",
            ledger_path=tmp / "ledger.jsonl",
            meta=meta,
            **kw,
        )
    )


# 250,000 input tokens at USD 1 per MTok = USD 0.25 per run
USAGE = {
    "input_tokens": 250_000,
    "output_tokens": 0,
    "cache_creation_input_tokens": 0,
    "cache_read_input_tokens": 0,
}


def test_run_cost_formula_and_quantization(prices: Prices) -> None:
    usage = {
        "input_tokens": 1_000_000,
        "output_tokens": 1_000_000,
        "cache_creation_input_tokens": 1_000_000,
        "cache_read_input_tokens": 1_000_000,
    }
    assert run_cost(usage, prices) == Decimal("0.735000")
    assert run_cost({"input_tokens": 1}, prices) == Decimal("0.000000")  # 0.0000001 rounds to 0
    assert run_cost({"input_tokens": 5}, prices) == Decimal("0.000001")  # 0.0000005 rounds half up


def test_a_request_over_100000_prompt_tokens_is_charged_five_times(
    prices: Prices, make_record: Any
) -> None:
    short = {
        "input_tokens": 1000,
        "output_tokens": 100,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 0,
    }
    long = {
        "input_tokens": 1000,
        "output_tokens": 100,
        "cache_creation_input_tokens": 0,
        "cache_read_input_tokens": 100_000,
    }
    record = make_record("x")
    record["turns"] = [{"usage": short}, {"usage": long}]
    record["usage_total"] = {k: short[k] + long[k] for k in short}
    assert record_cost(record, prices) == run_cost(short, prices) + 5 * run_cost(long, prices)
    record["turns"] = [{"usage": short}]
    assert record_cost(record, prices) == run_cost(record["usage_total"], prices)


def test_n_records_per_question_in_sha_order_with_ledger(tmp_path: Path, make_record: Any) -> None:
    items = make_items(4)
    agent = FakeAgent(make_record, {"input_tokens": 1000})
    result = go(items, agent, tmp_path, n=3, est="0.01")
    assert (result.status, result.stop_reason, result.runs) == ("complete", None, 12)
    run_dir = tmp_path / "runs" / "set-dev"
    lines = [json.loads(x) for x in (run_dir / "records.jsonl").read_text("utf-8").splitlines()]
    order = sorted((i.item_id for i in items), key=lambda s: hashlib.sha256(s.encode()).hexdigest())
    assert [(x["item_id"], x["repeat"]) for x in lines] == [(i, r) for i in order for r in range(3)]
    assert (run_dir / "items.jsonl").read_text("utf-8").count("\n") == 4
    meta = json.loads((run_dir / "meta.json").read_text("utf-8"))
    assert (meta["status"], meta["runs"], meta["n"], meta["split"], meta["budget_id"]) == (
        "complete",
        12,
        3,
        "dev",
        "m3",
    )
    assert Decimal(meta["cost_usd"]) == result.cost_usd == Decimal("0.012")
    ledger = read_ledger(tmp_path / "ledger.jsonl")
    assert [x["type"] for x in ledger] == ["start", *["question"] * 4, "end"]
    assert ledger[0]["split"] == "dev" and ledger[0]["items"] == 4 and ledger[0]["n"] == 3
    assert ledger[-1]["status"] == "complete" and ledger[-1]["runs"] == 12
    assert spent_usd(ledger, "m3") == Decimal("0.012")
    assert len(agent.questions) == 12


def test_estimate_above_the_cap_stops_before_any_call(tmp_path: Path, make_record: Any) -> None:
    agent = FakeAgent(make_record, USAGE)
    with pytest.raises(BudgetExceeded):
        go(make_items(5), agent, tmp_path, n=3, cap="1.00", est="0.10")  # 5 x 3 x 0.10 = 1.50
    assert agent.questions == []
    assert not (tmp_path / "ledger.jsonl").exists() and not (tmp_path / "runs").exists()


def test_estimate_counts_what_is_already_spent_and_max_cost(
    tmp_path: Path, make_record: Any
) -> None:
    agent = FakeAgent(make_record, USAGE)
    with pytest.raises(BudgetExceeded):
        go(make_items(2), agent, tmp_path, n=1, cap="1.00", est="0.10", spent="0.90")
    with pytest.raises(BudgetExceeded):
        go(make_items(2), agent, tmp_path, n=1, cap="1.00", est="0.10", max_cost=Decimal("0.19"))
    assert agent.questions == []


def test_cap_reached_mid_run_stops_before_the_next_question(
    tmp_path: Path, make_record: Any
) -> None:
    agent = FakeAgent(make_record, USAGE)  # USD 0.25 per run, estimate 0.10
    result = go(make_items(5), agent, tmp_path, n=2, cap="1.00", est="0.10")
    # two questions of 2 runs = 1.00 (not above the cap); the third would add 2 x 0.10 -> stop
    assert (result.status, result.stop_reason, result.runs) == ("incomplete", "cost_cap", 4)
    ledger = read_ledger(tmp_path / "ledger.jsonl")
    assert [x["type"] for x in ledger] == ["start", "question", "question", "end"]
    assert ledger[-1]["status"] == "incomplete" and ledger[-1]["stop_reason"] == "cost_cap"
    records = (tmp_path / "runs" / "set-dev" / "records.jsonl").read_text("utf-8").splitlines()
    assert len(records) == 4
    meta = json.loads((tmp_path / "runs" / "set-dev" / "meta.json").read_text("utf-8"))
    assert meta["status"] == "incomplete" and meta["stop_reason"] == "cost_cap"


def test_cost_above_the_cap_stops_at_once_inside_a_question(
    tmp_path: Path, make_record: Any
) -> None:
    big = {"input_tokens": 600_000}  # USD 0.60 per run
    result = go(make_items(5), FakeAgent(make_record, big), tmp_path, n=2, cap="1.00", est="0.10")
    assert (result.stop_reason, result.runs) == ("cost_cap", 2)  # 0.60, then 1.20 > 1.00
    ledger = read_ledger(tmp_path / "ledger.jsonl")
    assert [x["runs"] for x in ledger if x["type"] == "question"] == [2]


def test_budget_is_shared_across_run_sets_through_the_ledger(
    tmp_path: Path, make_record: Any
) -> None:
    go(make_items(2), FakeAgent(make_record, USAGE), tmp_path, n=1, cap="1.00", est="0.10")
    spent = spent_usd(read_ledger(tmp_path / "ledger.jsonl"), "m3")
    assert spent == Decimal("0.5")
    with pytest.raises(BudgetExceeded):
        go(
            make_items(5),
            FakeAgent(make_record, USAGE),
            tmp_path / "again",
            n=1,
            cap="1.00",
            est="0.20",
            spent=str(spent),
        )


def test_three_consecutive_provider_errors_stop_the_run_set(
    tmp_path: Path, make_record: Any
) -> None:
    agent = FakeAgent(make_record, {"input_tokens": 10}, errors=3)
    result = go(make_items(6), agent, tmp_path, n=2, est="0.01")
    assert (result.status, result.stop_reason, result.runs) == ("incomplete", "provider_errors", 3)
    assert len(agent.questions) == 3


def test_an_error_followed_by_a_success_does_not_stop(tmp_path: Path, make_record: Any) -> None:
    class Flaky(FakeAgent):
        async def run(self, question: str) -> Any:
            self.errors = 1 if len(self.questions) % 2 == 0 else 0
            self.questions.append(question)
            failing = self.errors == 1
            record = self.make_record(
                "",
                refused=True,
                cause="provider_error" if failing else "model",
                provider_error=failing,
            )
            return SimpleNamespace(record=SimpleNamespace(to_json=lambda: record))

    result = go(make_items(4), Flaky(make_record, {}), tmp_path, n=2, est="0.01")
    assert result.status == "complete" and result.runs == 8


def test_interrupt_marks_the_run_set_incomplete(tmp_path: Path, make_record: Any) -> None:
    class Interrupted(FakeAgent):
        async def run(self, question: str) -> Any:
            if len(self.questions) == 3:
                raise KeyboardInterrupt
            return await super().run(question)

    result = go(
        make_items(4), Interrupted(make_record, {"input_tokens": 10}), tmp_path, n=2, est="0.01"
    )
    assert (result.status, result.stop_reason, result.runs) == ("incomplete", "interrupted", 3)
    ledger = read_ledger(tmp_path / "ledger.jsonl")
    assert [x["runs"] for x in ledger if x["type"] == "question"] == [2, 1]
    assert ledger[-1]["stop_reason"] == "interrupted"


def test_per_run_estimate_is_the_prior_until_twenty_runs_are_measured() -> None:
    ledger: list[dict[str, Any]] = [{"type": "start", "run_set_id": "a", "model_id": "m"}]
    ledger.append(
        {
            "type": "question",
            "run_set_id": "a",
            "budget_id": "b",
            "item_id": "i",
            "runs": 19,
            "cost_usd": "0.19",
        }
    )
    assert per_run_estimate(ledger, "b", "m", Decimal("0.02")) == Decimal("0.02")
    ledger.append(
        {
            "type": "question",
            "run_set_id": "a",
            "budget_id": "b",
            "item_id": "j",
            "runs": 1,
            "cost_usd": "0.01",
        }
    )
    assert per_run_estimate(ledger, "b", "m", Decimal("0.02")) == Decimal("0.010000")
    assert per_run_estimate(ledger, "b", "other-model", Decimal("0.02")) == Decimal("0.02")


def test_committed_budget_file_holds_the_checked_haiku_prices() -> None:
    config = load_budget_config(REPO / "evals" / "budget.json")
    assert (config.budget_id, config.cap_usd, config.per_run_prior_usd) == (
        "m4",
        Decimal("5.00"),
        Decimal("0.02"),
    )
    assert config.caps() == {"m3": Decimal("5.00"), "m4": Decimal("5.00")}  # M3 kept as history
    p = config.prices["claude-haiku-5-5"]
    assert (p.input_per_mtok, p.output_per_mtok) == (Decimal("0.10"), Decimal("0.50"))
    # cache multipliers: 5-minute write 1.25 x input, read 0.1 x input
    assert p.cache_write_per_mtok == p.input_per_mtok * Decimal("1.25")
    assert p.cache_read_per_mtok == p.input_per_mtok * Decimal("0.1")
    source = config.sources["claude-haiku-5-5"]
    assert source["source"].startswith("https://") and source["checked"] == "2026-12-03"


def test_budget_file_problems_are_reported(tmp_path: Path) -> None:
    with pytest.raises(DatasetError):
        load_budget_config(tmp_path / "missing.json")
    bad = tmp_path / "b.json"
    bad.write_text('{"budget_id": "x", "cap_usd": "-1", "per_run_prior_usd": "0.02", "prices": {}}')
    with pytest.raises(DatasetError):
        load_budget_config(bad)


def test_write_json_uses_lf_line_endings(tmp_path: Path) -> None:
    from fhir_agent_eval.runner import _write_json

    target = tmp_path / "meta.json"
    _write_json(target, {"a": 1, "b": [1, 2]})
    assert b"\r" not in target.read_bytes()
