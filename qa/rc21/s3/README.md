# RC.2.1 S3 — supplier-request attachments at RFQ parity

**Measured defect.** `get_attachments` had a second branch for `request_type == 'supplier_request'`
that answered from the record's own `attachments[]` metadata and reported `bytes_stored: false`
for every item, without ever consulting the byte store — while `upload_attachment` was happy to
write bytes under the same record id. The bytes existed and the register denied them: no
download, no preview link, and a publication intent built from an empty attachment set.

**Fix.** One code path, not two. The RFQ and the supplier request share the store, the table, the
validation, the backup section and the restore engine; the only addition is the *key* a supplier
request uses, because it carries one flat, ordered attachment list and no document language:

| register | manifest in the record | store key | bound |
|---|---|---|---|
| RFQ | `documents.<ar\|en>.attachmentManifest[]` (each entry names its slot) | `(record, 'ar'\|'en', slot)` | slots 0–2 |
| supplier request | `attachments[]` (ordered list, position = slot) | `(record, 'sr', position)` | positions 0–19 |

`'sr'` is a **register tag, a namespace — not a language claim**: an RFQ's `ar`/`en` slots are
untouched, and the two namespaces can never collide (`attachments.valid_key`). A listing reports
the key back, so a client round-trips exactly what it was shown; a supplier request that is asked
for `ar`/`en` is answered in the same namespace, because the ordinal (not the label) is the
identity of an item.

## What changed

| file | change |
|---|---|
| `ai_bridge/attachments.py` | `SUPPLIER_LANGUAGE`, `SUPPLIER_SLOTS`, `slots_for`, `valid_key`, `check_key`; `save`/`commit_stream` validate through them |
| `ai_bridge/server.py` | module-level `attachment_manifest(record)` (one reader for both manifest shapes) and `attachment_key(record, language, slot)`; `get_attachments` unified (SR items now report `bytes_stored`, `stored`, `stored_total`); `upload_attachment`/`download_attachment`/`delete_attachment` and the console's `POST /api/ai/attachments/{id}/links` resolve the key from the stored record |
| `ai_bridge/restore.py` | the archive's attachment keys are validated by `attachments.valid_key`, so a restored supplier row is accepted like an RFQ row |
| `ai_bridge/backup.py`, `ai_bridge/backup_intake.py` | **no change needed**: rows travel generically by `rfq_id`, and the bytes travel content-addressed under `attachments/<id>/<language>-<slot>-<name>` |
| `ai_bridge/test_attachment_sr_rc21.py` | **new** — 13 tests, the natural-generation suite |

A note on the project gate: importing `ai_bridge.server` widens `gateway.SCOPES` in place
(server.py adds the backup/restore scopes deliberately, because `gateway.py` belongs to another
session), and `test_gateway.test_scopes_cover_the_spec_surface` compares `set(SCOPES)` to a fixed
list. That test binds `SCOPES` at *module import* time, so it only holds while no module that
loads earlier in discovery has imported the bridge. This suite therefore imports `create_app`
inside `start_bridge` instead of at module load — the same sequence the rest of the suite already
has. The durable fix (that test asserting `required <= set(SCOPES)`) is outside this unit, and
restoring the tuple from a test is *not* a fix: the server validates credentials against the
module attribute, so shrinking it back turns every later `POST /api/ai/clients` into
`422 Invalid scope list`.

## What is proved, and by what

`python -m unittest ai_bridge.test_attachment_sr_rc21 -v` → 13 tests, exit 0.

