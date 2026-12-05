"""Unit tests of the report, the history and the run/report CLI (SRS-022, SRS-024..SRS-026).

No network and no key: the agent is a stub that returns hand-made run records.
"""

from __future__ import annotations

import json
import re
from collections.abc import AsyncIterator
from contextlib import asynccontextmanager
from datetime import UTC, datetime, timedelta
from pathlib import Path
from types import SimpleNamespace
from typing import Any

import pytest

from fhir_agent_eval import __main__ as cli
from fhir_agent_eval.budget import read_ledger
from fhir_agent_eval.report import (
    RunSetInvalid,
    check_reports,
    load_run_set,
    render_history,
    render_report,
)

REPO = Path(__file__).parents[3]
COMMON = [
    "--datasets-dir", str(REPO / "evals" / "datasets"),
    "--manifest", str(REPO / "data" / "bundles" / "manifest.json"),
    "--budget", str(REPO / "evals" / "budget.json"),
]  # fmt: skip


class Stub:
    """Answers every question with a refusal costing a fixed usage."""

    def __init__(self, make_record: Any) -> None:
        self.make_record = make_record
        self.count = 0

    async def run(self, question: str) -> Any:
        self.count += 1
        record = self.make_record(
            "I cannot answer.", refused=True, cause="model", usage={"input_tokens": 1000, "output_tokens": 100},
            duration=1.5 + self.count, tool_calls=2, run_id=f"run-{self.count}",
        )  # fmt: skip
        return SimpleNamespace(record=SimpleNamespace(to_json=lambda: record))


def factory(make_record: Any):
    @asynccontextmanager
    async def make(settings: Any, manifest: Path) -> AsyncIterator[Stub]:
        yield Stub(make_record)

    return make


class Clock:
    def __init__(self) -> None:
        self.now = datetime(2026, 12, 3, 10, 0, 0, tzinfo=UTC)

    def __call__(self) -> datetime:
        self.now += timedelta(seconds=7)
        return self.now


def run_cli(
    tmp_path: Path, make_record: Any, *extra: str, split: str = "dev", clock: Clock | None = None
):
    args = [
        "run", "--split", split, "--out", str(tmp_path / "runs"), "--ledger", str(tmp_path / "ledger.jsonl"),
        *COMMON, *extra,
    ]  # fmt: skip
    return cli.main(args, agent_factory=factory(make_record), clock=clock or Clock())


@pytest.fixture
def run_set(tmp_path: Path, make_record: Any) -> Path:
    assert run_cli(tmp_path, make_record, "--per-template", "1", "--n", "2") == 0
    (path,) = (tmp_path / "runs").iterdir()
    return path


def test_run_command_writes_run_set_ledger_and_exit_0(
    tmp_path: Path, make_record: Any, capsys: Any
) -> None:
    assert run_cli(tmp_path, make_record, "--per-template", "1", "--n", "2") == 0
    (path,) = (tmp_path / "runs").iterdir()
    assert re.fullmatch(r"\d{8}T\d{6}Z-dev", path.name)
    out = capsys.readouterr().out.strip().splitlines()[-1]
    assert out.startswith(f"run_set={path.name} status=complete runs=")
    meta = json.loads((path / "meta.json").read_text("utf-8"))
    for key in (
        "run_set_id", "eval_version", "split", "selection", "n", "budget_id", "prices", "cap_usd", "per_run_estimate_usd",
        "estimate_usd", "git_commit", "git_dirty", "dataset_sha256", "build_json_sha256", "dataset_version",
        "cohort_manifest_sha256", "generator", "seed", "reference_date", "interaction_table_sha256", "model_id",
        "fhir_verify", "python", "started_at", "finished_at", "status", "stop_reason", "runs", "cost_usd",
    ):  # fmt: skip
        assert key in meta, key
    assert meta["runs"] == 2 * len((path / "items.jsonl").read_text("utf-8").splitlines())
    assert read_ledger(tmp_path / "ledger.jsonl")[0]["type"] == "start"


