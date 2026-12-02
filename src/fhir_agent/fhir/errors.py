"""Exception types of the FHIR package (architecture.md section 4.1.7)."""

from __future__ import annotations

from collections.abc import Iterable
from dataclasses import dataclass
from enum import StrEnum


class ProblemKind(StrEnum):
    """Kinds of cohort file problems found by the preflight check (SRS-002).

    Defined here (not in loader.py) so that ``CohortRejectedError`` can refer to it
    without a circular import; the loader re-exports it.
    """

    UNLISTED = "UNLISTED"
    MISSING = "MISSING"
    DIGEST_MISMATCH = "DIGEST_MISMATCH"
    INVALID_BUNDLE = "INVALID_BUNDLE"
    NOT_SYNTHETIC = "NOT_SYNTHETIC"


@dataclass(frozen=True)
class FileProblem:
    """One problem of one cohort file."""

    file: str
    kind: ProblemKind
    detail: str


class FhirClientError(Exception):
    """Base class of FHIR client errors."""


class HostNotAllowedError(FhirClientError):
    """The configured FHIR host is not on the allowlist (SRS-003)."""

    def __init__(self, host: str, allowed: Iterable[str]) -> None:
        self.host = host
        self.allowed = tuple(sorted(allowed))
        super().__init__(
            f"FHIR host '{host}' is not in the allowlist ({', '.join(self.allowed)}); "
            "request refused"
        )


class FhirUnavailableError(FhirClientError):
    """The FHIR server could not be reached."""

    def __init__(self, url: str, cause: BaseException | None = None) -> None:
        self.url = url
        suffix = f": {cause}" if cause is not None else ""
        super().__init__(f"FHIR server unavailable at {url}{suffix}")


class FhirTimeoutError(FhirUnavailableError):
    """The FHIR server did not answer in time (SRS-011)."""


class FhirHttpError(FhirClientError):
    """The FHIR server answered with an HTTP error status."""

    def __init__(self, status_code: int, url: str, detail: str) -> None:
        self.status_code = status_code
        self.url = url
        self.detail = detail
        super().__init__(f"FHIR server answered {status_code} for {url}: {detail}")


class FhirResponseError(FhirClientError):
    """A response is not a valid searchset, a next link is unsafe, or paging loops (SRS-005)."""

    def __init__(self, url: str, detail: str) -> None:
        self.url = url
        self.detail = detail
        super().__init__(f"invalid FHIR response for {url}: {detail}")


class SearchLimitError(FhirClientError):
    """A search matched more resources than the ceiling; no partial result (SRS-010)."""

    def __init__(self, resource_type: str, max_matches: int) -> None:
        self.resource_type = resource_type
        self.max_matches = max_matches
        super().__init__(f"search for {resource_type} matched more than {max_matches} resources")


class CohortError(Exception):
    """Base class of cohort errors."""


class ManifestError(CohortError):
    """The manifest is missing, not valid JSON, or has a missing or mistyped field."""


class NormalizationError(CohortError):
    """Synthea output does not satisfy the normalization rules (fail closed)."""


class CohortRejectedError(CohortError):
    """The preflight check found problems; nothing was loaded."""

    def __init__(self, problems: tuple[FileProblem, ...]) -> None:
        self.problems = problems
        lines = "; ".join(f"{p.file} {p.kind}: {p.detail}" for p in problems)
        super().__init__(f"cohort rejected ({len(problems)} problem(s)): {lines}")


class LoadError(CohortError):
    """A bundle could not be loaded."""

    def __init__(self, file: str, cause: BaseException) -> None:
        self.file = file
        self.cause = cause
        super().__init__(f"loading {file} failed: {cause}")
