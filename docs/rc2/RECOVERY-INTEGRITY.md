# RC.2 recovery integrity — `delivery[]`, the digest chain, and the current packages

Five questions about what a disaster recovery actually recovers, answered with executable
evidence. Nothing here ran against production, Cloudflare, a mail provider or a platform
connector: every store is synthetic, both bridges are loopback-only, and every archive is a
temporary artifact of a test.

| Evidence | Where |
|---|---|
| Q2 before/after, one three-platform RFQ | `qa/rc2/recovery/evidence/q2-before.json`, `q2-after.json` (produced by `qa/rc2/recovery/scripts/q2_survival.py`) |
| Q3 red→green | `qa/rc2/recovery/evidence/q3-red-before.log` (same suite on `be4fb86`), `ai_bridge/test_recovery_integrity.py` (13 tests, green after) |
| Q4 binding chain | `ai_bridge/test_recovery_integrity.py::DigestBindingTests` (6 tests) |
| Q5 packages + packaged restore | `qa/rc2/recovery/evidence/q5/` (produced by `qa/rc2/recovery/scripts/q5_packaged_drill.py`) |

---

## Q1 — What is `delivery[]`, and what does a restore drop?

### The field

`delivery` is a **list of publication-attempt records**, one entry per platform an approved
draft was dispatched to. It is not a table and not a column: it lives inside the stored draft
JSON (`central_drafts.payload`), and is copied into every revision row
(`central_versions.payload`).

`central.py:146` is where the application writes it:

```python
   item['delivery']=[dict(platformId=p,status='not_connected',published=False,error='Engineer connector and platform permission not configured') for p in item['targets']]
```

and `central.py:120` is where an edit clears it — a new revision starts with no delivery:

```python
   item=dict(id=record['id'],revision=revision+1,status='pending_review',record=record,content_hash=content_hash,targets=[],approved_hash=None,updated_at=now(),actor=actor,delivery=[])
```

The producer reads it in four places, each of which shows what the list is *for*:

```python
# backup.py:461 — the publish instant, when the record itself has none
            for entry in item.get('delivery') or []:
                if isinstance(entry, dict) and entry.get('published'):
                    published = parse_utc(entry.get('publishedAt') or entry.get('at'))

# backup.py:484 — which platforms this draft is visible on
        for entry in item.get('delivery') or []:
            if isinstance(entry, dict):
                target = canonical_target(entry.get('platformId'))

# backup.py:564 — the list is carried into the record entry the archive writes
                'delivery': list(primary.get('delivery') or []),

# backup.py:668 — the published URL column of the master workbook
        for item in entry.get('delivery') or []:
            if isinstance(item, dict) and item.get('published') and item.get('url'):
                link = item['url']
```

`backup.py:702-723` derives `publications.json` from it — "External ids, urls and statuses,
exactly as the delivery records hold them":

```python
            for delivery in deliveries:
                platform = (canonical_target(delivery.get('platformId'))
                            or str(delivery.get('platformId') or ''))
                external = (delivery.get('externalId') or delivery.get('external_id')
                            or reporting.get('reference') or '')
```

### The exact field list

| Entry field | Meaning | Written by |
|---|---|---|
| `platformId` | which publication platform the attempt was for | `central.py:146`, connectors |
| `status` | verbatim outcome: `not_connected`, `published`, `unpublished`, `failed`, ... | `central.py:146`, provider |
| `published` | boolean claim that the platform accepted it | same |
| `error` | provider error text when the attempt failed | `central.py:146`, provider |
| `externalId` | **the platform's own record id** — the only per-platform id in the application | provider / stored data |
| `url` | the public URL of that platform's record | provider / stored data |
| `publishedAt` | when that platform published it | provider / stored data (`at` accepted as a legacy spelling by `backup.py:463`) |

### What persists it