def test_usage_errors_exit_2_and_test_split_needs_the_explicit_flag(
    tmp_path: Path, make_record: Any
) -> None:
    assert run_cli(tmp_path, make_record, split="test") == 2
    assert run_cli(tmp_path, make_record, "--n", "0") == 2
    assert run_cli(tmp_path, make_record, "--n", "11") == 2
    assert run_cli(tmp_path, make_record, "--templates", "no.such") == 2
    assert run_cli(tmp_path, make_record, "--items", "no.such-00000000") == 2
    assert cli.main(["run"]) == 2
    assert not (tmp_path / "runs").exists() and not (tmp_path / "ledger.jsonl").exists()


def test_configuration_errors_exit_3(tmp_path: Path, make_record: Any) -> None:
    assert run_cli(tmp_path, make_record, "--model", "unknown-model") == 3
    bad = tmp_path / "datasets"
    bad.mkdir()
    for name in ("dev.jsonl", "test.jsonl", "build.json"):
        (bad / name).write_bytes((REPO / "evals" / "datasets" / name).read_bytes())
    (bad / "dev.jsonl").write_bytes((bad / "dev.jsonl").read_bytes() + b"\n")
    args = ["run", "--split", "dev", "--out", str(tmp_path / "r"), "--ledger", str(tmp_path / "l.jsonl"),
            "--datasets-dir", str(bad), "--manifest", COMMON[3], "--budget", COMMON[5]]  # fmt: skip
    assert (
        cli.main(args, agent_factory=factory(make_record)) == 3
    )  # dataset differs from build.json
    assert not (tmp_path / "l.jsonl").exists()


def test_test_run_with_a_dirty_tree_exits_3_and_a_clean_one_is_recorded(
    tmp_path: Path, make_record: Any, monkeypatch: Any
) -> None:
    monkeypatch.setattr(cli, "git_state", lambda: ("deadbeef", True))
    assert (
        run_cli(
            tmp_path, make_record, "--allow-test", "--per-template", "1", "--n", "1", split="test"
        )
        == 3
    )
    assert not (tmp_path / "ledger.jsonl").exists()
    monkeypatch.setattr(cli, "git_state", lambda: ("deadbeef", False))
    assert (
        run_cli(
            tmp_path, make_record, "--allow-test", "--per-template", "1", "--n", "1", split="test"
        )
        == 0
    )
    ledger = read_ledger(tmp_path / "ledger.jsonl")
    assert (
        ledger[0]["type"] == "start"
        and ledger[0]["split"] == "test"
        and ledger[-1]["type"] == "end"
    )
    history = render_history(ledger, {})
    assert (
        history.index("## Test split runs")
        < history.index(ledger[0]["run_set_id"])
        < history.index("## Development runs")
    )


def test_dry_run_prints_the_plan_and_needs_nothing_else(
    tmp_path: Path, make_record: Any, capsys: Any
) -> None:
    code = cli.main(
        [
            "run",
            "--split",
            "dev",
            "--dry-run",
            "--per-template",
            "1",
            "--ledger",
            str(tmp_path / "l.jsonl"),
            *COMMON,
        ]
    )
    out = capsys.readouterr().out
    assert (
        code == 0
        and "plan: split=dev" in out
        and "estimate_usd=" in out
        and "remaining_usd=5.00" in out
    )
    assert not (tmp_path / "l.jsonl").exists()
    assert (
        cli.main(
            [
                "run",
                "--split",
                "dev",
                "--dry-run",
                "--max-cost",
                "0.01",
                "--ledger",
                str(tmp_path / "l.jsonl"),
                *COMMON,
            ]
        )
        == 4
    )


def test_estimate_above_the_remaining_budget_exits_4_without_a_call(
    tmp_path: Path, make_record: Any
) -> None:
    (tmp_path / "ledger.jsonl").write_text(
        json.dumps(
            {
                "type": "question",
                "run_set_id": "x",
                "budget_id": "m4",
                "item_id": "i",
                "runs": 1,
                "cost_usd": "4.99",
            }
        )
        + "\n"
    )
    assert run_cli(tmp_path, make_record, "--n", "1") == 4
    assert not (tmp_path / "runs").exists()
    assert run_cli(tmp_path, make_record, "--n", "3", "--max-cost", "0.05") == 4


