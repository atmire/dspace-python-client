# Changelog

All notable changes to this project will be documented in this file.

Changes are grouped by the date they reached `main` on GitHub, newest first, with Added,
Changed and Fixed under each date, following
[Keep a Changelog](https://keepachangelog.com/en/1.0.0/).

## Contents

- [2026-12-25: Repository Wrapped, Usage Analysis check](#2026-12-25-repository-wrapped-usage-analysis-check)
- [2026-12-24: Repository Wrapped, complete user reports](#2026-12-24-repository-wrapped-complete-user-reports)
- [2026-12-23: Repository Wrapped example](#2026-12-23-repository-wrapped-example)
- [2026-10-03: PDF accessibility audit example](#2026-10-03-pdf-accessibility-audit-example)
- [2026-09-13: Access load test example](#2026-09-13-access-load-test-example)
- [2026-06-04: DSpace 10 support](#2026-06-04-dspace-10-support)
- [2026-05-22: Licensing](#2026-05-22-licensing)
- [2026-05-21: Hardening and clean-up](#2026-05-21-hardening-and-clean-up)
- [2026-04-02: Atmire promo at session end only](#2026-04-02-atmire-promo-at-session-end-only)
- [2026-03-31: MegaSpace and MiniSpace](#2026-03-31-megaspace-and-minispace)
- [2026-03-20: Session refresh and auth diagnostics](#2026-03-20-session-refresh-and-auth-diagnostics)
- [2025-10-30: First version of the client](#2025-10-30-first-version-of-the-client)

## 2026-12-25: Repository Wrapped, Usage Analysis check

### Fixed

- **Repositories without the Usage Analysis bundle** were reported as having a broken module
  ("figures did not come through"). The report now says that the bundle is not enabled.

## 2026-12-24: Repository Wrapped, complete user reports

### Added

- **Usage page**: the most viewed item is shown once, as the card; the list below is now
  "Runners-up", ranked 2 to 4 (equal counts share a rank).
- **Usage drop note**: a sudden, lasting drop in views and downloads gets a note that,
  after a major DSpace upgrade, improved bot filtering is likely part of the cause, with a
  pointer to Atmire support.
- **Old saved data is cleaned up**: each run offers to delete saved data older than 24
  hours (whole files when everything in them is old, otherwise only the old answers).

### Changed

- **Usage in user reports covers the year's deposits only**: views and downloads are looked
  up for the items the person deposited in the wrapped year, no longer for everything they
  ever deposited, which took a huge number of requests for people with many years of
  submissions. The readers page says so, and is left out without deposits in the year.
- **User reports cover all of a person's deposits of the year**: no more cap of 2,000. Long reads go in date ranges and are asked for first above 1,000 items
  (read all, the newest N, or stop); the report says when only the newest N were used.
- **User reports reuse the year's items**: after a repository report (within 24 hours), a
  person's deposits are taken from the saved year with no requests.
- Console lines say what saved data is reused for.
- A person's usage cards say what they cover: "in 2026, for what you deposited that year",
  or the newest N deposits when limited.
- The "Make next year even better" subtitle counts the suggestions instead of repeating the
  heading; the all-time card reads "your items in the repository, all years".

### Fixed

- Draft dates showed the time of the request (what DSpace returns for a workspace item);
  they now show the item's own last change.
- Usage that only starts part-way through the year (newer items, or recording started then)
  is no longer reported as growth between the two halves of the year, and gets no
  "on average" pace.

## 2026-12-23: Repository Wrapped example

### Added

- **Repository Wrapped example** (`examples/repository_wrapped/`, new optional `wrapped`
  extra): a Spotify-Wrapped-style, Atmire-branded year in review, as a PDF plus a
  self-contained HTML file and a JSON dump.
  - **Modes**: the whole repository, one user account, or every account in a text file (one
    PDF each, plus a summary CSV). Interactive prompts or command-line options.
  - **Repository report**: the year in numbers, deposits per month, busiest collections, hot
    topics, most prolific authors, a hall of fame of the top N people, and a "make next year
    even better" page (items without files or under embargo, stale drafts, the review queue).
  - **User report**: deposits, approvals, collections, topics, a "personality", and up to 10
    of the person's items without files or under embargo, their unfinished drafts and open
    workflow tasks.
  - **Usage**: views, downloads, top items and files and visitor countries for the year, from
    Atmire's Content and Usage Analysis module when it is installed (detected automatically).
    Without it, a page explains how much richer the report could have been: the standard REST
    statistics endpoints cannot be limited to a year.
  - **Person profiles** (`entityType_keyword:Person`) are left out by default; asked
    ("Include them…?", Enter means no), or `--persons`. The report and its JSON say whether
    they were included.
  - All report text is picked to match the shape of the data. Long titles are shortened with
    "…" (the full title is a click away), and a page that runs slightly long is scaled to fit
    instead of spilling onto an almost empty extra page.
  - **REST only**, read-only, site administrator; no Solr access. DSpace 7.6 through 9.x.
  - **Safeguards for production servers**:
    - one request at a time, always at least 2 s apart and at most 20 per minute;
    - the delay grows with server latency and doubles on 429/503; `Retry-After` is honoured;
    - a hard stop after three 429/502/503/504 answers in a row;
    - the year is read once, in date ranges of at most 1,000 items (no deep paging), with a
      time estimate and a confirmation above 1,000 items;
    - every answer is saved for 24 hours (items, counts, lookups, usage tables), so a rerun
      continues where it stopped and asks the server nothing twice;
    - automatic login renewal and retries of dropped connections.
- **New `DSpaceClient` methods**: `find_eperson_by_email`, and `get_item_access_status`
  (DSpace 7.3+).
- **Connection reuse**: `DSpaceAuthClient` drops idle HTTP connections after 2 s (httpx
  default: 5 s). Many servers close idle connections after about 5 s, and reusing one just
  as it closes failed with "Server disconnected without sending a response" on slow, paced
  runs.
- **Clearer request errors**: a failed request names the request and the error type
  (`Request failed: GET <url>: ReadTimeout`) instead of an empty message for timeouts.

### Changed

- **Console output**: throttle and session-refresh messages are no longer printed dim, for
  readability on dark terminals.

## 2026-10-03: PDF accessibility audit example

### Added

- **PDF accessibility audit example** (`examples/pdf_accessibility/`, new optional `a11y`
  extra): for ADA Title II / WCAG 2.1 AA work on PDF bitstreams; site administrator only.
  Design in `DESIGN.md`.
  - **`detect.py`** checks the PDFs of one bitstream, an item, a collection, workspace items
    (mine or all) or workflow items (all or my tasks) with
    [outloud](https://github.com/visionably/outloud), in killable worker processes, plus an
    image-only-scan check (OCR-001).
    - A YAML severity policy decides the verdicts (default: WCAG 2.1 AA, semantic checks
      capped at warning, PDF/UA-only rules as notes).
    - Reports give page numbers and fix advice per PDF, to a CSV and/or a metadata field
      (created after retype-to-confirm; dry run unless `--apply`; a per-bitstream marker
      makes re-runs replace only their own values).
    - Results are cached by checksum, engine version and policy hash.
  - **`remediate.py`**:
    - records exceptions for pre-existing archived content (`dc.date.issued`, falling back
      to `dc.date.accessioned`; partial dates read as their latest day);
    - lists submitters of in-progress items with problems;
    - verifies replacement PDFs against their originals with outloud's source comparison.
  - **OCR remediation track** (`remediate.py --track ocr`, new optional `a11y-ocr` extra):
    adds an invisible OCR text layer to the image-only pages of scanned PDFs.
    - Pip-only RapidOCR (no Tesseract or Ghostscript) and a generated glyphless font that is
      embedded and maps every character correctly.
    - Each result is checked with outloud against the original before it can be placed.
    - The manager chooses `local` (save for review, default), `alongside` (upload
      `<name>_ocr.pdf`) or `replace` (upload in place, move the original to a preservation
      bundle).
    - Uploads need `--apply` and confirmation, only touch publicly downloadable originals,
      and record provenance. Nothing is deleted.
- **New `DSpaceClient` methods**:
  - bitstreams: `get_bitstream_bundle`, `move_bitstream`, `get_primary_bitstream`,
    `set_primary_bitstream`, `get_bitstream_item`, `download_bitstream` (streamed to
    disk, optional size cap), `anonymous_can_download` (asks the `canDownload` feature
    without credentials);
  - authorization and accounts: `get_authn_status`, `get_current_eperson`, `get_site`,
    `has_feature`, `is_site_admin`;
  - listings: `iter_pages` (generic HAL paging), `iter_workspace_items`,
    `iter_workflow_items`, `iter_pool_tasks`, `iter_claimed_tasks`;
  - metadata registry: `find_metadata_schema`, `find_metadata_field`,
    `create_metadata_field`;
  - `search_items` gains a `scope` parameter.
- **`docs/API_GOTCHAS.md`**: a JSON Patch `add` of a list to an empty metadata field
  stores only the first value; append with `/-` per value instead.

## 2026-09-13: Access load test example

### Added

- **Access load test example** (`examples/access_load_test/`): simulate access/read traffic
  and find where a server degrades.
  - Four scenarios: `human`, `good-bots`, `bad-bots`, `mix`.
  - Humans are real headless Chromium tabs (Playwright, new optional `loadtest` extra) that
    reproduce the Angular UI's REST fan-out at full browser speed. Bots are pure-httpx crawlers
    (robots-obeying and robots-ignoring), plus optional OAI-PMH harvesters.
  - Per-user think time throttles **actions**, never the browser's own requests. Adaptive
    throttle/concurrency are deliberately not in the request path (they would hide the knee);
    instead there is an optional user **ramp** and an adaptive **auto-stop** at the breaking
    point.
  - Unique-per-run search queries defeat Solr caches; bitstream downloads generate real traffic
    through a byte-counting sink that never writes to disk.
  - A per-request-class **degradation-onset** detector compares against an unloaded baseline.
  - Prominent warnings, a hard block on `*.dspace.org`, a typed-hostname confirmation, and a
    generator-host RAM/CPU guard.
  - Reports: human summary, extended, AI-readable JSON, and a bounded per-request JSONL.
- **MegaSpace public or restricted items** (`examples/seed/megaspace.py`): asks whether the
  created items and bitstreams should be **publicly readable (Anonymous READ)**, the new
  default, or restricted to the site-wide `MegaSpace Readers` group.
  Before, they were always restricted, so anonymous clients (browsers, crawlers, read-only
  scripts, the access load test) saw nothing. `--public-read` / `--restricted-read` skip
  the prompt; the choice is recorded in the diagnostics export and the run summary.

## 2026-06-04: DSpace 10 support

### Added

- **DSpace 10 support**: `10.0` in the supported-version registry
  (`dspace_client/versions.py`), mapped to the `dspace-10_x` RestContract branch, and
  declared in the `TARGET_VERSIONS` of all applicable example scripts.
  - Verified end-to-end against `demo.dspace.org` (DSpace 10.1): authentication, full CRUD
    (community/collection/item/bundle/bitstream), statistics view events, discovery search,
    item/bundle/bitstream/format reads, the submitter endpoint, and group/EPerson management.
  - The DSpace 9 to 10 REST contract diff is additive only (new `auditevents`,
    `edititems`, `edititemmodes`, `securitysettings` endpoints and new
    `findEditAuthorized`/`findAddAuthorized`/`findByCustomURL` search methods); no
    endpoint the examples use changed.

### Changed

- **RestContract branch mapping**: `9.0` now points to the stable `dspace-9_x` branch
  instead of `main`, which tracks DSpace 10 since its release. `bleeding-edge` still tracks
  `main`.

### Fixed

- **`dspace-docs fetch 8.0`**: `8.0` points to the `dspace-8_x` branch instead of the
  non-existent `dspace-8.0` ref (the RestContract repo renamed its 8.x branch), so fetching
  DSpace 8 docs works again.

## 2026-05-22: Licensing

### Added

- Atmire copyright notice in `LICENSE`; new `NOTICE` and `THIRD_PARTY_LICENSES.md` for
  attribution and dependency license tracking.

## 2026-05-21: Hardening and clean-up

### Added

- **`managed_client`**: async context manager that authenticates and always closes the auth
  session in `finally`.
- **`CONTRIBUTING.md`**: setup, test, lint and PR expectations.

### Changed

- **Atmire promo**: opt-in only, via `show_atmire_promo=True`; `DSpaceAuthClient.close()`
  shows the thank-you panel only after a successful login.
- **Examples**: `basic_usage.py`, `bulk_import.py` and `advanced_auth.py` use
  `managed_client` or `try/finally` for reliable session cleanup; the full-text-finder
  demo credential check uses an exact hostname match.
- **`link_author_authorities`**: split into the `examples/link_author_authorities/` package
  (`orcid`, `scoring`, `state`, `session`, `process`, `main`); the root script is a thin
  runner.
- **`search_items`**: validates the filter tuple shape with a clear `TypeError`;
  `sort=None` omits the sort parameter.
- **Tooling**: library `NullHandler`, obsolete pytest `event_loop` fixture removed,
  `pyproject.toml` URLs updated, ruff auto-fixes across library, tests and examples.
- **Tests**: added `test_docs.py` and `test_init.py`; expanded factory and docs fetcher
  coverage.

### Fixed

- **Adaptive concurrency**: `AdaptiveSemaphore` ramp-up releases pre-held permits;
  `BatchItemCreator` reuses the live adaptive semaphore; `should_ramp_down` computes
  throughput from timestamps; the broken `AdaptiveDelayController` context manager is
  removed.
- **Version validation**: `_request` passes explicit method names, so the compatibility
  matrix is consulted correctly.
- **Request retries**: tenacity retries use `retry_if_exception`, honour `max_retries`, and
  retry on retryable `DSpaceAPIError` status codes (429/502/503/504).
- **Error handling**: failed API responses log truncated bodies via `logger.warning` instead
  of dumping response headers to the console; `is_session_valid` no longer catches a bare
  `Exception`.
- **Docs fetcher**: the cache directory is anchored to the project root; git subprocess calls
  use timeouts; shallow clones update with `git fetch --depth 1`; a duplicate
  `get_repo_status` is removed; timestamps use UTC.
- **Version lists**: `dspace_client/versions.py` is the single source of truth for supported
  versions and the RestContract branch mapping (includes 7.1 to 7.5).
- **Persistent caches**: CSV and `last_until.json` writes are atomic (temp file and
  `os.replace`).
- **OAI parsing**: uses `defusedxml` for safer XML parsing of OAI-PMH responses.
- **`create_validated_client`**: forwards `timeout` to both the auth and REST clients; adds
  opt-in `fetch_docs` and `show_atmire_promo` flags (the promo is no longer shown by
  default).

## 2026-04-02: Atmire promo at session end only

### Changed

- **`dspace_client.promo`**: shown at session end only: one non-blocking Rich panel when
  `DSpaceAuthClient.close()` runs (thank-you line, rotating "Did you know", the Atmire
  website).
  - Session-start messaging and the session-end browser prompt are removed, with
    `DSPACE_CLIENT_DISABLE_ATMIRE_BROWSER_PROMPT` and `is_atmire_browser_prompt_disabled`.
  - `show_atmire_promo_start` remains exported as a no-op for compatibility.
  - `DSPACE_CLIENT_DISABLE_ATMIRE_PROMO=1` disables all promo output.

## 2026-03-31: MegaSpace and MiniSpace

### Added

- **`BatchItemCreator`** (`create_items_batch`): optional `on_metrics_sample` callback,
  invoked whenever batch progress metrics are printed (every 50 completed items and at the
  end) with `(completed, total, PerformanceMetrics)`, for time-series and degradation
  reporting.
- **MegaSpace** (`examples/seed/megaspace.py`):
  - declares DSpace 9.0, and `verify_server_version` runs by default
    (`--skip-version-check` to skip);
  - a courtesy delay between REST calls (prompt default 1.0 s, or `--courtesy-delay`);
  - slow-request logging (threshold 2 s) with an end-of-run table, and Rich progress for
    sequential mega-bitstream uploads;
  - an optional diagnostics export to `YYYY-MM-DD-HH.MM-megaspace-{hostname}-raw.json` and
    `-readable.md` (UTC time in the filename; config, samples, degradation hints), with
    `.gitignore` patterns for them.
- **MiniSpace** / **`connect_seed_client`**: target 9.0, version check on by default,
  `--skip-version-check`; `connect_seed_client` accepts `courtesy_delay` and
  `slow_request_*` and passes them to `DSpaceClient`.

### Changed

- **MegaSpace**: `--collections` must be at least 2 (argparse validation with a clear
  error); the full scenario assumes two collections (mega-metadata and mega-bitstreams).

## 2026-03-20: Session refresh and auth diagnostics

### Added

- **`dspace_client.auth`**: failure-only structured logging (`WARNING`, optional `DEBUG`)
  for CSRF, JWT refresh, login and verify failures.
- **Tests**: `test_link_author_orcid_normalize.py`; auth tests for `refresh_jwt`,
  `ensure_session` and the CSRF cookie fallback.

### Changed

- **`docs/API_GOTCHAS.md`**: notes on session refresh behaviour and enabling auth
  diagnostics.
- **`.gitignore`**: ignores `link_author_authorities_*.log` and
  `link_author_authorities_state.jsonl`.

### Fixed

- **Session refresh** (`DSpaceAuthClient`):
  - proactive refresh prefers a JWT refresh (`POST /authn/login` with
    `Authorization: Bearer` and `X-XSRF-TOKEN`) over a full CSRF and password login,
    avoiding a fragile `GET /security/csrf` on long runs when proxies strip
    `DSPACE-XSRF-TOKEN`;
  - `ensure_session` treats "no prior auth" as `_last_auth_time is None` (not a falsy
    `0.0`);
  - if `GET /security/csrf` omits the header, the CSRF value is taken from the
    `DSPACE-XSRF-COOKIE` cookie.
- **`link_author_authorities`** (ORCID mode): parses checksum `X`, `www.orcid.org` URLs,
  and vocabulary metadata `person.identifier.orcid` / `dc.identifier.uri`; resolves via the
  vocabulary `entryID`, hyphenated and compact filters, then first-four-digit pagination;
  fetches the entry detail only when the list metadata lacks the ORCID.

## 2025-10-30: First version of the client

The core package, its documentation, examples and test suite.

### Features

- **DSpaceAuthClient**: complete authentication flow (CSRF, login, JWT)
- **DSpaceClient**: main API client with version validation
- **BatchItemCreator**: high-performance bulk operations
- **ConcurrencyController**: adaptive concurrency control
- **RestContractFetcher**: git-based documentation management
- **VersionCompatibility**: multi-version compatibility checking

### API Coverage

- Communities (create, delete)
- Collections (create, delete)
- Items (create, delete)
- Bundles (create)
- Bitstreams (upload, delete)
- EPeople (create, delete, add to groups)
- Groups (create, delete, add subgroups)
- Collection default groups (item read, bitstream read)
- Statistics (view events)

### Documentation, examples and tests

- README with examples, quick start guide, API reference, error handling guide and version
  compatibility documentation
- Basic usage, bulk import and advanced authentication examples
- Unit tests for authentication and the core client, test fixtures, mock-based HTTP tests

### Technical details

- Python 3.11+ support
- Async/await throughout
- Type hints for better IDE support
- Rich console output
- Git-based documentation fetching
- Version compatibility validation
- Comprehensive error handling
- Adaptive concurrency control
- Batch operations support