| Store | Carries `delivery[]`? |
|---|---|
| `central_drafts.payload` (draft JSON) | **yes** — the only live copy |
| `central_versions.payload` (revision history) | yes — each revision the writer produced |
| `publications` table | **does not exist.** Nothing in `ai_bridge/` creates one; `publications` is only a JSON artifact `backup.py:909` writes for the archive |
| `emails` table | no — it records message state per RFQ, not publication |
| the record body (`record`) | no — `validate_record` (`central.py:29`) rejects any unknown field, and `reporting` names exactly **one** platform with **one** `reference` |

That last row is the crux: a multi-platform draft has three external ids, and `reporting`
holds one. The other two exist nowhere but `delivery[]`.

### What a restore dropped, before this change

`restore.py` (at `be4fb86`) wrote every restored record through `_item`:

```python
        return {'id': entry['id'], 'revision': revision, 'status': 'pending_review',
                'record': record, 'content_hash': digest, 'targets': [],
                'approved_hash': None, 'updated_at': stamp, 'actor': 'restore',
                'delivery': []}
```

and the module docstring stated the rule (`restore.py:54`):

```
   records are stored ``pending_review`` with no targets, no approval hash and no delivery
   state, so nothing here can push them anywhere.
```

The intake adapter dropped the data before the engine ever saw it (`backup_intake.py:96`):

```
    'publications.json': 'external publication ids travel inside each record\'s reporting '
                         'metadata; nothing is republished',
```

and the engine deferred the table with a warning that repeated the same claim
(`restore.py:165`, `DEFERRED_TABLES['publications']`; refused as `restore_table_not_restored`,
or explained away as `restore_publication_ids_preserved` at `restore.py:1432`). Measured on a
real archive (Q2), that sentence is **false**: `reporting.reference` is one platform's id, and
`publications.json` is a *derived report* of `delivery[]`, not an independent copy of it.

So a restore dropped, per record: **every platform relationship except the one in `reporting`,
every per-platform external id, every publication URL, every per-platform status, and every
publish instant that was not also stored in `reporting.publishedAt`.** `targets` and
`approved_hash` are also cleared — correctly, see Q3.

---

## Q2 — Multi-platform survival, measured

One synthetic RFQ (`MP-1`) written to a real store, dispatched to three platforms the registry
allows, with three different outcomes, two email rows and one attachment. Backed up with the real
RC.2-A producer (`BackupService.create(kind='full')`), restored through the real intake adapter
(`backup_intake.prepare`) into a **clean second store** by the real engine (`Restore.execute`).

Source payload, verbatim:

```json
[{"platformId": "made-eg",    "status": "published",   "published": true,
  "url": "https://www.made-in-egypt.example/rfq/MP-1",
  "externalId": "EG-EXT-9001", "publishedAt": "2026-03-15T09:00:00Z", "error": ""},
 {"platformId": "tenders-sa", "status": "unpublished", "published": false,
  "url": "https://tenders.sa.example/rfq/MP-1",
  "externalId": "SA-EXT-4242", "publishedAt": "2026-03-16T11:30:00Z", "error": ""},
 {"platformId": "made-ae",    "status": "failed",      "published": false,
  "url": "", "externalId": "", "error": "platform permission not configured"}]
```

### Survival table (before the correction / after it)