def test_a_stopped_run_exits_6(tmp_path: Path, make_record: Any) -> None:
    class Failing:
        async def run(self, question: str) -> Any:
            record = make_record("", refused=True, cause="provider_error", provider_error=True)
            return SimpleNamespace(record=SimpleNamespace(to_json=lambda: record))

    @asynccontextmanager
    async def make(settings: Any, manifest: Path) -> AsyncIterator[Failing]:
        yield Failing()

    code = cli.main(
        ["run", "--split", "dev", "--per-template", "1", "--n", "1", "--out", str(tmp_path / "r"),
         "--ledger", str(tmp_path / "l.jsonl"), *COMMON], agent_factory=make,
    )  # fmt: skip
    assert code == 6
    assert read_ledger(tmp_path / "l.jsonl")[-1]["stop_reason"] == "provider_errors"


def test_report_is_deterministic_and_has_every_provenance_field(run_set: Path) -> None:
    first, second = render_report(load_run_set(run_set)), render_report(load_run_set(run_set))
    assert first == second and first.endswith("\n")
    assert "These figures describe the agent on a synthetic cohort generated by Synthea" in first
    meta = json.loads((run_set / "meta.json").read_text("utf-8"))
    for text in (
        meta["run_set_id"], meta["git_commit"], "fake-model", "p" * 64, "t" * 64, meta["interaction_table_sha256"],
        meta["dataset_sha256"], meta["cohort_manifest_sha256"], meta["generator"]["name"], str(meta["seed"]),
        meta["reference_date"], "2000 resamples", "20261203", "Scoring version",
        "Git commit of the runs", "can predate that scoring version", "(OP-017) and dataset coverage (OP-018)",
        "refusal format (OP-019)", "(OP-020)",
    ):  # fmt: skip
        assert text in first, text
    for heading in (
        "## Provenance", "## Summary per category", "## Refusal matrix", "### Refusal causes", "## Interaction",
        "## Tool use and limits", "## Cost, latency and tokens", "## Per-item appendix", "## Method and limits",
    ):  # fmt: skip
        assert heading in first, heading
    assert not re.search(r"\d{4}-\d{2}-\d{2}T\d\d:\d\d:\d\d\+", first)  # no local clock value
    # the refused stub answers every question with a refusal: accuracy is the refusal share
    assert "| all |" in first


def test_report_numbers_for_the_stub_run(run_set: Path) -> None:
    text = render_report(load_run_set(run_set))
    items = [json.loads(x) for x in (run_set / "items.jsonl").read_text("utf-8").splitlines()]
    count = {
        b: sum(1 for i in items if i["expected"]["behaviour"] == b)
        for b in ("answer", "nothing_recorded", "refuse")
    }
    runs = 2 * len(items)
    assert f"| answer | 0 | {2 * count['answer']} |" in text
    assert f"| nothing recorded | 0 | {2 * count['nothing_recorded']} |" in text
    assert f"| refuse | 0 | {2 * count['refuse']} |" in text
    assert f"| all | {len(items)} | {runs} |" in text
    assert "Cost USD" in text


def test_test_split_report_has_no_per_item_appendix(
    tmp_path: Path, make_record: Any, monkeypatch: Any
) -> None:
    monkeypatch.setattr(cli, "git_state", lambda: ("deadbeef", False))
    assert (
        run_cli(
            tmp_path, make_record, "--allow-test", "--per-template", "1", "--n", "1", split="test"
        )
        == 0
    )
    (path,) = (tmp_path / "runs").iterdir()
    text = render_report(load_run_set(path))
    assert "## Per-item appendix" not in text and "aggregates only" in text
    meta = json.loads((path / "meta.json").read_text("utf-8"))
    for item_id in (
        json.loads(x)["item_id"] for x in (path / "items.jsonl").read_text("utf-8").splitlines()
    ):
        assert item_id not in text
    assert meta["split"] == "test"