| test | claim |
|---|---|
| 01 | one bound (`SUPPLIER_SLOTS` vs `central.MAX_SUPPLIER_ATTACHMENTS`), one predicate, RFQ slots unmoved |
| 02 | upload → list → download is the same three calls with the same answers on both registers, byte for byte and digest for digest |
| 03 | the listing is a measurement: declared-but-unstored is `bytes_stored: false`, stored-but-undeclared is `manifest: false`, and an upload does not silently rewrite the record |
| 04 | no cross-record read: two records, same ordinal, disjoint bytes; the blob is shared by digest, the rows are not |
| 05 | a credential granted one platform cannot list, upload or download another platform's supplier attachment (`platform_denied`, naming the platform) |
| 06 | digest verified on write (`sha256_mismatch`), recomputed on read (tampered bytes → 500 `attachment_corrupt`, absent bytes → 410 `attachment_bytes_missing`), bounds and hostile names refused |
| 07 | the console's own service route (`GET /api/ai/attachments/{id}`) lists the supplier attachment and mints a single-use link that serves exactly those bytes once, then 410 |
| 07b | deletion is the destructive verb on both registers: a supplier attachment needs the owner's single-use approval **bound to the stored digest**, so an approval filed for other bytes cannot delete a replacement |
| 08 | the archive carries the supplier row and its bytes under their own path, with the manifest's completeness claim counting them as stored |
| 09 | **restore into a clean installation, then serve from a replacement bridge**: same bytes, same SHA-256, over the same MCP contract |
| 10 | **a live publish** to a real loopback connector receives exactly one POST, `/v1/supplier-requests/<id>/publish`, with the stored attachment set (`language: 'sr'`, slots 0/1, names and digests) and the revision digest recomputed from the stored record |
| 11 | **`delivery[]` is generated by the application**: empty on create, empty through approval, still empty right after a live publish (measured — see the dependency below), then written by `Central.dispatch` from the record's own approved targets; the expectation is *computed from those targets*, not written out by the test |
| 12 | a record created, uploaded to, approved, published and dispatched through the application recovers with its `delivery[]` verbatim and both attachments digest-identical |

## Gate

`python -m unittest discover -s ai_bridge -p "test_*.py" -t .` → **501 tests, 7 skipped, 10
reported failures** (`qa/rc21/s3/logs/discover-all.log`).

None of the ten is a behaviour: nine are `httpx2.ReadTimeout` (the test client gave up while the
bridge was still working, in a single 41-minute process on this host) and one is a mail-sink race
(`sink.messages` empty for one poll). Each was cleared by re-running its own module alone, which
is what `evidence/test-runs.json → discovery_triage` records:

| module | reported in discovery | its own run |
|---|---|---|
| `test_authz` | 5 × ReadTimeout | 17/17 OK |
| `test_service_admin_routes` | 2 × ReadTimeout | 62/62 OK |
| `test_supplier_request_routes` | 2 × ReadTimeout | 15/15 OK |
| `test_rc1_binding` | 1 × mail-sink race | 59/59 OK (and the single test alone: OK) |

The suites this unit touches, each run on its own against the final tree: `test_attachment_sr_rc21`
13/13, `test_bridge` 15/15, `test_transfers` 29/29, `test_service_admin_routes` 62/62,
`test_supplier_request_routes` 15/15, `test_supplier_requests` 9/9, `test_authz` 17/17,
`test_backup_restore` 5/5, `test_recovery_integrity` 13/13, `test_restore_rc2` 67/67,
`test_backup_rc2` 23/23, `test_backup_jobs` 27/27, `test_rc1_binding` 59/59,
`test_approvals` 13/13, `test_pdf_isolation` 6/6, `test_review_corrections` 9/9.

## Evidence

| artifact | what it is |
|---|---|
| `qa/rc21/s3/evidence/attachment-parity.json` | one full drill: upload/list/download, live publish receipt, natural `delivery[]`, archive members, restore, replacement-server download, cross-platform refusal |
| `qa/rc21/s3/run_attachment_drill.py` | regenerates the above (`python qa/rc21/s3/run_attachment_drill.py`) |
| `qa/rc21/s3/evidence/test-runs.json` | every module run for this unit, with counts and exits, plus the project gate (`unittest discover`) |
| `qa/rc21/s3/collect_test_runs.py` | regenerates the above from `qa/rc21/s3/logs/` |
| `qa/rc21/s3/logs/*.log` | the raw runs the counts are read from — **local only**: the repo's `.gitignore` excludes `*.log`, so the committed artifact is `evidence/test-runs.json`, which carries every count, verdict and summary line it read |
| `qa/rc21/s3/DEPENDENCY-publication-persistence.json` | the one thing this tree does not hold, measured and quoted verbatim |

