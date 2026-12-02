"""SRS-011: empty result only for a successful empty search; failures name the cause."""

from __future__ import annotations

import httpx
import pytest

LIST_TOOLS = [
    "get_medications",
    "get_observations",
    "get_conditions",
    "get_allergies",
    "get_encounters",
]
ALL_CALLS = [
    ("search_patients", {"name": "Smith"}),
    ("get_patient_overview", {"patient_id": "A"}),
    *[(t, {"patient_id": "A"}) for t in LIST_TOOLS],
]


def _raise(exc):
    def handler(request):
        raise exc

    return handler


def _assert_error(is_error, env, cause):
    assert is_error is True
    assert env["status"] == "error"
    assert env["error"]["cause"] == cause
    assert env["items"] == []
    assert env["returned"] == 0
    assert env["complete"] is False
    assert env["total"] is None


@pytest.mark.requirement("SRS-011")
@pytest.mark.parametrize(("tool", "args"), ALL_CALLS)
def test_http_500_is_http_error_with_status(fake, make, tool, args):
    """HTTP 500 -> error http_error, http_status 500, no items."""
    fake.add(make.patient("A"))
    fake.fail_with = lambda req: httpx.Response(500, json={"resourceType": "OperationOutcome"})
    is_error, env = fake.call(tool, args)
    _assert_error(is_error, env, "http_error")
    assert env["error"]["http_status"] == 500


@pytest.mark.requirement("SRS-011")
@pytest.mark.parametrize(("tool", "args"), ALL_CALLS)
def test_timeout_is_timeout(fake, make, tool, args):
    """ReadTimeout -> error timeout, no items."""
    fake.add(make.patient("A"))
    fake.fail_with = _raise(httpx.ReadTimeout("slow"))
    is_error, env = fake.call(tool, args)
    _assert_error(is_error, env, "timeout")


@pytest.mark.requirement("SRS-011")
@pytest.mark.parametrize(("tool", "args"), ALL_CALLS)
def test_connection_refused_is_unavailable(fake, make, tool, args):
    """ConnectError -> error unavailable, no items."""
    fake.add(make.patient("A"))
    fake.fail_with = _raise(httpx.ConnectError("refused"))
    is_error, env = fake.call(tool, args)
    _assert_error(is_error, env, "unavailable")


@pytest.mark.requirement("SRS-011")
def test_failure_on_second_page_returns_no_partial_items(fake, make):
    """205 matches; request 3 (page 2) fails -> error, not the first page's items."""
    fake.add(make.patient("A"))
    fake.add(*(make.observation(f"o{i:03d}", "A") for i in range(205)))
    fake.fail_on_request_number = 3  # 1 patient check, 2 page one, 3 page two
    is_error, env = fake.call("get_observations", {"patient_id": "A"})
    _assert_error(is_error, env, "http_error")
    assert len(fake.requests) == 3


@pytest.mark.requirement("SRS-011")
def test_failure_of_the_patient_check_is_an_error(fake, make):
    """The existence check failing (request 1) is an error, never an empty list."""
    fake.add(make.patient("A"), make.allergy("al1", "A"))
    fake.fail_on_request_number = 1
    is_error, env = fake.call("get_allergies", {"patient_id": "A"})
    _assert_error(is_error, env, "http_error")


@pytest.mark.requirement("SRS-011")
def test_failure_of_the_list_query_after_a_good_patient_check(fake, make):
    """Request 2 (the list query) fails -> error, not 'no allergies'."""
    fake.add(make.patient("A"), make.allergy("al1", "A"))
    fake.fail_on_request_number = 2
    is_error, env = fake.call("get_allergies", {"patient_id": "A"})
    _assert_error(is_error, env, "http_error")


@pytest.mark.requirement("SRS-011")
@pytest.mark.parametrize("tool", LIST_TOOLS)
def test_successful_empty_search_is_an_empty_ok_result(fake, make, tool):
    """Known patient, no matching resource -> ok, total 0, items [], complete true."""
    fake.add(make.patient("A"))
    is_error, env = fake.call(tool, {"patient_id": "A"})
    assert is_error is False
    assert env["status"] == "ok"
    assert env["total"] == 0 and env["returned"] == 0
    assert env["items"] == []
    assert env["complete"] is True
    assert env["error"] is None


@pytest.mark.requirement("SRS-011")
@pytest.mark.parametrize("tool", ["get_patient_overview", *LIST_TOOLS])
def test_unknown_patient_is_not_found_and_not_empty(fake, make, tool):
    """Unknown patient -> error patient_not_found, never an empty ok result."""
    fake.add(make.patient("A"))
    is_error, env = fake.call(tool, {"patient_id": "ghost"})
    _assert_error(is_error, env, "patient_not_found")