| Fact | In the archive (`records/MP-1.json`) | After restore **before** (`q2-before.json`) | After restore **after** (`q2-after.json`) |
|---|---|---|---|
| platform relationship `made-eg` | `delivery[0].platformId` | **lost** (`delivery: []`) | survived, identical |
| platform relationship `tenders-sa` | `delivery[1].platformId` | **lost** | survived, identical |
| platform relationship `made-ae` | `delivery[2].platformId` | **lost** | survived, identical |
| external id `EG-EXT-9001` | `delivery[0].externalId` | **lost** | survived |
| external id `SA-EXT-4242` | `delivery[1].externalId` | **lost** | survived |
| external id (none for the failed attempt) | `delivery[2].externalId == ""` | **lost** | survived **as absent** — no value invented |
| URL `.../rfq/MP-1` (made-eg) | `delivery[0].url` | **lost** | survived |
| URL `.../rfq/MP-1` (tenders-sa) | `delivery[1].url` | **lost** | survived |
| status `published` / `unpublished` / `failed` | `delivery[*].status` | **lost** | survived verbatim, in order |
| publish instants (two) | `delivery[*].publishedAt` | **lost** | survived |
| error text | `delivery[2].error` | **lost** | survived |
| record body (all fields but `status`) | `records/MP-1.json` | preserved (same digest) | preserved |
| `reporting` (`platformId`, `reference`, `publishedAt`) | record | preserved | preserved |
| `targets` (the approved target list) | `targets` | cleared | **still cleared** (by design, see Q3) |
| `approved_hash` / record status | draft | cleared / `pending` | **still cleared** / `pending` |
| email rows (`MAIL-1` sent, `MAIL-2` held) | `emails.json` | both ids present; `sent` → `held` | same (unchanged) |
| attachment bytes + row | `attachments/...` | identical, re-hashed | identical |

`q2-before.json` records the failure as data: `platforms_survived: []`,
`platforms_lost: [made-ae, made-eg, tenders-sa]`, `restored.delivery: []`.
`q2-after.json` records `platforms_survived: [made-ae, made-eg, tenders-sa]`,
`platforms_lost: []`, and per-platform `identical: true` for all three, including the entry that
has no external id.

### The trap in the obvious fix

The producer's derived report is **lossy**, and using it would have invented data. On the same
archive, `publications.json` for the failed `made-ae` delivery reads:

```json
{"rfq_id": "MP-1", "platform": "made-ae", "external_id": "EG-EXT-9001", ...}
```

`EG-EXT-9001` is `reporting.reference` — the *Egypt* id — substituted by `backup.py:712-713`
because that entry has no external id of its own. Reconstructing `delivery[]` from
`publications.json` would therefore assert that the failed UAE attempt was published as
`EG-EXT-9001`. The packaged drill reproduces the same substitution on its own data
(`q5-evidence.json → plaintext.multi_platform_rows[2].external_id == "EXT-0009"`).

---

## Q3 — Decision: `delivery[]` is unique operational data, and restore now reconstructs it

**Not redundant.** It is the only place a *per-platform* external id, URL, status and publish
instant exists (Q1), and the `publications` rows are derived from it rather than the other way
round. When those rows disagree with the entries they were derived from, the entries are the
copy of record.

### The correction (targeted, no new feature)

1. **`ai_bridge/backup_intake.py`** — the adapter now carries each record's own `delivery` list
   into the intake item, instead of dropping it:

   ```python
                    'delivery': entry.get('delivery') or [],
   ```

   and the `NOT_CARRIED['publications.json']` reason now states the truth (it is a derived
   report with a `reporting.reference` fallback, not the copy of record). Two lines of payload,
   no format change: an archive whose entries have no `delivery` produces `"delivery": []`,
   exactly as before.

2. **`ai_bridge/restore.py`** — `_delivery_entries()` sanitises the list (untrusted input) and
   `_item()` writes it back:

   ```python
def _delivery_entries(raw):
    ...
    for value in raw[:DELIVERY_ENTRY_LIMIT]:
        ...
        entry = {'platformId': platform.strip()[:64],
                 'published': value.get('published') in (True, 1)}
        for key, limit in DELIVERY_TEXT_FIELDS:      # status, url, externalId, publishedAt, error
            text = value.get(key)
            if isinstance(text, str) and text:
                entry[key] = text[:limit]
        entries.append(entry)
   ```

   Rules, each one a test: an entry that names no platform is dropped (it is not provenance);
   `published` is only ever a real boolean (the string `"true"` is **not** a claim); statuses are
   copied verbatim including `failed`/`unpublished`; oversized text is truncated, never trusted;
   at most 32 entries per record; empty optional fields are omitted rather than written as `''`.
   Nothing is recomputed, and nothing is read from `publications.json`.