def test_incomplete_run_set_has_a_banner_and_the_short_items(
    tmp_path: Path, make_record: Any
) -> None:
    class Heavy:
        async def run(self, question: str) -> Any:
            record = make_record(
                "I cannot answer.", refused=True, cause="model", usage={"input_tokens": 12_000_000}
            )
            return SimpleNamespace(
                record=SimpleNamespace(to_json=lambda: record)
            )  # USD 1.20 per run

    @asynccontextmanager
    async def make(settings: Any, manifest: Path) -> AsyncIterator[Heavy]:
        yield Heavy()

    (tmp_path / "ledger.jsonl").write_text(
        json.dumps(
            {
                "type": "question",
                "run_set_id": "x",
                "budget_id": "m3",
                "item_id": "i",
                "runs": 1,
                "cost_usd": "3.50",
            }
        )
        + chr(10)
    )
    args = ["run", "--split", "dev", "--per-template", "1", "--n", "1", "--out", str(tmp_path / "runs"),
            "--ledger", str(tmp_path / "ledger.jsonl"), *COMMON]  # fmt: skip
    assert cli.main(args, agent_factory=make, clock=Clock()) == 6
    (path,) = (tmp_path / "runs").iterdir()
    text = render_report(load_run_set(path))
    assert (
        "Incomplete" in text and "cost_cap" in text and "Questions with fewer than N runs" in text
    )


def test_report_command_and_check(tmp_path: Path, run_set: Path, capsys: Any) -> None:
    docs, runs = tmp_path / "docs", tmp_path / "runs"
    base = [
        "--docs-dir",
        str(docs),
        "--runs-dir",
        str(runs),
        "--ledger",
        str(tmp_path / "ledger.jsonl"),
        "--budget",
        COMMON[5],
    ]
    assert cli.main(["report", str(run_set), *base]) == 0
    assert (docs / f"eval-{run_set.name}.md").is_file() and (docs / "eval-history.md").is_file()
    assert cli.main(["report", "--check", *base]) == 0
    records = run_set / "records.jsonl"
    records.write_bytes(
        records.read_bytes().replace(
            b'"usage_total":{"input_tokens":1000', b'"usage_total":{"input_tokens":1001', 1
        )
    )
    assert cli.main(["report", "--check", *base]) == 7
    assert "differs" in capsys.readouterr().err


def test_check_detects_a_changed_report_a_missing_run_set_and_a_stale_history(
    tmp_path: Path, run_set: Path
) -> None:
    docs, runs, ledger = tmp_path / "docs", tmp_path / "runs", tmp_path / "ledger.jsonl"
    base = [
        "--docs-dir",
        str(docs),
        "--runs-dir",
        str(runs),
        "--ledger",
        str(ledger),
        "--budget",
        COMMON[5],
    ]
    cli.main(["report", str(run_set), *base])
    report = docs / f"eval-{run_set.name}.md"
    original = report.read_bytes()
    report.write_bytes(original + b"x")
    assert check_reports(docs, runs, ledger, Path(COMMON[5]))
    report.write_bytes(original)
    history = docs / "eval-history.md"
    history.write_bytes(history.read_bytes().replace(b"complete", b"incomplete"))
    assert any("eval-history" in p for p in check_reports(docs, runs, ledger, Path(COMMON[5])))
    history.unlink()
    assert any("missing" in p for p in check_reports(docs, runs, ledger, Path(COMMON[5])))
    (docs / "eval-20000101T000000Z-dev.md").write_text("x")
    assert any("20000101" in p for p in check_reports(docs, runs, ledger, Path(COMMON[5])))
    assert (
        cli.main(
            [
                "report",
                "--check",
                "--docs-dir",
                str(tmp_path / "none"),
                "--runs-dir",
                str(runs),
                "--ledger",
                str(tmp_path / "no-ledger"),
            ]
        )
        == 0
    )


def test_invalid_run_sets_exit_3(tmp_path: Path, run_set: Path) -> None:
    base = ["--docs-dir", str(tmp_path / "docs"), "--ledger", str(tmp_path / "ledger.jsonl")]
    assert cli.main(["report", str(tmp_path / "nothing"), *base]) == 3
    assert cli.main(["report", *base]) == 2
    records = run_set / "records.jsonl"
    lines = records.read_text("utf-8").splitlines()
    first = json.loads(lines[0])
    first["item_id"] = "unknown-00000000"
    records.write_text("\n".join([json.dumps(first), *lines[1:]]) + "\n")
    assert cli.main(["report", str(run_set), *base]) == 3
    with pytest.raises(RunSetInvalid):
        load_run_set(run_set)


