"""Cohort preflight, all-or-nothing load, verification and CLI.

Implements SRS-002 (preflight: nothing is sent unless every file matches the manifest and
carries the synthetic marker) and SRS-004 (load verification: per-type counts equal the
manifest). Design: docs/regulatory/architecture.md sections 4.1.4 to 4.1.6.

``uv run python -m fhir_agent.fhir.loader {check|load|verify} [--bundles-dir D] [--wait N]``
"""

from __future__ import annotations

import argparse
import json
import sys
import time
from collections.abc import Callable, Sequence
from dataclasses import dataclass
from pathlib import Path
from typing import Any

from fhir_agent.fhir.client import FhirClient, FhirSettings
from fhir_agent.fhir.errors import (
    CohortError,
    CohortRejectedError,
    FhirClientError,
    FhirHttpError,
    FhirUnavailableError,
    FileProblem,
    HostNotAllowedError,
    LoadError,
    ManifestError,
    ProblemKind,
)
from fhir_agent.fhir.manifest import (
    MANIFEST_FILE_NAME,
    Manifest,
    has_synthetic_marker,
    read_manifest,
    sha256_bytes,
)

__all__ = [
    "FileProblem",
    "LoadReport",
    "ProblemKind",
    "TypeCount",
    "VerificationReport",
    "check_cohort",
    "load_cohort",
    "main",
    "verify_cohort",
    "wait_for_server",
]


@dataclass(frozen=True)
class TypeCount:
    """Expected (manifest) and actual (server) number of resources of one type (SRS-004)."""

    resource_type: str
    expected: int
    actual: int

    @property
    def ok(self) -> bool:
        return self.expected == self.actual


@dataclass(frozen=True)
class VerificationReport:
    counts: tuple[TypeCount, ...]

    @property
    def ok(self) -> bool:
        return all(c.ok for c in self.counts)

    @property
    def mismatched_types(self) -> tuple[str, ...]:
        return tuple(c.resource_type for c in self.counts if not c.ok)


@dataclass(frozen=True)
class LoadReport:
    loaded: tuple[str, ...]
    verification: VerificationReport | None


def _bundle_problems(name: str, data: bytes) -> list[FileProblem]:
    """INVALID_BUNDLE and NOT_SYNTHETIC problems of one file (a bad digest is checked apart)."""
    try:
        bundle: Any = json.loads(data)
    except ValueError as exc:
        return [FileProblem(name, ProblemKind.INVALID_BUNDLE, f"not valid JSON: {exc}")]
    if (
        not isinstance(bundle, dict)
        or bundle.get("resourceType") != "Bundle"
        or bundle.get("type") != "transaction"
    ):
        return [FileProblem(name, ProblemKind.INVALID_BUNDLE, "not a Bundle of type transaction")]
    entries = bundle.get("entry", [])
    if not isinstance(entries, list):
        return [FileProblem(name, ProblemKind.INVALID_BUNDLE, "Bundle.entry is not a list")]
    problems: list[FileProblem] = []
    bad_requests: list[str] = []
    unmarked: list[str] = []
    for i, entry in enumerate(entries):
        resource = entry.get("resource") if isinstance(entry, dict) else None
        if not isinstance(resource, dict):
            bad_requests.append(f"entry[{i}] has no resource")
            continue
        ident = f"{resource.get('resourceType')}/{resource.get('id')}"
        request = entry.get("request")
        if (
            not isinstance(request, dict)
            or request.get("method") != "PUT"
            or request.get("url") != ident
        ):
            bad_requests.append(f"entry[{i}] ({ident}) request is not PUT {ident}")
        if not has_synthetic_marker(resource):
            unmarked.append(ident)
    if bad_requests:
        problems.append(
            FileProblem(
                name,
                ProblemKind.INVALID_BUNDLE,
                f"{len(bad_requests)} invalid entr{'y' if len(bad_requests) == 1 else 'ies'}; "
                f"first: {bad_requests[0]}",
            )
        )
    if unmarked:
        problems.append(
            FileProblem(
                name,
                ProblemKind.NOT_SYNTHETIC,
                f"{len(unmarked)} resource(s) without synthetic marker; first: {unmarked[0]}",
            )
        )
    return problems


def check_cohort(bundles_dir: Path, manifest: Manifest) -> tuple[FileProblem, ...]:
    """Preflight of every cohort file; reports every problem, no network (SRS-002)."""
    problems: list[FileProblem] = []
    listed = {b.file for b in manifest.bundles}
    if bundles_dir.is_dir():
        for path in sorted(bundles_dir.iterdir()):
            if path.name != MANIFEST_FILE_NAME and path.name not in listed:
                problems.append(
                    FileProblem(path.name, ProblemKind.UNLISTED, "not listed in the manifest")
                )
    for entry in manifest.bundles:
        path = bundles_dir / entry.file
        try:
            data = path.read_bytes()
        except OSError:
            problems.append(
                FileProblem(entry.file, ProblemKind.MISSING, "listed in the manifest, not found")
            )
            continue
        digest = sha256_bytes(data)
        if digest != entry.sha256:
            problems.append(
                FileProblem(
                    entry.file,
                    ProblemKind.DIGEST_MISMATCH,
                    f"sha256 {digest} differs from manifest {entry.sha256}",
                )
            )
        problems.extend(_bundle_problems(entry.file, data))
    return tuple(sorted(problems, key=lambda p: (p.file, p.kind.value)))