3. **What is still *not* restored, deliberately.** `targets` stays `[]`, `approved_hash` stays
   `None` and the record stays `pending_review`. `targets` is the *pending approval's* target
   list — it has no meaning without the approval, and `Central.dispatch` refuses anything that is
   not `approved` with a matching `approved_hash`. `delivery[]` is inert: it is read only for
   reporting (`server.py:1580`, `server.py:2105`, `backup.py:461/668`), never to publish. So the
   prohibition "no external publish or unpublish" still holds, in code and in the plan.

4. The plan and the journal now report it: `plan['publications'] =
   {records_with_delivery, delivery_entries, reported_rows_in_archive, not_republished,
   restored_from}`; a `restore_publications_reconciled` warning replaces the old
   "ids travel inside reporting" claim; `execute()` returns `publications` for the operator.

### Failing → passing

Same suite (`ai_bridge/test_recovery_integrity.py`, 13 tests), run against `be4fb86` and against
the corrected tree:

| Run | Result |
|---|---|
| `be4fb86` (`git worktree add ../rc2-red HEAD`, suite copied in) | **FAILED (failures=5, errors=4)** — see `evidence/q3-red-before.log` |
| corrected tree (`rc2/recovery`) | **Ran 13 tests … OK** |

The red failures are behavioural, not import errors:

```
FAIL: test_three_platform_delivery_is_restored_verbatim
AssertionError: Lists differ: [] != [{'platformId': 'made-ae', 'externalId': '', ...}, ...]
FAIL: test_provenance_is_restored_but_authority_is_not
AssertionError: [] is not true : provenance travels even though authority does not
FAIL: test_a_failed_delivery_does_not_inherit_the_records_reference
FAIL: test_publications_table_cannot_mint_an_external_id
AssertionError: 'restore_publications_reconciled' not found in
                ['restore_table_not_restored', 'restore_publication_ids_preserved']
FAIL: test_restored_provenance_reaches_the_destination_report
ERROR: test_journal_records_the_owner_digest_and_the_derived_digest   KeyError: 'source_sha256'
ERROR: test_intake_archive_binds_one_digest                           KeyError: 'source_sha256'
ERROR: test_hostile_delivery_list_is_sanitised_not_trusted   AttributeError: DELIVERY_ENTRY_LIMIT
```

One of the nine (`test_hostile_delivery_list_is_sanitised_not_trusted`) is a *symbol*-dependent
red: it fails on `be4fb86` because the constant it asserts against does not exist yet, which is
weaker evidence than the seven assertion failures above. The remaining five tests are the
unrelated controls (renamed/repacked archive, substitution, approval gate, empty list) and pass
on both trees by design.

---

## Q4 — The chain: approval → archive → derived intake → journal

### What actually happens, in order

| # | Step | Code | Digest |
|---|---|---|---|
| 1 | the owner approves a `restore_apply` for one archive | `server.py:2187` `approvals.consume(client, 'restore_apply', 'archive', {'sha256': summary['sha256'], ...}, exempt_owner=False)` | `summary['sha256']` = SHA-256 of **the artifact the owner downloaded** (`Restore.inspect`) |
| 2 | the owner tool downloads, verifies size+SHA-256 against the job, then decrypts (AES-256-GCM, `owner_backup`). The plaintext's SHA-256 is what the caller passes as `confirm` | `server.py:2199` `if wanted not in (prepared.source_sha256, 'restore:' + prepared.source_sha256)` | `prepared.source_sha256` — the same artifact digest |
| 3 | the intake adapter verifies every member against the artifact's own `checksums.sha256`, then re-shapes it into an intake view | `backup_intake._convert` | `prepared.sha256 == report['derived_sha256']` — **the derived digest** |
| 4 | the engine executes the view and journals it | `restore.py::_journal_start` | `archive_sha256 = derived`, **`source_sha256 = the owner's`** (new) |

