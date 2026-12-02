# Software architecture

_Inspired by IEC 62304 §5.3–5.4. Version 0.3, 2026-12-02. Status: general architecture and Milestone 0 detailed design accepted by the project owner on 2026-12-02 (ADRs 0001–0004; §4.1 by merging pull request #1). Milestone 1 detailed design (§4.2, ADR 0005) accepted by the project owner on 2026-12-02, including SDK `mcp` 2.x, demographics-only overview, drop-and-report of other patients' resources, `patient_not_found`, limit 50 (OP-009) and `pydantic` as a direct dependency._

## Revision history

| Version | Date | Changes |
|---|---|---|
| 0.1 | 2026-12-02 | General architecture (§1–§3); ADRs 0001–0004 |
| 0.2 | 2026-12-02 | Milestone 0 detailed design (§4.1), SRS-001 to SRS-004 |
| 0.2.1 | 2026-12-02 | §4.1.2 N3: every normalized bundle is a transaction (Synthea writes the hospital and practitioner files as batch); N7: referential integrity on write enabled on the server |
| 0.2.2 | 2026-12-02 | §4.1.2: one Synthea generator thread, for byte-identical regeneration. Accepted by the project owner with pull request #1 |
| 0.3 | 2026-12-02 | Milestone 1 detailed design (§4.2), SRS-005 to SRS-011; ADR 0005; §1 module names `fhir_agent.tools` and `fhir_agent.mcp_server`. Accepted by the project owner on 2026-12-02 |

## 1. Overview

```
 Synthea (pinned version + seed) ── generated once
        ▼
 data/bundles/*.json + manifest  (committed, synthetic only)
        ▼  loader: digest + synthetic-marker check, all or nothing, count verification
 HAPI FHIR R4 server (Docker, localhost only)
        ▲  REST (allowlisted hosts only)
 fhir_agent.fhir        FHIR client (GET-only search for the tools)
 fhir_agent.tools       read-only, patient-scoped tools → result envelope with references
 fhir_agent.mcp_server  MCP server (official SDK) registering the seven tools
        ▲  MCP (stdio; in-process for tests)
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
- MCP tools as a pure layer with one result envelope; complete fetch, local count, fixed limit: [ADR 0005](../adr/0005-mcp-tool-layer-and-result-envelope.md) (proposed).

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

### 4.2 Milestone 1: MCP server (SRS-005 to SRS-011)

Decisions in [ADR 0005](../adr/0005-mcp-tool-layer-and-result-envelope.md): a pure tools layer over a GET-only FHIR interface, a thin MCP registration layer, one result envelope for every tool, complete fetch with local count and a fixed limit per tool. Cohort figures below were counted from `data/bundles/` on 2026-12-02 (largest per patient: 2,614 Observation, 248 MedicationRequest, 130 Encounter, 113 Condition, 12 AllergyIntolerance).

#### 4.2.1 Layout

| Path | Item | Content | SRS |
|---|---|---|---|
| `src/fhir_agent/fhir/client.py` | data | + `FhirReader` protocol, `SearchResult`, `FhirClient.search` (§4.2.3) | 005, 010, 011 |
| `src/fhir_agent/fhir/errors.py` | data | + `FhirTimeoutError`, `FhirResponseError`, `SearchLimitError` (§4.2.9) | 011 |
| `src/fhir_agent/tools/result.py` | agent | `ErrorCause`, `ToolError`, `ToolResult`, `error_from_exception`, `dumps` | 010, 011 |
| `src/fhir_agent/tools/scope.py` | agent | Patient ID validation, patient-reference check | 006 |
| `src/fhir_agent/tools/project.py` | agent | Element tables per resource type, `project`, `reference_of`, sort keys | 008, 009 |
| `src/fhir_agent/tools/clinical.py` | agent | The seven tool functions | 005–011 |
| `src/fhir_agent/mcp_server/server.py` | agent | `TOOL_NAMES`, `build_server`, registration, exception guard | 005 |
| `src/fhir_agent/mcp_server/descriptions.py` | agent | Tool descriptions and parameter descriptions (prompt surface, §4.2.8) | — |
| `src/fhir_agent/mcp_server/__main__.py` | agent | `python -m fhir_agent.mcp_server`: stdio server | 005 |

The MCP package is named `mcp_server`, not `mcp`, so that it is never confused with the SDK package `mcp`. `fhir_agent.tools` imports nothing from `mcp`; `fhir_agent.mcp_server` is the only module that does.

#### 4.2.2 Entry point and use by the agent (M2)

- `uv run python -m fhir_agent.mcp_server`: builds `FhirClient(replace(FhirSettings.from_env(), timeout_s=TOOL_TIMEOUT_S))` with `TOOL_TIMEOUT_S: Final = 30.0`, then `build_server(client).run()` (stdio is the SDK default transport). Logging goes to stderr only (stdout carries the protocol), level `WARNING`. Exit codes: 0 normal end, 2 usage, 4 host not allowed (the `HostNotAllowedError` message on stderr; the server does not start). No reachability check at start: each tool reports `unavailable` itself.
- `build_server(reader: FhirReader) -> MCPServer` is the single place where the tool set is defined; tests and the agent pass the reader they need.
- **Consumption, consistent with ADR 0002:** the M2 agent talks to the tools only through an MCP client session, the SDK's `mcp.Client`. In production and evaluation runs the agent launches the server as a stdio subprocess (`Client(StdioServerParameters(command=sys.executable, args=["-m", "fhir_agent.mcp_server"], env={"FHIR_BASE_URL": ...}))`, same interpreter as the agent; the SDK passes the subprocess only a safe subset of the environment, so `FHIR_BASE_URL` is passed explicitly); tests connect the same client in-process to the server object (`Client(build_server(reader))`, supported by `mcp` 2.x without a subprocess). Both paths go through the SDK's argument validation and the same serialization, so the agent and the evaluation see exactly what the requirement tests check. The agent loop is therefore asynchronous (anyio, as the SDK); details are M2 design.
- Tool functions are synchronous; the SDK runs them in a worker thread. The M2 agent executes tool calls one at a time (to be stated in the M2 design), so the shared `httpx.Client` is not used concurrently.

#### 4.2.3 SRS-005: read-only FHIR access

```python
SEARCH_PAGE_SIZE: Final = 200           # _count sent on the first page
SEARCH_MAX_MATCHES: Final = 5000        # ceiling per search (cohort maximum: 2,614)
@dataclass(frozen=True) class SearchResult:
    resource_type: str
    matches: tuple[JsonObject, ...]     # entry.resource with search.mode "match" or no mode, in server order
    included: tuple[JsonObject, ...]    # entry.resource with search.mode "include"
    pages: int
class FhirReader(Protocol):
    def search(self, resource_type: str, params: Sequence[tuple[str, str]]) -> SearchResult: ...
class FhirClient:   # existing class; satisfies FhirReader
    def search(self, resource_type: str, params: Sequence[tuple[str, str]], *,
               max_matches: int = SEARCH_MAX_MATCHES) -> SearchResult
```
- **Structural guarantee.** The tools layer and `build_server` are typed against `FhirReader`, whose only method is `search`; `transaction` (used only by the loader) is not reachable from a tool without a type error under `mypy --strict`. `search` builds every request with the literal method `"GET"`; it never takes a method, a URL path or an operation from its arguments. The path is always `[base]/<resource_type>` (`resource_type` checked against `^[A-Z][A-Za-z]+$`); `params` are passed as `httpx` query parameters (encoded, so a value cannot add a parameter) plus `_count=200`. Headers: `Accept: application/fhir+json`, `Cache-Control: no-cache` (results reflect the current server state, not HAPI's search cache).
- **Paging.** After each page, the `link` with `relation == "next"` (if any) is followed with GET. Its `url` must start with `<base>?` or `<base>/` (string prefix, after the host check of `_send`), else `FhirResponseError` (a next link cannot lead outside the FHIR base). A URL already visited, or more than `max_matches // SEARCH_PAGE_SIZE + 2` pages, → `FhirResponseError`. When the matches collected exceed `max_matches`, fetching stops with `SearchLimitError(resource_type, max_matches)`; no partial result is returned.
- **Page checks** (`FhirResponseError` naming the URL): body is a `Bundle` of `type` `searchset`; every entry has a `resource` object with `resourceType` and `id`; entries with `search.mode == "outcome"` are ignored; any other mode → error. `Bundle.total` is not used (§4.2.4).
- `_send` maps `httpx.TimeoutException` to `FhirTimeoutError` (subclass of `FhirUnavailableError`, so the loader's handling is unchanged) before the other `httpx.TransportError`s.

#### 4.2.4 SRS-010, SRS-011: result envelope

Every tool returns a `ToolResult`, sent over MCP as one text block containing `dumps(result)`: `json.dumps(result.to_json(), ensure_ascii=False, separators=(",", ":"))`, keys in the order below. The MCP `CallToolResult.is_error` is `True` exactly when `status` is `"error"`.

```json
{"tool": "get_observations", "status": "ok", "patient_id": "0049097a-…",
 "filters": {"category": "laboratory"},
 "total": 812, "returned": 50, "complete": false, "limit": 50, "excluded_other_patient": 0,
 "message": "…", "items": [{"reference": "Observation/…", "…": "…"}], "error": null}
```
```python
class ErrorCause(StrEnum): INVALID_ARGUMENT = "invalid_argument"; PATIENT_NOT_FOUND = "patient_not_found"
    UNAVAILABLE = "unavailable"; TIMEOUT = "timeout"; HTTP_ERROR = "http_error"
    INVALID_RESPONSE = "invalid_response"; HOST_NOT_ALLOWED = "host_not_allowed"
    TOO_MANY_MATCHES = "too_many_matches"; INTERNAL_ERROR = "internal_error"
@dataclass(frozen=True) class ToolError: cause: ErrorCause; detail: str; http_status: int | None = None
@dataclass(frozen=True) class ToolResult:
    tool: str; patient_id: str | None; filters: Mapping[str, str]
    items: tuple[JsonObject, ...]; total: int | None; limit: int
    excluded_other_patient: int = 0; error: ToolError | None = None
    # properties: status ("ok" | "error"), returned (len(items)), complete; to_json() -> JsonObject
def error_from_exception(exc: FhirClientError) -> ToolError
def dumps(result: ToolResult) -> str
```
- **Invariants** (checked in `__post_init__`, `ValueError` otherwise): `error is None` ⇔ status `ok`; on error `items == ()` and `total is None`; on ok `total >= len(items)` and `len(items) <= limit`. `complete = status == "ok" and total == returned`. An empty result is exactly `status "ok", total 0, items [], complete true` (SRS-011 "marked as such").
- **Error mapping** (`error_from_exception`, checked in this order): `HostNotAllowedError` → `host_not_allowed`; `FhirTimeoutError` → `timeout`; `FhirUnavailableError` → `unavailable` (connection refused, DNS, reset); `FhirHttpError` → `http_error` with `http_status` (a non-JSON 2xx body keeps today's `FhirHttpError(200, …)` and is reported as `http_error` 200); `FhirResponseError` → `invalid_response`; `SearchLimitError` → `too_many_matches`. `detail` is the exception message (at most 500 characters). Every failure of any request of a call (patient check, any page) gives an error result: never the items fetched so far.
- **Exception guard** (MCP layer): any other exception raised by a tool function is logged with its traceback to stderr and returned as an error result with cause `internal_error`, never as an empty result and never as an SDK error text.
- **`message`**: one sentence for the model, chosen by case: empty; complete; incomplete (states `returned` of `total`, the sort order, and the filters that would narrow the list); several patients (SRS-007, §4.2.6); excluded resources (§4.2.5); error (states the cause and that no data was retrieved, so the absence of data must not be inferred). Exact wording is written by the developer with the tool descriptions (§4.2.8); tests check the fields, not the wording.
- **Limits** (`limit` field): `search_patients` 50, `get_patient_overview` 1, every other tool 50. Items are sorted (§4.2.7) before the cut, so an incomplete list holds the most recent items.

#### 4.2.5 SRS-006: patient scoping

- Every tool except `search_patients` has a required parameter `patient_id: str`. A missing parameter is rejected by the SDK's schema validation (`is_error`, no FHIR request). The tools layer validates again (it is also called without MCP): after stripping one leading `Patient/` (the model may pass the item reference), the value must match the FHIR id pattern `^[A-Za-z0-9\-.]{1,64}$`; otherwise an `invalid_argument` result is returned **before any request**. Empty and blank strings are therefore rejected. `patient_id` in the envelope is the validated id.
- **Existence.** Each patient-scoped tool first runs `Patient?_id=<id>`; no match → error `patient_not_found` (not an empty result: "no such patient" must not read as "no allergies"). A returned Patient whose `id` differs is dropped like any foreign resource.
- **Post-filter.** Every match is kept only if its patient reference equals the string `Patient/<id>` exactly: element `subject.reference` for MedicationRequest, Observation, Condition, Encounter; `patient.reference` for AllergyIntolerance; `id` for Patient. Missing, absolute or other references are not equal and are dropped (fail closed). Dropped resources are not counted in `total`, never appear in `items`, and their number is reported in `excluded_other_patient` with a warning `message` and a log line on stderr (type and id only). Included resources (`Medication`) have no patient; they are only used through an in-scope MedicationRequest.

#### 4.2.6 SRS-007: `search_patients`

- Parameters: `name: str | None`, `birth_date: str | None`; at least one is required (`invalid_argument` otherwise). `name`: 1–100 characters, split on whitespace into at most 4 words, each sent as its own `name` parameter (FHIR AND). `birth_date`: `YYYY-MM-DD`, a real calendar date, sent as `birthdate=<value>` (same day).
- Query: `GET Patient?name=<w1>[&name=<w2>…][&birthdate=<d>]`. Matching is the FHIR `name` string search, done by the server: each word must match the **start** of some part of a name (family, given, prefix, suffix, text), case- and accent-insensitive. Synthea names carry digits (`Grady603`): the word `grady` matches. No fuzzy or phonetic matching.
- Items: every matching Patient (no patient post-filter applies), projected as in §4.2.7, sorted by `reference`. The tool never ranks or selects: with several matches, all are returned and `message` says that none has been chosen. No match → empty result (`ok`, `total 0`, `complete true`). The four fields of SRS-007 are `id`, `name` (the `name` array verbatim), `birthDate`, `gender`.

#### 4.2.7 SRS-008, SRS-009: per-tool queries and items

**Item rule (projection, never mapping).** An item is `{"reference": "<resourceType>/<id>", "id": <id>}` followed by the listed elements of the source resource, each copied as a whole JSON value (deep copy) under its FHIR element name, in the order of the table; absent elements are omitted (never `null`, never inferred). A choice element `x[x]` copies every key of the form `x` + uppercase letter (e.g. `valueQuantity`, `valueCodeableConcept`). No value is converted, rounded, reformatted, merged or derived; JSON numbers pass through Python's `json` (shortest round-trip representation; cohort values have at most 6 significant digits). `reference` is built from the resource's own `resourceType` and `id`, as stored on the server (SRS-008); a match of another resource type than the one queried → `invalid_response`.

| Tool | FHIR query (all GET; `patient=Patient/<id>`) | Filters (optional parameters) | Projected elements | Sort (desc., then `reference`) |
|---|---|---|---|---|
| `search_patients` | `Patient?name=…&birthdate=…` | §4.2.6 | `name`, `gender`, `birthDate` | `reference` asc. only |
| `get_patient_overview` | `Patient?_id=<id>` | none | `name`, `gender`, `birthDate`, `deceased[x]` | — |
| `get_medications` | `MedicationRequest?patient=…&_include=MedicationRequest:medication` | `status` → `status=` | `status`, `intent`, `category`, `medication[x]`, `authoredOn`, `dosageInstruction`, `reasonCode`, `reasonReference`; plus `resolvedMedication` | `authoredOn` |
| `get_observations` | `Observation?patient=…` | `code` → `code=`; `category` → `category=`; `date_from`/`date_to` → `date=ge…`/`date=le…` | `status`, `category`, `code`, `effective[x]`, `value[x]`, `dataAbsentReason`, `interpretation`, `referenceRange`, `component` | `effectiveDateTime`, else `effectivePeriod.start` |
| `get_conditions` | `Condition?patient=…` | `clinical_status` → `clinical-status=` | `clinicalStatus`, `verificationStatus`, `category`, `code`, `onset[x]`, `abatement[x]`, `recordedDate` | `onsetDateTime`, else `recordedDate` |
| `get_allergies` | `AllergyIntolerance?patient=…` | none | `clinicalStatus`, `verificationStatus`, `type`, `category`, `criticality`, `code`, `onset[x]`, `recordedDate`, `reaction` | `recordedDate` |
| `get_encounters` | `Encounter?patient=…` | `date_from`/`date_to` → `date=ge…`/`date=le…` | `status`, `class`, `type`, `period`, `reasonCode`, `reasonReference` | `period.start` |

- **Parameter validation** (`invalid_argument`, no request): `status` ∈ MedicationRequest status codes (`active`, `on-hold`, `cancelled`, `completed`, `entered-in-error`, `stopped`, `draft`, `unknown`); `clinical_status` ∈ (`active`, `recurrence`, `relapse`, `inactive`, `remission`, `resolved`); `category` ∈ FHIR observation categories (`social-history`, `vital-signs`, `imaging`, `laboratory`, `procedure`, `survey`, `exam`, `therapy`, `activity`); `code` matches `^([^|,\s]+\|)?[^|,\s]+$`, at most 200 characters (a bare code or `system|code`, e.g. `http://loinc.org|4548-4`); `date_from`, `date_to` are `YYYY-MM-DD` calendar dates with `date_from <= date_to`. The MCP layer declares the enumerations as `Literal` types, so the SDK also rejects them before the call. `filters` in the envelope echoes the validated non-null parameters.
- **Medications.** `medicationCodeableConcept` is copied as is. For `medicationReference` (`Medication/<id>`, 114 requests in the cohort), the Medication must be among the `included` resources; the item gets `"resolvedMedication": {"reference": "Medication/<id>", "code": <Medication.code verbatim>}`. A reference that is not literal `Medication/<id>` or not included → `invalid_response` for the whole call (fail closed: a medication list with an unnamed drug is incomplete).
- **Duplicates.** The same `reference` twice among the matches → `invalid_response` (a paging fault would otherwise inflate `total`).
- **Sort keys** (order only; the values returned stay the source strings): parsed with `datetime.fromisoformat`; a value without offset is taken as UTC; a missing or unparseable value sorts last. Ties → `reference` ascending. Result: deterministic order for a given server state.
- **Overview content.** `get_patient_overview` returns the Patient only (one item). It deliberately contains no counts or summaries: an aggregate is not a resource and could not be cited; the list tools give their own `total`.

#### 4.2.8 Tool registration and descriptions (prompt surface)

- `TOOL_NAMES: Final = ("search_patients", "get_patient_overview", "get_medications", "get_observations", "get_conditions", "get_allergies", "get_encounters")`; `build_server` registers exactly these with `MCPServer.add_tool(fn, name=..., description=..., annotations=ToolAnnotations(read_only_hint=True, destructive_hint=False, idempotent_hint=True, open_world_hint=False), structured_output=False)`. Each registered function has typed keyword parameters (descriptions via `Annotated[T, pydantic.Field(description=...)]`), returns `CallToolResult` (one `TextContent` with `dumps(result)`, `is_error` per §4.2.4), and closes over the `FhirReader`. No server `instructions` (the only system prompt is the agent's, M2).
- Descriptions and parameter descriptions are constants in `descriptions.py`, written by the developer (they are prompt text: tuned on the `dev` split only, frozen and hashed with the prompts at M3). Design intent for every tool description: what the tool returns and for one patient only; the parameters and how filters narrow a list; the envelope contract (read `status` first; `error` means no data was retrieved, not "none recorded"; when `complete` is false, say the list is partial or narrow the search); cite the item `reference` for every fact; values are as recorded, units included. `search_patients` adds: several matches are never resolved by the tool; the caller must not choose among them.

#### 4.2.9 Errors (`errors.py` additions)

`FhirTimeoutError(FhirUnavailableError)` (same constructor); `FhirResponseError(FhirClientError)` with attributes `url`, `detail` (response that is not a valid searchset, bad next link, page loop); `SearchLimitError(FhirClientError)` with attributes `resource_type`, `max_matches`. Messages name the URL or the resource type. The tools layer raises nothing for expected failures: it returns error results (§4.2.4).

#### 4.2.10 SOUP

- **`mcp`** (official MCP Python SDK), constraint `>=2.3,<3`, resolved 2.3.0 on 2026-12-02; MIT. Version 2 renamed `FastMCP` to `mcp.server.mcpserver.MCPServer`; the API used here (`MCPServer.add_tool`, `ToolAnnotations`, `CallToolResult`, `Client` with in-process and stdio servers) was checked against the 2.3.0 package. Upper bound because a major version renames APIs.
- **`pydantic`** becomes a direct dependency (`>=2.12`, the floor `mcp` itself requires; resolved 2.14.4) because the tool signatures use `pydantic.Field` for parameter descriptions.
- Notable transitive runtime packages of `mcp` 2.3.0: `mcp-types` 2.3.0 (protocol types), `anyio` (async runtime, runs sync tools in threads), `pydantic-core`, `jsonschema`, `httpx2`/`httpcore2` (the SDK's own HTTP client for its HTTP transports; a package distinct from `httpx`, so the §4.1.3 remark that `httpx` comes with the SDK no longer holds; `FhirClient` keeps `httpx`), `starlette`, `uvicorn`, `sse-starlette`, `python-multipart`, `pyjwt[crypto]`/`cryptography` (HTTP transports and auth, unused with stdio), `opentelemetry-api`, `pywin32` (Windows only). Their known anomalies are reviewed under OP-007.

#### 4.2.11 Test design

- **Unit tests** (developer, `tests/unit/`): `search` paging, next-link checks, page checks and the timeout mapping on `httpx.MockTransport`; `ToolResult` invariants and `dumps`; `error_from_exception`; patient-id and parameter validation; `project` per table row, including choice elements; sort keys; each tool's query parameters; `build_server` registration through an in-process `mcp.Client` (names, annotations, `is_error`, exception guard → `internal_error`).
- **Requirement tests** (evaluation engineer, `tests/requirements/agent/`, no server). Harness: a **recording fake FHIR server**, an `httpx.MockTransport` handler that records `(method, url)` of every request and answers from a small in-memory set of hand-written resources (searchset bundles; `_id`, `patient` and filter parameters honoured; `next` links when more than 200 matches), wrapped in `FhirClient(FhirSettings(), transport=…)`; tools are called through `mcp.Client(build_server(client))` in-process (via `anyio.run` in a sync helper), and the JSON text is parsed. Tests compute expectations from their own fixtures, never from `fhir_agent.tools`.
  - SRS-005: `list_tools` names equal the seven names; every tool called with valid arguments and with invalid ones (empty `patient_id`, bad date, unknown filter value, unknown patient) and with the fake answering 500 → every recorded request has method `GET`.
  - SRS-006: the fake answers a query for patient A with resources of A and B → only A's references are returned, `total` counts A's only, `excluded_other_patient` equals B's count; missing `patient_id` → `is_error` with no recorded request; `""` and `"  "` → `invalid_argument`, no recorded request.
  - SRS-007: two patients with the same family name → both returned with `id`, `name`, `birthDate`, `gender`; no match → `status ok`, `total 0`, `items []`, `complete true`.
  - SRS-008: for every tool, each item's `reference` equals `<resourceType>/<id>` of a resource the fake returned for that call, and `resolvedMedication.reference` of the included Medication.
  - SRS-010: 205 matches (crosses a page) → `total 205`, `returned 50`, `complete false`; 3 matches → `total 3`, `complete true`.
  - SRS-011: HTTP 500 → `http_error` with `http_status 500`; handler raising `httpx.ReadTimeout` → `timeout`; raising `httpx.ConnectError` → `unavailable`; failure on the second page → error, no items; successful empty search → empty result as defined in §4.2.4. Every error result has `is_error` true and `items []`.
- **System test** (evaluation engineer, `tests/system/`, `needs_fhir`): SRS-009 against the local HAPI server loaded with the cohort. For every patient and every tool (unfiltered calls, plus one call per filter parameter on one patient), through an in-process `mcp.Client` on a `FhirClient` from the environment: each item's `reference` is looked up in the committed bundles, and each projected element must equal the element of that bundle resource (JSON equality after `json.loads`; strings, including dates, compared exactly), `resolvedMedication.code` equal to the referenced Medication's `code`; for complete results the set of references equals the test's own selection from the bundles, and `total` equals its count. **The expected values are computed by the test from the committed bundle files, independently of the product's mapping code:** the test does not import `fhir_agent.tools` or `fhir_agent.fhir`'s parsing helpers; it reads the bundles with `json`, selects resources by type and patient reference itself, and holds its own copy of the element table of §4.2.7. A difference shows either a projection defect or a change made by the server to stored values (e.g. date or decimal representation), both of which SRS-009 must catch.