def verify_cohort(client: FhirClient, manifest: Manifest) -> VerificationReport:
    """Compare server counts with the manifest, per type, by equality (SRS-004)."""
    counts = tuple(
        TypeCount(rtype, expected, client.count(rtype))
        for rtype, expected in sorted(manifest.resource_counts.items())
    )
    return VerificationReport(counts)


def load_cohort(client: FhirClient, bundles_dir: Path, *, verify: bool = True) -> LoadReport:
    """Preflight, then POST every bundle in manifest order, then verify (SRS-002, SRS-004).

    Raises ``CohortRejectedError`` before any request if the preflight finds a problem.
    """
    manifest = read_manifest(bundles_dir / MANIFEST_FILE_NAME)
    problems = check_cohort(bundles_dir, manifest)
    if problems:
        raise CohortRejectedError(problems)
    loaded: list[str] = []
    for entry in manifest.bundles:
        bundle = json.loads((bundles_dir / entry.file).read_bytes())
        try:
            client.transaction(bundle)
        except FhirClientError as exc:
            raise LoadError(entry.file, exc) from exc
        loaded.append(entry.file)
    report = verify_cohort(client, manifest) if verify else None
    return LoadReport(tuple(loaded), report)


def wait_for_server(
    client: FhirClient,
    timeout_s: float,
    *,
    interval_s: float = 5.0,
    sleep: Callable[[float], None] = time.sleep,
    clock: Callable[[], float] = time.monotonic,
) -> None:
    """Poll ``capabilities()`` until it answers; ``FhirUnavailableError`` after the timeout."""
    deadline = clock() + timeout_s
    while True:
        try:
            client.capabilities()
            return
        except (FhirUnavailableError, FhirHttpError):
            if clock() >= deadline:
                raise
            sleep(interval_s)


# --------------------------------------------------------------------------- CLI

EXIT_OK, EXIT_UNEXPECTED, EXIT_REJECTED, EXIT_HOST, EXIT_SERVER, EXIT_VERIFY = 0, 1, 3, 4, 5, 6
_DEFAULT_BUNDLES = Path("data/bundles")


def _print_report(report: VerificationReport) -> None:
    for c in report.counts:
        status = "OK" if c.ok else "MISMATCH"
        print(f"{c.resource_type} expected={c.expected} actual={c.actual} {status}")


def _build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(prog="fhir_agent.fhir.loader", description=__doc__)
    parser.add_argument("command", choices=("check", "load", "verify"))
    parser.add_argument("--bundles-dir", type=Path, default=_DEFAULT_BUNDLES)
    parser.add_argument("--wait", type=float, default=0.0, metavar="SECONDS")
    return parser


def main(
    argv: Sequence[str] | None = None,
    *,
    client_factory: Callable[[], FhirClient] | None = None,
) -> int:
    """CLI entry point; returns the exit code (0 ok, 3 rejected, 4 host, 5 server, 6 verify)."""
    args = _build_parser().parse_args(argv)
    try:
        manifest = read_manifest(args.bundles_dir / MANIFEST_FILE_NAME)
        if args.command == "check":
            problems = check_cohort(args.bundles_dir, manifest)
            for p in problems:
                print(f"REJECTED {p.file} {p.kind}: {p.detail}", file=sys.stderr)
            return EXIT_REJECTED if problems else EXIT_OK
        factory = client_factory or (lambda: FhirClient(FhirSettings.from_env()))
        with factory() as client:
            if args.wait > 0:
                wait_for_server(client, args.wait)
            if args.command == "load":
                result = load_cohort(client, args.bundles_dir)
                print(f"loaded {len(result.loaded)} bundle(s)")
                report = result.verification
            else:
                report = verify_cohort(client, manifest)
            assert report is not None
            _print_report(report)
            return EXIT_OK if report.ok else EXIT_VERIFY
    except CohortRejectedError as exc:
        for p in exc.problems:
            print(f"REJECTED {p.file} {p.kind}: {p.detail}", file=sys.stderr)
        return EXIT_REJECTED
    except ManifestError as exc:
        print(f"ERROR manifest: {exc}", file=sys.stderr)
        return EXIT_REJECTED
    except HostNotAllowedError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return EXIT_HOST
    except LoadError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        if isinstance(exc.cause, HostNotAllowedError):
            return EXIT_HOST
        return EXIT_SERVER
    except FhirClientError as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return EXIT_SERVER
    except (CohortError, ValueError) as exc:
        print(f"ERROR {exc}", file=sys.stderr)
        return EXIT_UNEXPECTED


if __name__ == "__main__":
    sys.exit(main())