The relationship between the two digests is stated in the journal and verifiable by re-running
the derivation:

```python
    def _source_binding(archive):
        declared = archive.manifest.get('source')       # written by backup_intake._write_view
        source = str(declared.get('sha256') or archive.sha256)
        derived = archive.sha256
        return {'source_sha256': source, 'derived_sha256': derived,
                'source_is_derived': source == derived,
                'relationship': ('the owner archive is unchanged; the derived digest is the '
                                 'intake view the adapter built from it, and re-deriving from '
                                 'the source reproduces this digest (backup_intake.prepare)')
                                if source != derived else
                                ('the archive is already in the intake layout: no conversion '
                                 'happened, so the derived digest IS the source digest')}
```

`restore_journal` fields after the change:

| Column | Holds |
|---|---|
| `id`, `started_at`, `finished_at`, `status` | the row itself (`started` → `committed` → `complete`, or `interrupted`) |
| `archive_sha256` | **derived** intake digest — the bytes the engine actually read |
| `source_sha256` | **the digest the owner approved and confirmed** — what an approval/`confirm` names |
| `schema_version`, `mode`, `selection`, `counts`, `report`, `error` | the operation |
| `plan` | `{requests, totals, tables, deletions, deletion_source, publications, binding{source_sha256, derived_sha256, source_is_derived, relationship}}` |

An older journal (written before the column existed) keeps `NULL`: the migration
(`JOURNAL_ADDED_COLUMNS`, `Restore.__init__`) adds the column with `ALTER TABLE` and does not
rewrite history. `journal()` therefore reports `source_sha256: None` for those rows, which is the
honest value. This is exactly what the packaged d50d17e engine shows (Q5).

### (a) Same content, different container

| Case | Result | Test |
|---|---|---|
| identical bytes under a different name/extension (`….zip.bak`) | **not refused, and precisely accounted for**: the digest is a digest of *bytes*, so the same digest names it; `source_sha256` is unchanged and the restore is byte-identical | `test_same_bytes_under_a_different_name_is_the_same_archive` |
| same members re-zipped with a different compression (`ZIP_STORED`) | **refused**: `422 restore_confirmation_mismatch` — the owner's digest no longer names the file in hand, and no journal row is written | `test_repacked_archive_under_the_old_confirmation_is_refused` |
| an AES-256-GCM owner container (magic `RFQBK01`) | **refused by name** with the exact decryption step: `restore_encrypted_archive` (`backup_intake.encrypted_refusal`) | `test_restore_rc2` (existing) |

### (b) A different (valid) archive after the approval

A second, entirely valid artifact cannot ride the first one's approval or confirmation:

* the engine checks `confirm` against *its own* archive before a journal row exists —
  `422 restore_confirmation_mismatch`, `journal(5) == []` (`test_substituting_a_valid_archive_after_approval_is_refused`);
* the bridge binds the approval to `prepared.source_sha256`, which is the substituted artifact's
  own digest, so the old approval's `params_digest` cannot match (`approvals.consume` refuses
  `428 approval_required`).

### (c) The journal records both digests — proven, not asserted

`test_journal_records_the_owner_digest_and_the_derived_digest` asserts, on a real archive:

1. `journal['source_sha256'] == sha256(owner archive)` (the downloaded file);
2. `journal['archive_sha256'] == prepared.sha256 == report['derived_sha256']`;
3. `source != derived` (the view really is a different container);
4. `journal['plan']['binding']` carries both digests, `source_is_derived: False`, and the
   relationship text;
5. **re-deriving from the same source reproduces the journal's derived digest**, and the source
   file's digest is unchanged afterwards — the documented relationship, executed.

`test_intake_archive_binds_one_digest` covers the degenerate case (an archive already in the
intake layout: `source == derived`, `source_is_derived: True`).

