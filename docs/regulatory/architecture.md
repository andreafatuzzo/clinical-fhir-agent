# Software architecture

_Inspired by IEC 62304 §5.3–5.4. Version 0.2.2, 2026-12-02. Status: general architecture and Milestone 0 detailed design accepted by the project owner on 2026-12-02 (ADRs 0001–0004; §4.1 by merging pull request #1)._

## Revision history

| Version | Date | Changes |
|---|---|---|
| 0.1 | 2026-12-02 | General architecture (§1–§3); ADRs 0001–0004 |
| 0.2 | 2026-12-02 | Milestone 0 detailed design (§4.1), SRS-001 to SRS-004 |
| 0.2.1 | 2026-12-02 | §4.1.2 N3: every normalized bundle is a transaction (Synthea writes the hospital and practitioner files as batch); N7: referential integrity on write enabled on the server |
| 0.2.2 | 2026-12-02 | §4.1.2: one Synthea generator thread, for byte-identical regeneration. Accepted by the project owner with pull request #1 |

## 1. Overview

```
 Synthea (pinned version + seed) ── generated once
        ▼
 data/bundles/*.json + manifest  (committed, synthetic only)
        ▼  loader: digest + synthetic-marker check, all or nothing, count verification
 HAPI FHIR R4 server (Docker, localhost only)
        ▲  REST (allowlisted hosts only)
 fhir_agent.fhir      FHIR client and typed results
 fhir_agent.mcp       MCP server: read-only, domain-specific tools returning resource IDs
        ▲  MCP (stdio)
 fhir_agent.agent     tool-use loop + LLMProvider interface
                      → structured answer {answer, citations[], refused, refusal_reason}
        ▲
 fhir_agent_eval      oracle → golden datasets (dev/test by patient) → runner → scorers → report
```

## 2. Software items

| Item | Location | Content | Implemented by / verified by (`sdp.md` §3.1) |
|---|---|---|---|
| `data` | `data/`, `scripts/generate_cohort.py`, `src/fhir_agent/fhir/` | Cohort generation and normalization, bundles and manifest, FHIR client with host allowlist, loader | Developer / evaluation engineer |
| `agent` | `src/fhir_agent/` (except `fhir/`) | MCP server and tools, agent loop, LLM providers, prompts | Developer / evaluation engineer |
| `eval` | `src/fhir_agent_eval/`, `evals/` | Oracle, datasets, runner, scorers, statistics, reports | Evaluation engineer / developer |

The subpackage `fhir_agent.fhir` (FHIR client, manifest, normalization, loader) belongs to the `data` item, which owns SRS-001 to SRS-004, although it lives in the `fhir_agent` package: the MCP server of the `agent` item uses its client, so every request of the product passes the host allowlist (SRS-003).

## 3. Key design decisions

- Synthetic data only, from a pinned generator, served by a local FHIR server: [ADR 0001](../adr/0001-synthetic-data-and-local-fhir-server.md).
- Own agent loop behind an `LLMProvider` interface; structured final answer: [ADR 0002](../adr/0002-agent-loop-and-llm-provider.md).
- Evaluation built by an oracle over the data, split by patient, deterministic scoring first: [ADR 0003](../adr/0003-evaluation-design.md).
- Traceability gates in CI: [ADR 0004](../adr/0004-traceability-gates.md).

## 4. Detailed design

Added per milestone, one section per requirement, before implementation. Code cites the SRS ID it implements; JSON values below are typed `dict[str, Any]` (alias `JsonObject`), everything else is typed precisely (`mypy --strict`).

### 4.1 Milestone 0: synthetic cohort and loading (SRS-001 to SRS-004)

#### 4.1.1 Layout

| Path | Content | SRS |
|---|---|---|
| `data/synthea/cohort.json` | Generator configuration (single source for the script and the manifest) | 001 |
| `data/synthea/README.md` | How to obtain the jar and regenerate | 001 |
| `scripts/generate_cohort.py` | Runs Synthea, normalizes, writes bundles and manifest. In `scripts/` so that `mypy` and the traceability scan cover it | 001 |
| `data/bundles/` | `organizations.json`, `practitioners.json`, `patient-<uuid>.json` (×50), `manifest.json` | 001 |
| `src/fhir_agent/fhir/errors.py` | Exception types (§4.1.7) | 002, 003 |
| `src/fhir_agent/fhir/manifest.py` | Manifest model, deterministic JSON, digests, counts, synthetic marker | 001, 002 |
| `src/fhir_agent/fhir/normalize.py` | Synthea output → normalized bundles (pure, no I/O except reading the input folder) | 001 |
| `src/fhir_agent/fhir/client.py` | `FhirSettings`, `FhirClient` (httpx), host allowlist | 003 |
| `src/fhir_agent/fhir/loader.py` | Preflight, load, verification, CLI | 002, 004 |
| `docker-compose.yml`, `.github/workflows/ci.yml` | Local HAPI FHIR server; CI job `integration` (§4.1.8) | 004 |

#### 4.1.2 SRS-001: generation, normalization and manifest

**Configuration** `data/synthea/cohort.json` (keys in this order): `generator` {`name`: `"Synthea"`, `version`: `"4.0.0"`, `jar`: `"synthea-with-dependencies.jar"`, `jar_url`: the GitHub release URL, `jar_sha256`: lowercase hex, computed once by the developer and also recorded in `soup.md`}, `population`: 50, `seed`: 20261202, `clinician_seed`: 20261202, `reference_date`: `"2026-12-01"`, `properties`: Synthea property overrides, written explicitly even where equal to the default: `generate.only_alive_patients=true` (OP-005: 50 living patients; by default Synthea also exports the deceased patients met while generating), `generate.thread_pool_size=1` (with the default multi-threaded generator the output is not always byte-identical for the same seed: one patient's CarePlan activities differed in 2 of 4 regenerations; with one thread 4 of 4 runs were identical, measured 2026-12-02), `exporter.years_of_history=10`, `exporter.fhir.excluded_resources=Claim,ExplanationOfBenefit,Provenance,ImagingStudy,Media,SupplyDelivery`. `DocumentReference` is kept (clinical notes, needed for HAZ-006 at M4).

**`scripts/generate_cohort.py [--check]`**, run from `product/`:
1. Read the configuration; verify that `data/synthea/<jar>` exists and its SHA-256 equals `jar_sha256` (else exit 3, message gives `jar_url`); verify `java -version` runs (else exit 4).
2. In a `tempfile.TemporaryDirectory`, run `java -jar <jar> -p <population> -s <seed> -cs <clinician_seed> -r <YYYYMMDD> --exporter.baseDirectory=<tmp>/ --<key>=<value>...` (properties in file order) with `cwd=<tmp>`; non-zero exit → exit 5 with the last 20 lines of stderr.
3. `normalize_synthea_output(<tmp>/fhir)`; `NormalizationError` → exit 6. The number of patient bundles must equal `population` (else exit 6).
4. Without `--check`: delete `data/bundles/*.json`, write the normalized files and `manifest.json`. With `--check`: write nothing, compare bytes with the committed files and the manifest, list differing or missing files, exit 7 if any (reproducibility check, run by hand: CI has no Java).
Exit 0 on success, 2 on usage error (argparse).

**Normalization** (`normalize.py`), deterministic and fail-closed. Purpose: HAPI assigns load-order-dependent IDs to `POST` entries; resource IDs are the citation keys of the agent and of the golden answers, so they must be the Synthea UUIDs.
- N1 *Files.* Read only `<tmp>/fhir/*.json`, sorted by name. `hospitalInformation*.json` → `organizations.json`, `practitionerInformation*.json` → `practitioners.json` (exactly one of each), any other file must contain exactly one `Patient` → `patient-<Patient.id>.json`. No person names in file names.
- N2 *IDs.* Every `entry.fullUrl` must be `urn:uuid:<uuid>`; set `resource.id = <uuid>` (an existing different `id` is an error). `(resourceType, id)` must be unique across the cohort.
- N3 *Requests.* Replace every `entry.request` with `{"method": "PUT", "url": "<Type>/<id>"}` (drops `ifNoneExist`). `fullUrl` stays `urn:uuid:<uuid>`. Set `Bundle.type` to `transaction` in every output bundle (Synthea writes the hospital and practitioner files as `batch`; with PUT entries and literal references the transaction is equivalent and atomic per bundle).
- N4 *References.* Build two indexes over all input bundles first: `urn:uuid:<uuid>` → `<Type>/<uuid>`, and `(Type, identifier.system, identifier.value)` → `<Type>/<id>`. Walk every resource recursively and rewrite each **string** value of a key `reference`: `urn:uuid:…` via the first index; conditional `<Type>?identifier=<system>|<value>` via the second (exactly one match); an existing `<Type>/<id>` must resolve in the cohort; `#…` (contained) is kept. Anything else (no match, several matches, absolute URL) is a `NormalizationError` naming file, resource and reference. Result: only literal references inside the cohort, so loading needs no server-side search and the eval oracle can resolve references from the files alone.
- N5 *Synthetic marker* (used by SRS-002). Append to `resource.meta.security` (create `meta`/`security` if absent, do not duplicate) the coding `SYNTHETIC_MARKER = {"system": "http://terminology.hl7.org/CodeSystem/v3-ActReason", "code": "HTEST", "display": "test health data"}`.
- N6 *Serialization* (`dump_json`, shared with the manifest): `json.dumps(obj, indent=2, ensure_ascii=False) + "\n"`, UTF-8, LF, key order as produced (Synthea output is byte-stable for a fixed seed and reference date). Digests are of these bytes; `.gitattributes` (`eol=lf`) keeps them identical on Windows and Linux. Add `data/bundles/*.json linguist-generated=true` so review diffs collapse.
- N7 *Load order.* `organizations.json`, `practitioners.json`, then patient files by name; the manifest lists bundles in this order and the loader follows it (literal references require their targets to exist: the local server runs with `hapi.fhir.enforce_referential_integrity_on_write: true`, set explicitly in `docker-compose.yml` and in the CI service because the image default is false, so a dangling reference or a wrong order fails the load).

**Manifest** `data/bundles/manifest.json` (no timestamps, so regeneration is byte-identical):
```json
{
  "schema_version": 1,
  "generator": {"name": "Synthea", "version": "4.0.0", "jar_sha256": "…"},
  "seed": 20261202,
  "clinician_seed": 20261202,
  "reference_date": "2026-12-01",
  "configuration": {"population": 50, "properties": {"…": "…"},
                    "arguments": ["-p", "50", "…"], "normalization_version": 1},
  "resource_counts": {"AllergyIntolerance": 0, "…": 0},
  "bundles": [{"file": "organizations.json", "sha256": "…", "resource_counts": {"Location": 0, "Organization": 0}}]
}
```
`arguments` is the Synthea argument list without `--exporter.baseDirectory`. `resource_counts` keys are sorted; the top-level counts equal the sum over `bundles`. Counts are of `entry[].resource.resourceType` (the Bundle itself is not counted).

**`manifest.py` interface:**
```python
MANIFEST_FILE_NAME: Final = "manifest.json"
SYNTHETIC_MARKER: Final[Mapping[str, str]]
@dataclass(frozen=True) class GeneratorInfo: name: str; version: str; jar_sha256: str
@dataclass(frozen=True) class BundleFile: file: str; sha256: str; resource_counts: Mapping[str, int]
@dataclass(frozen=True) class Manifest: schema_version: int; generator: GeneratorInfo; seed: int;
    clinician_seed: int; reference_date: datetime.date; configuration: Mapping[str, Any];
    resource_counts: Mapping[str, int]; bundles: tuple[BundleFile, ...]
def dump_json(obj: object) -> bytes
def sha256_bytes(data: bytes) -> str          # lowercase hex
def sha256_file(path: Path) -> str
def count_resources(bundle: Mapping[str, Any]) -> dict[str, int]
def has_synthetic_marker(resource: Mapping[str, Any]) -> bool   # system and code match; display ignored
def build_manifest(files: Mapping[str, bytes], *, generator: GeneratorInfo, seed: int,
    clinician_seed: int, reference_date: datetime.date, configuration: Mapping[str, Any]) -> Manifest
def manifest_to_bytes(manifest: Manifest) -> bytes
def read_manifest(path: Path) -> Manifest     # ManifestError: missing, invalid JSON, missing field, wrong type
```
`normalize.py`: `def normalize_synthea_output(fhir_dir: Path) -> dict[str, JsonObject]` (file name → bundle, in load order; raises `NormalizationError`).

#### 4.1.3 SRS-003: FHIR client and host allowlist

```python
DEFAULT_BASE_URL: Final = "http://localhost:8080/fhir"
DEFAULT_ALLOWED_HOSTS: Final = frozenset({"localhost", "127.0.0.1", "hapi"})  # "hapi": compose service
@dataclass(frozen=True) class FhirSettings:
    base_url: str = DEFAULT_BASE_URL; allowed_hosts: frozenset[str] = DEFAULT_ALLOWED_HOSTS
    timeout_s: float = 120.0
    @classmethod def from_env(cls, environ: Mapping[str, str] | None = None) -> FhirSettings
class FhirClient:   # context manager; close()
    def __init__(self, settings: FhirSettings | None = None, *,
                 transport: httpx.BaseTransport | None = None) -> None
    def capabilities(self) -> JsonObject                    # GET [base]/metadata
    def transaction(self, bundle: Mapping[str, Any]) -> JsonObject  # POST [base]
    def count(self, resource_type: str) -> int              # GET [base]/<Type>?_summary=count → Bundle.total
```
- `from_env` reads only `FHIR_BASE_URL` (default above). The allowlist is **not** configurable from the environment: adding a host is a reviewed code change (fail closed against misuse).
- The constructor parses `base_url` (`httpx.URL`); a scheme other than `http`/`https` or an empty host → `ValueError`; a host not in `allowed_hosts` (exact match after lowercasing; no suffix or wildcard matching) → `HostNotAllowedError`. Nothing is sent.
- Every request goes through one private method that re-checks the host of the final absolute URL before calling `httpx.Client.send` (covers absolute URLs such as paging links at M1). `follow_redirects=False`, so a redirect cannot reach another host.
- `HostNotAllowedError(host, allowed)`: message `FHIR host '<host>' is not in the allowlist (127.0.0.1, hapi, localhost); request refused`; attribute `host`.
- Headers: `Accept` and `Content-Type: application/fhir+json`; `count` also sends `Cache-Control: no-cache` so HAPI does not serve a cached search total. `resource_type` must match `^[A-Z][A-Za-z]+$` (else `ValueError`).
- Errors: `httpx.TransportError` (including timeouts) → `FhirUnavailableError(url)`; status ≥ 400 → `FhirHttpError(status_code, url, detail)` with `detail` = OperationOutcome diagnostics, at most 500 characters.
- `transport` is for tests (`httpx.MockTransport`): no network, no server. M1 adds read/search methods to this class.

**SOUP:** `httpx` (runtime dependency, added by the developer with `/add-dependency`, row in `soup.md`). Chosen because it has a synchronous client with explicit timeouts, ships type hints, provides `MockTransport` for network-free tests, and is already a dependency of the `mcp` and `anthropic` SDKs planned for M1–M2, so it adds no extra package to the runtime. Everything else in §4.1 uses the standard library.

#### 4.1.4 SRS-002: preflight and all-or-nothing load

`ProblemKind` and `FileProblem` are defined in `errors.py` (needed by `CohortRejectedError`, §4.1.7; avoids a circular import) and re-exported by `loader.py`.

```python
class ProblemKind(StrEnum): UNLISTED; MISSING; DIGEST_MISMATCH; INVALID_BUNDLE; NOT_SYNTHETIC
@dataclass(frozen=True) class FileProblem: file: str; kind: ProblemKind; detail: str
def check_cohort(bundles_dir: Path, manifest: Manifest) -> tuple[FileProblem, ...]   # no network
def load_cohort(client: FhirClient, bundles_dir: Path, *, verify: bool = True) -> LoadReport
@dataclass(frozen=True) class LoadReport: loaded: tuple[str, ...]; verification: VerificationReport | None
```
`check_cohort` checks **every** file and reports **every** problem (sorted by file, then kind), never stopping at the first:
- `UNLISTED`: any directory entry of `bundles_dir` other than `manifest.json` that the manifest does not list (no content check on it);
- `MISSING`: listed but absent;
- `DIGEST_MISMATCH`: SHA-256 of the file bytes ≠ manifest;
- `INVALID_BUNDLE`: not JSON, not a `Bundle` of type `transaction`, or an entry whose `request` is not `PUT <Type>/<id>` matching its resource;
- `NOT_SYNTHETIC`: at least one `entry.resource` without the synthetic marker (`has_synthetic_marker`); `detail` gives the number of such resources and the first `<Type>/<id>`.

A file failing the digest is still parsed, so a tampered file reports all its problems. `load_cohort` reads `bundles_dir/manifest.json` (`ManifestError` propagates), runs `check_cohort`, and if any problem exists raises `CohortRejectedError(problems)` **before creating any request**. Otherwise it POSTs each bundle as one transaction, sequentially, in manifest order. A server error on bundle *k* raises `LoadError(file, cause)`; bundles 1..*k*−1 stay loaded (HAPI transactions are atomic per bundle only); the operator resets the server (`docker compose down`) and the verification of SRS-004 would fail anyway. Because every entry is a `PUT` with a fixed ID, loading the same cohort twice is idempotent (same IDs, same counts).

#### 4.1.5 SRS-004: load verification

```python
@dataclass(frozen=True) class TypeCount: resource_type: str; expected: int; actual: int  # .ok
@dataclass(frozen=True) class VerificationReport: counts: tuple[TypeCount, ...]  # .ok, .mismatched_types
def verify_cohort(client: FhirClient, manifest: Manifest) -> VerificationReport
```
For each type in `manifest.resource_counts` (sorted), `client.count(type)`; all types are queried even after a mismatch. `ok` only if `actual == expected` for every type: equality, not "at least", so a pre-populated server also fails. Types absent from the manifest are not queried. `verify_cohort` does not raise on a mismatch (it returns the report); it raises the client errors of §4.1.3.

#### 4.1.6 Loader CLI

`uv run python -m fhir_agent.fhir.loader {check|load|verify} [--bundles-dir data/bundles] [--wait SECONDS]`
- `check`: preflight only, no network. `load`: preflight, load, then verify (SRS-004 is part of every load). `verify`: verification only.
- `--wait N` (load/verify): poll `capabilities()` every 5 s until it answers or N seconds pass (`FhirUnavailableError`); default 0. Needed because HAPI takes about a minute to start and the image has no shell for a health check.
- Output: one line per problem `REJECTED <file> <kind>: <detail>` on stderr; one line per type `<Type> expected=<n> actual=<m> OK|MISMATCH` on stdout.
- Exit codes: 0 success; 1 unexpected error; 2 usage; 3 cohort rejected or manifest invalid (nothing loaded); 4 host not allowed; 5 server unavailable or HTTP error (the load may be partial); 6 verification failed.

#### 4.1.7 Errors (`errors.py`)

`FhirClientError` ← `HostNotAllowedError`, `FhirUnavailableError`, `FhirHttpError`. `CohortError` ← `ManifestError`, `NormalizationError`, `CohortRejectedError` (attribute `problems: tuple[FileProblem, ...]`), `LoadError` (attributes `file`, `cause`). Messages always name the file, host or type concerned.

#### 4.1.8 Infrastructure: HAPI FHIR locally and in CI

`docker-compose.yml`: service `hapi`, image `hapiproject/hapi:v8.12.0-2@sha256:0ff86aac4c7bd13a1ee226444a70263bb46ed1c28ef543c30a44f865b80ca04e` (also in `soup.md`), `ports: ["127.0.0.1:8080:8080"]`, environment `hapi.fhir.fhir_version: R4` and `hapi.fhir.client_id_strategy: ALPHANUMERIC` (accepts client-assigned UUID IDs on `PUT`; stated explicitly although it is the default; the developer checks both keys against the image's `application.yaml`). Database: the image's default container-local H2; `docker compose down` discards it, which is the reset procedure. Local use: `docker compose up -d`, then `loader load --wait 180`, then `uv run pytest -m needs_fhir`.

CI: new job `integration` in `ci.yml`, parallel to `checks`, same checkout/setup-uv/`uv sync --locked` steps. `services.hapi` with the same pinned image, ports `127.0.0.1:8080:8080` (plain `8080:8080` is acceptable on the ephemeral runner if the runner rejects the address) and the same two variables. Job env `FHIR_BASE_URL=http://localhost:8080/fhir`, `FHIR_REQUIRED=1`. Steps: `uv run python -m fhir_agent.fhir.loader load --wait 300`, then `uv run pytest -m needs_fhir`.

#### 4.1.9 Test design

- **Shared fixtures** (developer, `tests/conftest.py`, infrastructure only, no requirement marker): a `pytest_collection_modifyitems` hook probes `capabilities()` once (client from `FhirSettings.from_env()`, `timeout_s=5`) when any collected test has `needs_fhir`. Unreachable or HTTP error → those tests are skipped with the URL in the reason, unless `FHIR_REQUIRED=1`, in which case the session fails (CI never skips silently). A `HostNotAllowedError` always fails the session. Fixtures: `fhir_client` (from env) and `bundles_dir` (`<repo>/data/bundles`, located from the conftest path). The conftest never loads data.
- **Requirement tests** (evaluation engineer, `tests/requirements/data/`, no server): SRS-001 on the committed `data/bundles/` with the test's own JSON counting and hashing (not `count_resources`/`sha256_file`); SRS-002 on small hand-built bundles in `tmp_path` with a manifest from `build_manifest`, a `FhirClient` on `httpx.MockTransport` recording requests: clean cohort → one POST per bundle in manifest order; modified, unlisted and unmarked bundle (manifest digest recomputed so only the marker check fails) → `CohortRejectedError` naming the file and kind, zero recorded requests; SRS-003 with `MockTransport` for `localhost`, `127.0.0.1`, `hapi` (request reaches the transport) and for public hosts such as `hapi.fhir.org` (`HostNotAllowedError`, `exc.host` and message name the host, zero recorded requests).
- **System test** (evaluation engineer, `tests/system/`, `needs_fhir`): SRS-004. *Empty-server precondition:* the CI job `integration` starts a fresh service container, so the server holds nothing before the first load; locally, run `docker compose down -v` before `up`. The test does not rely on it silently: count **equality** fails on any resource not in the cohort. Steps: `load_cohort` (idempotent) → verification counts equal the manifest; DELETE (with `httpx` directly: `FhirClient` has no write method other than `transaction`) one resource with no incoming references (e.g. an `Immunization`; HAPI refuses with 409 to delete a referenced resource) → `verify_cohort` not ok and `mismatched_types == ("Immunization",)`; restore it by `PUT` from its bundle in a `finally` block and re-verify, so later `needs_fhir` tests see the full cohort.
- **Unit tests** (developer, `tests/unit/`): normalization rules N1–N7 on small fixtures, manifest round trip, client error mapping, CLI exit codes.