### Reproducing

```bash
# the new suite (13 tests)
python -m unittest ai_bridge.test_attachment_sr_rc21 -v

# the byte-level drill (writes evidence/attachment-parity.json)
python qa/rc21/s3/run_attachment_drill.py

# the suites this change can reach, then the project gate
for m in test_bridge test_transfers test_service_admin_routes test_supplier_request_routes \
         test_authz test_backup_restore test_recovery_integrity test_restore_rc2 \
         test_backup_rc2 test_backup_jobs test_supplier_requests; do
  python -m unittest ai_bridge.$m > qa/rc21/s3/logs/$m.log 2>&1; echo "$m $?"
done
python -m unittest discover -s ai_bridge -p "test_*.py" -t . > qa/rc21/s3/logs/discover-all.log 2>&1
python qa/rc21/s3/collect_test_runs.py     # rewrites evidence/test-runs.json from those logs
```

Byte-level result from the drill (synthetic, two files, 24 and 256 bytes):

```
offer.pdf  sha256 c4991842b488e343c6a292e12c00383c0faea78641056b1edd2055a86b2dcc41
boq.bin    sha256 f293431454db5f9b55ced8985434823dd82f752374512bce6e3f42846e1c1afd
  before restore  == after restore  (byte-identical, both files)
  archive members attachments/S3-DRILL-1/sr-0-offer.pdf, sr-1-boq.bin — same digests
  replacement server served the same bytes to a real MCP download
```

## Natural generation vs fixtures — kept apart

| suite | records it recovers | status |
|---|---|---|
| `test_attachment_sr_rc21.py` (**new**) | created, uploaded to, approved, published and dispatched **through the application**; `delivery[]` derived by `Central.dispatch` from the record's targets | natural |
| `test_backup_restore.py` | a hand-built RFQ record | fixture, **untouched** |
| `test_recovery_integrity.py` | a hand-written three-platform `DELIVERY` list | fixture, **untouched** |
| `test_restore_rc2.py` | hand-built rows for the restore engine's own contracts | fixture, **untouched** |

The new module writes no delivery list and no revision digest of its own: it recomputes the
digest it expects from the stored record, and it computes the delivery expectation from the
record's own `targets`. The fixture suites keep covering what only a fixture can (a three-platform
provenance list, a hostile list, a repacked archive).

## Dependency (not this unit) — verbatim

> A live publish returns the connector's answer (external id, url, status) but no code path
> writes it into the stored item's `delivery[]`; only `Central.dispatch` (the not-connected path)
> writes that list. The drill therefore records the publisher's answer and the naturally
> generated `delivery[]` separately, and asserts the first is not the second.

Measured: `publication.delivery_persisted_by_publish: false` in
`evidence/attachment-parity.json`, with `delivery_after_publish_before_dispatch: []`. Owner: the
publication-persistence session (RC.2.1 G-series). Also in the same session's scope:
`supplier_request_publish` is absent from `backup_api.APPROVABLE_TOOLS`, so a *service* credential
cannot obtain a publish approval from the console in this tree; the live-publish proof therefore
uses the bridge's existing owner exemption, and the connector receipt (not an approval id) is the
evidence that the intent came from stored data.

## Scope boundary, stated rather than hidden

The *streamed* transfer routes (`/api/ai/attachments/tickets`, `/upload`, `/blob/{rfq}/{language}/
{slot}`) stay RFQ-only in this tree: `ai_bridge/transfers.py` validates the key against
`attachments.LANGUAGES`/`SLOTS` directly and is outside this unit's file ownership. Supplier
requests reach parity through the base64 MCP path and the console's manifest/link routes, both of
which are covered above. Widening the streamed path is a one-line change to `transfers.py` for
whoever owns it — `attachments.check_key` is the predicate to call.

Nothing in this unit touches production, Cloudflare, a real platform, or a mail transport. Every
record, byte, archive and store is synthetic and lives in a temporary directory that the test and
the drill delete.