### (d) No restore without the approval when the bridge is authoritative

```
server.py:129   SENSITIVE_OPERATIONS.setdefault('restore_apply', 'restoring an archive onto this installation')
server.py:119   RESTORE_TOOL_SCOPES = {'restore_preview': 'restore.preview', 'restore_apply': 'restore.execute'}
server.py:2186  if owner_gateway.authoritative:
server.py:2187      approvals.consume(client, 'restore_apply', 'archive',
server.py:2188                        {'sha256': summary['sha256'], 'mode': ..., 'platform': ..., 'update_existing': ...},
server.py:2190                        exempt_owner=False)
server.py:2191  with backup_intake.prepare(path, workdir=store.directory) as prepared:   # <- after the consume
```

* `restore_apply` is the **only** restore-execute surface (`restore_preview` writes nothing;
  the `/api/ai/backups/{id}/restore` service route goes through the same tool).
* `exempt_owner=False` means even an owner-kind *credential* must spend an approval: the
  independent owner gateway (authoritative mode) or the owner-session approval table
  (`local_development`) decides.
* The consume happens **before** the archive is prepared or executed, so a refused approval can
  never leave a written batch (test asserts `gate < prepare` in the source and that a refused
  restore writes no journal row).
* Behaviour of the gate itself: `Approvals.consume` raises `428 approval_required` with no
  matching approval, returns the approval id once, and refuses the second attempt
  (`test_restore_apply_is_gated_on_an_authoritative_approval`).

**Known asymmetry, reported not patched.** In `local_development` mode the consume is skipped
entirely (`if owner_gateway.authoritative`), so a loopback development bridge restores without an
approval — while `backup_create` (`server.py:1806`) always consumes, in both modes. That is why
the packaged drill's restore needed no approval. The question asked about the authoritative
bridge, which is what production runs (`OWNER_GATEWAY_REQUIRED` is forced on when `APP_ENV` is a
production environment, `owngateway.py:62-70`); making the local path consume too is a one-line
change in `server.py`, which this task does not own. Named as a follow-up.

---

## Q5 — Re-verification of the current `d50d17e` packages

Artifacts: `E:/dvp made in egypt/rfq-dashboard-repo/dist` (`rc2-packages.json`:
`source.commit = d50d17e6c52d9cfd842cf50b4e1588c1596fbfbf`).

| Package | sha256 (computed) | = stated | = `rc2-packages.json` | Members | `SHA256SUMS*` verified | Unlisted / missing |
|---|---|---|---|---|---|---|
| `RFQ-Desk-Engineer-RC2.zip` | `981e866818c6a86d99670ded2aa05e5118134bc35428da888e1944c94b3f849b` | yes | yes | 533 | **532 / 532 OK** (the 533rd is `SHA256SUMS-engineer.txt` itself) | 0 / 0 |
| `RFQ-Owner-Cloudflare-RC2.zip` | `0f7964b15720f57a92ac6b9f2c579203e789bd766fa309c0b335ab8ac718645c` | yes | yes | 16 | **15 / 15 OK** | 0 / 0 |
| `RFQ-Owner-Local-Backup-RC2.zip` | `25279c450f2923716f34ef80d051718b20a373dc0095454eb0836f65338557dc` | yes | yes | 9 | **8 / 8 OK** | 0 / 0 |

### The packaged restore, end to end

`python qa/rc2/recovery/scripts/q5_packaged_drill.py --work E:/dvp-recovery-work --out qa/rc2/recovery/evidence/q5`
(`qa/rc2/packaged/scripts/drill_api.py` and `seed_env.py` are used unmodified; the new script
only orchestrates them, seeds the multi-platform RFQ and compares the result.)