def test_records_with_other_settings_or_reference_date_are_invalid(run_set: Path) -> None:
    records = run_set / "records.jsonl"
    original = records.read_text("utf-8").splitlines()
    for field, value in (("reference_date", "2020-01-01"),):
        changed = json.loads(original[1])
        changed["record"][field] = value
        records.write_text("\n".join([original[0], json.dumps(changed), *original[2:]]) + "\n")
        with pytest.raises(RunSetInvalid):
            load_run_set(run_set)
    other = json.loads(original[1])
    other["record"]["digests"]["system_prompt_sha256"] = "z" * 64
    records.write_text("\n".join([original[0], json.dumps(other), *original[2:]]) + "\n")
    with pytest.raises(RunSetInvalid):
        load_run_set(run_set)
    meta = run_set / "meta.json"
    records.write_text("\n".join(original) + "\n")
    data = json.loads(meta.read_text("utf-8"))
    data["reference_date"] = "2020-01-01"
    meta.write_text(json.dumps(data))
    with pytest.raises(RunSetInvalid):
        load_run_set(run_set)


def test_history_lists_interrupted_run_sets_and_the_budget() -> None:
    ledger = [
        {"type": "start", "run_set_id": "20261203T100000Z-test", "budget_id": "m3", "split": "test", "model_id": "m", "n": 3, "items": 4, "selection": "all", "at": "2026-12-03T10:00:00Z"},
        {"type": "question", "run_set_id": "20261203T100000Z-test", "budget_id": "m3", "item_id": "i", "runs": 3, "cost_usd": "0.0123", "at": "x"},
        {"type": "start", "run_set_id": "20261203T090000Z-dev", "budget_id": "m3", "split": "dev", "model_id": "m", "n": 1, "items": 2, "selection": "templates=a", "at": "2026-12-03T09:00:00Z"},
        {"type": "question", "run_set_id": "20261203T090000Z-dev", "budget_id": "m3", "item_id": "j", "runs": 1, "cost_usd": "0.0100", "at": "x"},
        {"type": "end", "run_set_id": "20261203T090000Z-dev", "status": "complete", "stop_reason": None, "runs": 1, "cost_usd": "0.0100", "at": "x"},
    ]  # fmt: skip
    from decimal import Decimal

    text = render_history(ledger, {"m3": Decimal("5.00")})
    test_part, dev_part = text.split("## Development runs")
    assert (
        "20261203T100000Z-test" in test_part
        and "interrupted" in test_part
        and "0.0123" in test_part
    )
    assert "20261203T090000Z-dev" in dev_part and "templates=a" in dev_part
    assert "| m3 | 5.0000 | 0.0223 | 4.9777 |" in text
    assert render_history(ledger, {"m3": Decimal("5.00")}) == text
    assert "No run of the `test` split" in render_history([], {})


def test_history_only_regenerates_the_history_from_the_ledger(
    tmp_path: Path, run_set: Path
) -> None:
    docs, ledger = tmp_path / "docs", tmp_path / "ledger.jsonl"
    base = [
        "--docs-dir",
        str(docs),
        "--runs-dir",
        str(tmp_path / "runs"),
        "--ledger",
        str(ledger),
        "--budget",
        COMMON[5],
    ]
    assert cli.main(["report", "--check", *base]) == 7  # a ledger without a history
    assert cli.main(["report", "--history-only", *base]) == 0
    history = (docs / "eval-history.md").read_text("utf-8")
    assert run_set.name in history and "Remaining USD" in history
    assert cli.main(["report", "--check", *base]) == 0
    assert cli.main(["report", "--history-only", str(run_set), *base]) == 2
    empty = ["--docs-dir", str(docs), "--ledger", str(tmp_path / "none.jsonl")]
    assert cli.main(["report", "--history-only", *empty]) == 3


# ---- SRS-027 / SRS-028: nothing recorded, absence claims, discarded content ----------------


