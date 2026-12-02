"""SRS-007: search_patients returns every match with four fields and never picks one."""

from __future__ import annotations

import pytest


@pytest.mark.requirement("SRS-007")
def test_same_family_name_returns_both_with_four_fields(fake, make):
    """Two Smiths: both returned, each with id, name, birthDate, gender; nothing chosen."""
    p1 = make.patient("p1", family="Smith", given="Ann", birth="1970-01-02")
    p2 = make.patient("p2", family="Smith", given="Bob", birth="1985-06-07")
    p2["gender"] = "male"
    fake.add(p1, p2, make.patient("p3", family="Jones"))
    is_error, env = fake.call("search_patients", {"name": "Smith"})
    assert not is_error and env["status"] == "ok"
    assert env["total"] == 2 and env["returned"] == 2 and env["complete"] is True
    by_id = {i["id"]: i for i in env["items"]}
    assert set(by_id) == {"p1", "p2"}
    for src in (p1, p2):
        item = by_id[src["id"]]
        assert item["reference"] == f"Patient/{src['id']}"
        assert item["name"] == src["name"]
        assert item["birthDate"] == src["birthDate"]
        assert item["gender"] == src["gender"]
    assert env["message"]


@pytest.mark.requirement("SRS-007")
def test_birth_date_narrows_but_never_selects(fake, make):
    """Same family name and same birth date: still both; with a differing date: one."""
    fake.add(
        make.patient("p1", given="Ann", birth="1970-01-02"),
        make.patient("p2", given="Bob", birth="1970-01-02"),
        make.patient("p3", given="Cy", birth="1999-09-09"),
    )
    _, env = fake.call("search_patients", {"name": "Smith", "birth_date": "1970-01-02"})
    assert sorted(i["id"] for i in env["items"]) == ["p1", "p2"]
    _, only = fake.call("search_patients", {"birth_date": "1999-09-09"})
    assert [i["id"] for i in only["items"]] == ["p3"]


@pytest.mark.requirement("SRS-007")
def test_no_match_is_an_empty_ok_result_that_says_so(fake, make):
    """No match: status ok, total 0, items [], complete true, message present."""
    fake.add(make.patient("p1"))
    is_error, env = fake.call("search_patients", {"name": "Nobody"})
    assert not is_error
    assert env["status"] == "ok"
    assert env["total"] == 0 and env["returned"] == 0
    assert env["items"] == []
    assert env["complete"] is True
    assert env["error"] is None
    assert env["message"]


@pytest.mark.requirement("SRS-007")
def test_search_without_criteria_is_rejected_without_request(fake):
    """No name and no birth date cannot list the whole server."""
    is_error, _ = fake.call("search_patients", {})
    assert is_error
    assert fake.requests == []
