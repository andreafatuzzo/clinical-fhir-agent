"""SRS-010: truncated lists state the total and the incompleteness."""

from __future__ import annotations

import pytest

BUILD = {
    "get_medications": "medication_request",
    "get_observations": "observation",
    "get_conditions": "condition",
    "get_allergies": "allergy",
    "get_encounters": "encounter",
}


def _fill(fake, make, tool, n):
    fake.add(make.patient("A"))
    build = getattr(make, BUILD[tool])
    fake.add(*(build(f"r{i:04d}", "A") for i in range(n)))


@pytest.mark.requirement("SRS-010")
def test_205_matches_across_pages_state_total_and_incomplete(fake, make):
    """205 observations (a second page): total 205, returned 50, complete false, message says so."""
    _fill(fake, make, "get_observations", 205)
    is_error, env = fake.call("get_observations", {"patient_id": "A"})
    assert not is_error and env["status"] == "ok"
    assert env["total"] == 205
    assert env["returned"] == 50 == len(env["items"]) == env["limit"]
    assert env["complete"] is False
    assert "205" in env["message"]
    assert len(fake.list_requests()) >= 2  # the second page was really fetched


@pytest.mark.requirement("SRS-010")
@pytest.mark.parametrize("tool", sorted(BUILD))
def test_every_list_tool_flags_truncation(fake, make, tool):
    """60 matches on one page: total 60, returned 50, complete false."""
    _fill(fake, make, tool, 60)
    _, env = fake.call(tool, {"patient_id": "A"})
    assert env["total"] == 60 and env["returned"] == 50
    assert env["complete"] is False
    assert "60" in env["message"]


@pytest.mark.requirement("SRS-010")
@pytest.mark.parametrize(("n", "complete"), [(0, True), (3, True), (50, True), (51, False)])
def test_boundary_around_the_limit(fake, make, n, complete):
    """At or under 50 the result is complete; 51 is not."""
    _fill(fake, make, "get_observations", n)
    _, env = fake.call("get_observations", {"patient_id": "A"})
    assert env["total"] == n
    assert env["returned"] == min(n, 50)
    assert env["complete"] is complete


@pytest.mark.requirement("SRS-010")
def test_search_patients_truncation_is_flagged(fake, make):
    """The same rule holds for search_patients (limit 50)."""
    fake.add(*(make.patient(f"p{i:03d}", given=f"G{i}") for i in range(55)))
    _, env = fake.call("search_patients", {"name": "Smith"})
    assert env["total"] == 55 and env["returned"] == 50
    assert env["complete"] is False


@pytest.mark.requirement("SRS-010")
def test_incomplete_list_holds_the_most_recent_items(fake, make):
    """Sorted most recent first before the cut: the newest observation is always returned."""
    fake.add(make.patient("A"))
    for i in range(60):
        fake.add(make.observation(f"o{i:02d}", "A", f"2000-01-{(i % 28) + 1:02d}T00:00:00+00:00"))
    fake.add(make.observation("newest", "A", "2030-01-01T00:00:00+00:00"))
    _, env = fake.call("get_observations", {"patient_id": "A"})
    assert env["items"][0]["reference"] == "Observation/newest"
