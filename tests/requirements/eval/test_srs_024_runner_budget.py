"""SRS-024: repeated runs, cost estimate before the start, cost cap during the run.

A scripted agent with fixed token usage stands in for the real one; the cost of one run at the
fixture prices is 0.003 USD (see conftest.py), computed here from the price definition.
"""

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
    BudgetExceeded,
    Prices,
    per_run_estimate,
    read_ledger,
    run_cost,
    spent_usd,
)
from fhir_agent_eval.items import Category, Expected

RUN = Decimal("0.003")


def _items(kit: SimpleNamespace, count: int) -> list[Any]:
    expected = Expected("refuse", "refusal")
    return [
        kit.make_item(f"lookup.demographics-{n:04d}", Category.LOOKUP, expected)
        for n in range(count)
    ]


def _order(items: list[Any]) -> list[str]:
    """The documented run order: SHA-256 of the item ID."""
    return [
        i.item_id
        for i in sorted(items, key=lambda i: hashlib.sha256(i.item_id.encode()).hexdigest())
    ]


def _records(tmp_path: Path, split: str = "dev") -> list[dict[str, Any]]:
    path = tmp_path / "runs" / f"20261203T100000Z-{split}" / "records.jsonl"
    return [json.loads(x) for x in path.read_text("utf-8").splitlines()]


def _agent(kit: SimpleNamespace, **record_args: Any) -> Any:
    return kit.ScriptedAgent(lambda i, q: kit.make_record("no", refused=True, **record_args))


@pytest.mark.requirement("SRS-024")
def test_each_question_is_run_n_times_with_its_own_record(
    tmp_path: Path, kit: SimpleNamespace
) -> None:
    """Three questions x N=3: nine separate agent calls, nine records (three per question,
    repeats 0..2, each question text sent three times), in the documented hash order; the
    result, meta and ledger agree on 9 runs and the cost 9 x 0.003."""
    items = _items(kit, 3)
    agent = _agent(kit)
    result = anyio.run(lambda: kit.run_set(tmp_path, items, agent, n=3))
    assert (result.status, result.stop_reason, result.runs) == ("complete", None, 9)
    assert result.cost_usd == 9 * RUN
    lines = _records(tmp_path)
    assert len(lines) == 9 and len(agent.questions) == 9
    order = _order(items)
    assert [x["item_id"] for x in lines] == [i for i in order for _ in range(3)]
    assert [x["repeat"] for x in lines] == [0, 1, 2] * 3
    questions = {i.item_id: i.question for i in items}
    assert agent.questions == [questions[i] for i in order for _ in range(3)]
    assert all(x["record"]["usage_total"] == kit.USAGE for x in lines)
    run_dir = tmp_path / "runs" / kit.run_set_id()
    assert [x.item_id for x in _read_items(run_dir)] == sorted(order)
    meta = json.loads((run_dir / "meta.json").read_text("utf-8"))
    assert (meta["status"], meta["runs"], Decimal(meta["cost_usd"])) == ("complete", 9, 9 * RUN)
    assert meta["n"] == 3 and meta["split"] == "dev" and meta["finished_at"]


def _read_items(run_dir: Path) -> list[Any]:
    from fhir_agent_eval.items import read_items

    return list(read_items(run_dir / "items.jsonl"))


@pytest.mark.requirement("SRS-024")
def test_ledger_has_start_question_and_end_lines_and_start_precedes_the_first_call(
    tmp_path: Path, kit: SimpleNamespace
) -> None:
    """Before the first agent call the ledger holds a start line and meta.json says
    'running'; afterwards one question line per question (3 runs, 0.009 USD) and an end line."""
    items = _items(kit, 2)
    agent = _agent(kit)
    seen: list[Any] = []

    def peek(index: int) -> None:
        if index == 0:
            seen.append(read_ledger(tmp_path / "ledger.jsonl"))
            seen.append(
                json.loads((tmp_path / "runs" / kit.run_set_id() / "meta.json").read_text("utf-8"))
            )

    agent.on_call = peek
    anyio.run(lambda: kit.run_set(tmp_path, items, agent, n=3))
    before, meta_then = seen
    assert [x["type"] for x in before] == ["start"] and meta_then["status"] == "running"
    ledger = read_ledger(tmp_path / "ledger.jsonl")
    assert [x["type"] for x in ledger] == ["start", "question", "question", "end"]
    assert ledger[0]["run_set_id"] == kit.run_set_id() and ledger[0]["items"] == 2
    assert ledger[0]["n"] == 3 and ledger[0]["split"] == "dev"
    assert {x["item_id"] for x in ledger[1:3]} == {i.item_id for i in items}
    for line in ledger[1:3]:
        assert line["runs"] == 3 and Decimal(line["cost_usd"]) == 3 * RUN
    assert (ledger[3]["status"], ledger[3]["runs"]) == ("complete", 6)
    assert spent_usd(ledger, "b1") == 6 * RUN and spent_usd(ledger, "other") == 0


