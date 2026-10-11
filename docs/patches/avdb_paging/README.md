# AVDB bounded automation queries

The legacy `/api/v1/articles/torrents?keyword=` endpoint loads all rows before
returning a response. Client-side date filtering and deduplication do not bound
that query. The companion module adds `/api/v1/automation/torrents` to the
existing AVDB application, with its existing API-key/JWT authentication.

Requests accept `keyword`, JSON-encoded `sections`, `start_date` (inclusive),
`page_size` (1–100), and the response's `cursor`/`snapshot` values. The SQL applies
section/date/keyword filters before loading at most 101 rows. Pagination walks
TIDs in descending order within a maximum-TID snapshot. The client processes one
page at a time, retains existing deduplication/baseline state, and saves every
accepted download immediately. It does not advance a time watermark, so delayed
imports with older dates/TIDs remain discoverable on subsequent scans. Results
contain at most ten sample downloads per keyword to keep worker IPC bounded.

This changes keyword candidate order to descending TID (resource identifier),
rather than the legacy number-first/date ordering. No results are silently
truncated; the configured per-keyword download limit still applies. Empty
keywords keep their no-keyword-limit behavior after server-side filters.

Deploy this directory read-only at `/opt/avdb-paging`, add it to `PYTHONPATH`,
and change the AVDB Uvicorn target from `app.api:app` to `avdb_paged_api:app`.
The original launcher and signed release files remain intact. The endpoint is
registered before the release's frontend catch-all route.

Deploy the matching `app/avdb_module.py` to tg-file-monitor. A missing/invalid
pagination endpoint fails explicitly; it never retries with the unbounded API.
The updated `_run_avdb_in_child_process` drains its result queue before joining
the child and allows up to 15 minutes for a paginated batch. Accepted downloads
are checkpointed even if that limit is reached.

Netcup deployment (2026-10-08):

- AVDB: `/data/docker_app/avdb/paging`, bind mount and command in
  `/data/docker_app/avdb/docker-compose.yaml`.
- tg-file-monitor: `/data/docker_app/tg-file-monitor/patches/avdb-paging`,
  bind mounts in its existing DPanel compose. `app.py` is the deployed image's
  version with only the child-runner function replaced, preserving unrelated
  differences from the local workspace.
- Compose/config backups use `.backup-paging-*` or `.backup-enable-paging-*`.
- Manual search UI still uses the legacy torrent endpoint; this patch switches
  all automated tasks to the new endpoint. Avoid broad manual legacy searches.
- The API adapter depends on AVDB's Article model and app import path. After
  future image/OTA updates, rerun the adapter tests and authenticated HTTP check.
  Remove temporary tg-file-monitor bind mounts when an image containing this
  fix is released.

Checks:

```sh
.venv/bin/python -m pytest tests/test_avdb_automation.py tests/test_avdb_paging.py -q
docker exec -e PYTHONPATH=/data/runtime/current:/opt/avdb-paging \
  -w /data/runtime/current avdb python /opt/avdb-paging/test_query_page.py
```

The adapter test uses an isolated in-memory SQLite database with AVDB's real
model; it never inserts fixture data into the production database. Also verify
HTTP 401 without auth, 422 for page sizes over 100, and 200 for a filtered page.

Live verification after deployment:

- Domestic task restored with its current `since_date=2026-10-07` setting.
- Filtered request: 70 rows, 23,127 bytes, approximately 0.4 seconds.
- Scheduler run at 16:19:11–16:19:34 Asia/Shanghai: three tasks completed,
  12 keyword/board checks, zero failures. Domestic: 70 already-submitted rows
  skipped, zero duplicate submissions. Existing 2,402 domestic submissions and
  other task baselines retained.
- Local tests: 34 passed. AVDB isolated query tests: two passed. Authenticated
  HTTP checks: 401/422/200 as expected.