| Step | Result |
|---|---|
| init A (`db/init-db.py`) | 32 tables, `integrity: ok` |
| seed A | 12 RFQs, 20 suppliers, 3 platforms; then `RFQ-0009` published to **three** platforms |
| `backup_create` full **without** approval | refused, `approval_required` (single-use, filed + decided as the owner) |
| owner-backup `keygen` | AES key outside the backup folder |
| owner-backup `run --mode full` | job → poll → download → verify → encrypt |
| archive | `owner-backup-full-20261217T155325Z-bj600f48.zip.enc`, 29 220 bytes, `83eae4b3…` |
| `verify` | OK, 34 files, every member matches `checksums.sha256` |
| `restore-plan` | ordered steps, writes nothing |
| decrypt (packaged module, no `decrypt` subcommand) | plaintext 28 925 bytes, `29e54b61…` = the header's `plain_sha256` |
| second engineer extraction | 532/532 `OK` (a genuinely clean target) |
| init B, bridge B on a second port, bootstrap + client | OK |
| `restore_preview` | plan, `writes: 0` |
| `restore_apply` | **complete**, journal `d0ab45b1e56aa354`, 94 writes |
| A vs archive vs B | `verify` ok: **true** |

Preserved (A → B): 11/11 record ids carried, 11/11 record bodies identical, `reporting` 11/11,
`collection` 11/11, dispatches 33/33, quotations 14/14, supplier contacts 7/7, emails 3/3
(`sent` → `held` by design), **attachments 6/6 byte-identical**, 0 orphans, 0 unmatched blobs,
0 send/publish audit rows, soft-deleted `RFQ-0007` not resurrected.

### The finding this drill reproduces — and why

The packaged engine is the **pre-correction** revision, and the drill proves it:

```
"packaged_engine": {"VERSION.json": {"source": {"commit": "d50d17e6…"}},
                    "restore_has_delivery_restore": false,
                    "restore_has_journal_source_sha256": false,
                    "intake_carries_delivery": false}
```

Consequences, measured on the packaged restore:

| Fact | Result |
|---|---|
| `RFQ-0009` delivery entries on B | **0** (`delivery_cleared: 11/11`; `multi_platform_identical: false`) |
| findings | `restore_drops_delivery_provenance` (documentation-gap) |
| `restore_journal` | no `source_sha256` column; `archive_sha256 = 98347fba…` (derived); the owner's `29e54b61…` appears nowhere in the journal |
| everything else | preserved (above) |

So: **the three `d50d17e` packages verify, extract and restore correctly, and they carry the
`delivery[]`/journal defects.** The correction on `rc2/recovery` is not inside them. Per the
release rule, a package ships the revision it was built from: **a rebuild at/after this commit is
required before the fixed recovery engine can be delivered**, and the rebuilt ZIPs get new
hashes. Until then, this drill is the honest evidence for the *packaged* engine, and the Q2/Q3
evidence is the honest evidence for the corrected one.

---

## Regression state

| Run | Revision | Result |
|---|---|---|
| the five recovery suites + the new one (`test_backup_rc2 test_restore_rc2 test_backup_jobs test_backup_restore test_central test_recovery_integrity`) | baseline `be4fb86` before any edit | **128 tests, OK** |
| the same six suites | this commit | **141 tests, OK** (490.8 s) — 128 existing + 13 new |
| ten suites (`… + test_production_safety test_service_admin_routes test_bridge test_rc1_binding`) | this commit | **285 tests, 1 error, 1 skipped**; the error is `test_bridge.PackagingTests.test_engineer_package_is_built_from_source_and_leaks_nothing`, which refuses to build because this worktree has no built `app/frontend/dist` — it fails identically on `be4fb86` (re-run in a fresh worktree, 2.5 s, `FAILED (errors=1)`), so it is environmental and pre-existing, not caused here |

## Blocker

None for the questions themselves. One delivery blocker, stated plainly: the current
`dist/` packages were built at `d50d17e`, so they do **not** contain the `delivery[]` or journal
corrections; rebuilding the three archives from `rc2/recovery` (and publishing the new SHA-256s)
is required before release. That packaging step is outside this task's scope.