@pytest.mark.requirement("SRS-024")
def test_estimate_above_the_remaining_budget_stops_before_any_call_file_or_ledger_line(
    tmp_path: Path, kit: SimpleNamespace
) -> None:
    """3 questions x 3 runs x 0.02 estimate = 0.18 USD against 0.10 remaining: BudgetExceeded,
    no agent call, no run set directory, no ledger file."""
    agent = _agent(kit)
    with pytest.raises(BudgetExceeded):
        anyio.run(
            lambda: kit.run_set(
                tmp_path, _items(kit, 3), agent, n=3, cap="1.00", spent="0.90", per_run="0.02"
            )
        )
    assert agent.questions == []
    assert not (tmp_path / "runs").exists() and not (tmp_path / "ledger.jsonl").exists()


@pytest.mark.requirement("SRS-024")
def test_estimate_above_max_cost_stops_before_any_call(
    tmp_path: Path, kit: SimpleNamespace
) -> None:
    """A budget with room, but an estimate of 0.18 USD above the 0.10 maximum given."""
    agent = _agent(kit)
    with pytest.raises(BudgetExceeded):
        anyio.run(
            lambda: kit.run_set(
                tmp_path, _items(kit, 3), agent, n=3, per_run="0.02", max_cost=Decimal("0.10")
            )
        )
    assert agent.questions == [] and not (tmp_path / "ledger.jsonl").exists()


@pytest.mark.requirement("SRS-024")
def test_estimate_equal_to_the_remaining_budget_is_allowed(
    tmp_path: Path, kit: SimpleNamespace
) -> None:
    """The cap is exceeded only when the estimate is above it: 0.82 spent + 0.18 = 1.00 runs."""
    agent = _agent(kit, usage={"input_tokens": 0, "output_tokens": 0})
    result = anyio.run(
        lambda: kit.run_set(
            tmp_path, _items(kit, 3), agent, n=3, cap="1.00", spent="0.82", per_run="0.02"
        )
    )
    assert result.status == "complete" and len(agent.questions) == 9


@pytest.mark.requirement("SRS-024")
def test_stops_before_a_question_that_would_exceed_the_cap_and_reports_incomplete(
    tmp_path: Path, kit: SimpleNamespace
) -> None:
    """Cap 0.010, estimate 0.001 per run, true cost 0.003 per run, 4 questions x 2 runs (set
    estimate 0.008, allowed). Costs after each run: 0.003, 0.006, 0.009, 0.012. The fourth run
    takes the recorded cost above the cap, so the set stops there: incomplete, reason cost_cap;
    the two unrun questions have no record and no ledger line."""
    items = _items(kit, 4)
    agent = _agent(kit)
    result = anyio.run(
        lambda: kit.run_set(tmp_path, items, agent, n=2, cap="0.010", per_run="0.001")
    )
    assert result.status == "incomplete" and result.stop_reason == "cost_cap"
    assert result.runs == 4 and result.cost_usd == 4 * RUN
    lines = _records(tmp_path)
    order = _order(items)
    assert [x["item_id"] for x in lines] == [order[0]] * 2 + [order[1]] * 2
    ledger = read_ledger(tmp_path / "ledger.jsonl")
    assert [x["type"] for x in ledger] == ["start", "question", "question", "end"]
    assert [x["item_id"] for x in ledger[1:3]] == order[:2]
    assert (ledger[3]["status"], ledger[3]["stop_reason"], ledger[3]["runs"]) == (
        "incomplete",
        "cost_cap",
        4,
    )
    meta = json.loads((tmp_path / "runs" / kit.run_set_id() / "meta.json").read_text("utf-8"))
    assert meta["status"] == "incomplete" and meta["stop_reason"] == "cost_cap"
    assert meta["runs"] == 4 and len(agent.questions) == 4


@pytest.mark.requirement("SRS-024")
def test_a_question_that_would_not_fit_is_not_started(tmp_path: Path, kit: SimpleNamespace) -> None:
    """Cap 0.012, estimate 0.003 per run, true cost 0.005 per run, 2 questions x 2 runs (set
    estimate 0.012, allowed). Question one costs 0.010; question two would need at least
    0.010 + 2 x 0.003 = 0.016 > 0.012, so it is not started: 2 runs, 0.010 USD, incomplete."""
    items = _items(kit, 2)
    usage = {"input_tokens": 50000, "output_tokens": 0}  # 50000 x 0.10 / 1e6 = 0.005 USD
    agent = _agent(kit, usage=usage)
    result = anyio.run(
        lambda: kit.run_set(tmp_path, items, agent, n=2, cap="0.012", per_run="0.003")
    )
    assert result.runs == 2 and result.cost_usd == Decimal("0.010")
    assert (result.status, result.stop_reason) == ("incomplete", "cost_cap")
    assert {x["item_id"] for x in _records(tmp_path)} == {_order(items)[0]}