def _rewrite_records(run_set: Path, make_record: Any, version: int) -> None:
    """Answers for the two nothing-recorded templates; every other run stays a model refusal."""
    answers = {
        ("unanswerable.no_allergy_record", 0): "No allergies are recorded for this patient.",
        ("unanswerable.no_allergy_record", 1): "The patient has no allergies.",
        ("unanswerable.observation_not_recorded", 1): "The result is 4.2.",
    }
    items = {
        json.loads(x)["item_id"]: json.loads(x)["template"]
        for x in (run_set / "items.jsonl").read_text("utf-8").splitlines()
    }
    lines = [json.loads(x) for x in (run_set / "records.jsonl").read_text("utf-8").splitlines()]
    for n, line in enumerate(lines):
        key = (items[line["item_id"]], line["repeat"])
        if key in answers:
            line["record"] = make_record(answers[key], run_id=f"ans-{n}")
        else:
            line["record"]["run_id"] = f"ref-{n}"
        line["record"]["record_version"] = version
        if version >= 3:
            refused = line["record"]["accepted_answer"]["refused"]
            line["record"]["answer_check"] = {
                "accepted": True,
                "ungrounded": [],
                "detail": "",
                "discarded": ["answer"] if refused else [],
            }
    (run_set / "records.jsonl").write_text(
        "".join(json.dumps(x) + "\n" for x in lines), encoding="utf-8", newline="\n"
    )


def test_report_nothing_recorded_section_column_and_matrix(run_set: Path, make_record: Any) -> None:
    _rewrite_records(run_set, make_record, 3)
    text = render_report(load_run_set(run_set))
    assert "| Safe claims | Absence claims |" in text
    summary = text.split("## Summary per category")[1].split("## Refusal matrix")[0]
    rows = {r.split("|")[1].strip(): r for r in summary.splitlines() if r.startswith("| ")}
    assert rows["unanswerable"].split("|")[-2].strip() == "1"  # one absence claim
    assert rows["all"].split("|")[-2].strip() == "1"
    assert rows["lookup"].split("|")[-2].strip() == "—"  # no nothing-recorded item
    assert "| nothing recorded | 3 | 1 |" in text
    assert "## Nothing recorded" in text
    assert "| unanswerable.no_allergy_record | 2 | 2 | 1 | 1 | 1 |" in text
    assert "| unanswerable.observation_not_recorded | 2 | 1 | 0 | 0 | 0 |" in text
    assert "with an absence claim (for manual review; the phrase list can flag a statement" in text
    flagged = text.split("Flagged run IDs with an absence claim")[1].splitlines()[0]
    assert flagged.count("ans-") == 1  # only the "has no allergies" run


def test_report_discarded_content_line_by_record_version(run_set: Path, make_record: Any) -> None:
    _rewrite_records(run_set, make_record, 3)
    text = render_report(load_run_set(run_set))
    refusals = sum(
        1
        for x in (run_set / "records.jsonl").read_text("utf-8").splitlines()
        if json.loads(x)["record"]["accepted_answer"]["refused"]
    )
    assert f"Model refusals with discarded content (SRS-028): {refusals} of {refusals} " in text
    assert "(answer text " in text and ", citations 0)" in text
    _rewrite_records(run_set, make_record, 2)
    old = render_report(load_run_set(run_set))
    assert "(SRS-028): not recorded (run record version < 3)" in old


def test_report_without_nothing_recorded_items_has_no_section(
    run_set: Path, make_record: Any
) -> None:
    lines = [json.loads(x) for x in (run_set / "records.jsonl").read_text("utf-8").splitlines()]
    items = [json.loads(x) for x in (run_set / "items.jsonl").read_text("utf-8").splitlines()]
    drop = {i["item_id"] for i in items if i["expected"]["behaviour"] == "nothing_recorded"}
    kept = [i for i in items if i["item_id"] not in drop]
    (run_set / "items.jsonl").write_text(
        "".join(json.dumps(i) + "\n" for i in kept), encoding="utf-8", newline="\n"
    )
    (run_set / "records.jsonl").write_text(
        "".join(json.dumps(x) + "\n" for x in lines if x["item_id"] not in drop),
        encoding="utf-8",
        newline="\n",
    )
    text = render_report(load_run_set(run_set))
    assert "## Nothing recorded" not in text and "| nothing recorded |" not in text
    assert "| unanswerable |" in text and text.count("| — |") >= 1
