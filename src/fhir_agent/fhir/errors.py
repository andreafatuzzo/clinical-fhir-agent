"""Exception types of the FHIR package (architecture.md section 4.1.7)."""

from __future__ import annotations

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
    """The configured FHIR host is not on the allowlist."""

    def __init__(self, host: str, message: str | None = None) -> None:
        self.host = host
        super().__init__(message or f"FHIR host not allowed: {host!r}")


class FhirUnavailableError(FhirClientError):
    """The FHIR server could not be reached."""


class FhirHttpError(FhirClientError):
    """The FHIR server answered with an HTTP error status."""

    def __init__(self, status: int, message: str) -> None:
        self.status = status
        super().__init__(message)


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