@pytest.mark.requirement("SRS-024")
def test_three_consecutive_provider_errors_stop_the_run_set(
    tmp_path: Path, kit: SimpleNamespace
) -> None:
    """Records ending in a provider error: after three in a row the set stops with reason
    provider_errors and is incomplete; refusals of any other cause are results, not stops."""
    items = _items(kit, 6)
    agent = kit.ScriptedAgent(
        lambda i, q: kit.make_record("", refused=True, cause="provider_error", provider_error=True)
    )
    result = anyio.run(lambda: kit.run_set(tmp_path, items, agent, n=1))
    assert (result.status, result.stop_reason, result.runs) == (
        "incomplete",
        "provider_errors",
        3,
    )


@pytest.mark.requirement("SRS-024")
def test_provider_errors_that_are_not_consecutive_do_not_stop(
    tmp_path: Path, kit: SimpleNamespace
) -> None:
    """Pattern error, error, ok repeated: never three in a row, so every run happens; and
    refusals with other causes (tool_call_limit) never stop the set."""

    def script(index: int, question: str) -> dict[str, Any]:
        if index % 3 == 2:
            return kit.make_record("x", refused=True, cause="tool_call_limit")
        return kit.make_record("", refused=True, cause="provider_error", provider_error=True)

    items = _items(kit, 6)
    agent = kit.ScriptedAgent(script)
    result = anyio.run(lambda: kit.run_set(tmp_path, items, agent, n=1))
    assert (result.status, result.stop_reason, result.runs) == ("complete", None, 6)


@pytest.mark.requirement("SRS-024")
def test_interrupt_stops_the_set_as_incomplete_and_closes_the_ledger(
    tmp_path: Path, kit: SimpleNamespace
) -> None:
    """A KeyboardInterrupt during the third call: the two finished runs stay recorded, the
    set is incomplete with reason interrupted, and the ledger has its end line."""

    def script(index: int, question: str) -> dict[str, Any]:
        if index == 2:
            raise KeyboardInterrupt
        return kit.make_record("no", refused=True)

    agent = kit.ScriptedAgent(script)
    result = anyio.run(lambda: kit.run_set(tmp_path, _items(kit, 5), agent, n=1))
    assert (result.status, result.stop_reason, result.runs) == ("incomplete", "interrupted", 2)
    assert len(_records(tmp_path)) == 2
    assert read_ledger(tmp_path / "ledger.jsonl")[-1]["type"] == "end"


@pytest.mark.requirement("SRS-024")
def test_run_cost_follows_the_price_definition(prices: Prices) -> None:
    """USD = (input x p_in + output x p_out + cache write x p_cw + cache read x p_cr) / 1e6,
    to six decimals."""
    assert run_cost({}, prices) == Decimal("0")
    assert run_cost({"input_tokens": 1_000_000}, prices) == Decimal("0.10")
    assert run_cost({"output_tokens": 1_000_000}, prices) == Decimal("0.50")
    assert run_cost({"cache_creation_input_tokens": 1_000_000}, prices) == Decimal("0.125")
    assert run_cost({"cache_read_input_tokens": 1_000_000}, prices) == Decimal("0.01")
    usage = {
        "input_tokens": 10000,
        "output_tokens": 2000,
        "cache_creation_input_tokens": 4000,
        "cache_read_input_tokens": 50000,
    }
    assert run_cost(usage, prices) == Decimal("0.003000")
    assert run_cost({"input_tokens": 1}, prices) == Decimal("0.000000")


@pytest.mark.requirement("SRS-024")
def test_per_run_estimate_uses_the_prior_until_twenty_runs_are_recorded() -> None:
    """With 19 recorded runs of the model the estimate is the prior; with 20 it is the
    measured cost per run (0.10 USD / 20 runs = 0.005)."""
    prior = Decimal("0.02")

    def ledger(runs: int, cost: str) -> list[dict[str, Any]]:
        return [
            {"type": "start", "run_set_id": "s1", "budget_id": "b1", "model_id": "m1"},
            {
                "type": "question",
                "run_set_id": "s1",
                "budget_id": "b1",
                "item_id": "i",
                "runs": runs,
                "cost_usd": cost,
            },
        ]

    assert per_run_estimate(ledger(19, "0.095"), "b1", "m1", prior) == prior
    assert per_run_estimate(ledger(20, "0.10"), "b1", "m1", prior) == Decimal("0.005")
    assert per_run_estimate(ledger(20, "0.10"), "b1", "other-model", prior) == prior


def test_cli_runs_every_question_three_times_unless_configured() -> None:
    from fhir_agent_eval.__main__ import _parser

    assert _parser().parse_args(["run", "--split", "dev"]).n == 3
    assert _parser().parse_args(["run", "--split", "dev", "--n", "5"]).n == 5
