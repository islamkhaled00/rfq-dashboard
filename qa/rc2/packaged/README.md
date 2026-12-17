# RC.2 packaged disaster recovery — drill evidence

A real backup → download → encrypt → decrypt → verify → **restore-execute** cycle, run entirely
from the extracted release archives (`rc2-pack/dist/`), on two isolated environments built from
those archives and not from the repository:

```
A  engineer package, own data dir, port 8811   — the deployment that has the data
C  owner-backup package, own key + archives    — the owner's machine
B  a *second, clean* engineer package, own data dir, port 8812 — the disaster target
```

Nothing here runs against production, Cloudflare, a mail provider or a platform connector. Both
bridges are loopback-only and were started from the extracted tree with
`PYTHONPATH=<pkg>/app/backend python -m ai_bridge`.

## 1. Archives used (verified first, as required)

| Package | sha256 | Matches `dist/rc2-packages.json` | Members checked |
|---|---|---|---|
| `RFQ-Desk-Engineer-RC2.zip` | `c78a071a99c5ecbf86734d372cee159e94883c7b1efa8015c961e34a8fb66a5c` | yes | 531/531 `OK` |
| `RFQ-Owner-Local-Backup-RC2.zip` | `aec49af197d825d73ee2309722fdb25f2e0df8aa3548799c4e5b41927ff41ac3` | yes | 8/8 `OK` |

`RFQ-Owner-Cloudflare-RC2.zip` (`c4d387f3cf90b4dba26b9218851bb20237a06957a1e3a9538b2eb3add6c69e4f`)
is the Worker half; it is not part of this data drill and is covered by
`docs/rc2/RC2-PRODUCTION-UPGRADE.md`.

## 2. Commands, exit codes, durations

Full machine-readable list: `evidence/step-log.json`. Raw output for every step: `evidence/`.

| # | Step | Exit | ms |
|---|---|---|---|
| 1 | `sha256sum` both archives | 0 | 137 |
| 2–3 | extract engineer package → A, `sha256sum -c SHA256SUMS-engineer.txt` | 0 | 890 + 512 |
| 4 | `db/init-db.py --data-dir A/data` | 0 | 2177 (31 tables, integrity ok) |
| 5 | `seed_env.py` (50 RFQs, 20 suppliers, mixed states, 1 soft-deleted) | 0 | 1881 |
| 6 | start bridge A on 8811 | 0 | — |
| 7 | redeem single-use owner bootstrap → owner cookie | 0 | 407 |
| 8 | create owner-kind all-platform client | 0 | 290 |
| 9 | `POST /api/ai/config {"enabled":true}` (intake ships disabled) | 0 | 302 |
| 10 | `backup_create` full **without** approval | 1 | 324 → `428 approval_required … (request one for params 2aaef98dd5a3)` |
| 11 | file approval as the client, decide it as the owner | 0 | 284 |
| 12 | extract owner-backup package → C, verify members | 0 | 135 |
| 13 | `owner_backup.py keygen` | 0 | 239 |
| 14 | `owner_backup.py run --mode full` | 0 | 5977 |
| 15 | `owner_backup.py verify <archive>` | 0 | 268 |
| 16 | `owner_backup.py restore-plan <archive>` | 0 | 293 |
| 17 | decrypt (packaged module; **no CLI subcommand**) | 0 | 397 |
| 18–19 | extract engineer package → B, init a fresh DB | 0 | 1791 + 2493 |
| 20–21 | start bridge B on 8812, owner session + owner-kind client | 0 | 723 |
| 22 | `restore_preview` | 0 | 576 |
| 23 | `restore_apply` (`restore.execute`) | 0 | 791 |
| 24 | compare A / archive / B, re-hash every attachment | 0 | 368 |
| 25 | restore-engine prohibitions + journal row | 0 | 425 |

### The approval, filed the way the bridge requires

Reading `ai_bridge/server.py` (the `POST /api/ai/approvals` branch) and
`ai_bridge/approvals.py`: an approval is bound to `(client, tool, target, params_digest)`, must be
filed by a **client credential** (the owner's own browser session is refused with
`a client credential must request its own approval`), and is decided by an **owner session**.
So the drill did exactly that:

```
1. backup_create            -> 428 approval_required (params 2aaef98dd5a3)
2. POST /api/ai/approvals   {tool: "backup_create", target: "database",
                             params: {kind: "full", attachments: true}}      -> 200, pending
3. POST /api/ai/approvals/J88b5hi9uMylI6iiUBcqBBFt/decision
                            {decision: "approve"}   (cookie rfq_owner)      -> 200, approved
4. owner_backup.py run --mode full                                          -> job, archive
```

The bridge itself builds the normalised params (`_backup_request`) on both sides, so the digest the
tool later consumes is the digest the owner approved. The same digest `2aaef98dd5a3` appears in
`docs/rc2/RC2-PACKAGE-EVIDENCE.md` for the packaged interop run — independent corroboration.

## 3. The archive

```
job            bj-da7ff2d08568ad47   (kind full, backup_id bk-20261217T115912Z-218e64e4)
encrypted      owner-backup-full-20261217T115912Z-bjda7ff2.zip.enc   75273 bytes
verify         OK  plaintext 74978 bytes  sha256 ddd8d52a5c47d380a508263359fd76e65f9f10bf03f9f0a50c132c736cd16e5c
               AES-256-GCM, 90 members, every member matches checksums.sha256
restore-plan   7 ordered steps, writes nothing
decrypt        74978 bytes; sha256 of the plaintext == the header's plain_sha256
```

**There is no `decrypt` subcommand.** `owner_backup.py --help` offers
`run | verify | restore-plan | schedule | status | keygen`. The packaged docs specify the container
byte layout ("so the bytes are not a private mystery", `docs/OWNER_LOCAL_BACKUP.md` §6) and say
`verify` "decrypts to a temp folder when the archive is encrypted". The drill therefore used the
packaged module's own `decrypt_file()` — the function `verify` itself calls — with the packaged
`load_key()`. The result is checked against the header: `plaintext_sha256 == plain_sha256`.

## 4. Comparison: A (source) → archive manifest → B (restored)

| Table | A | archive `manifest.counts` | B | Note |
|---|---|---|---|---|
| requests (`central_drafts`) | 50 | 49 | 49 | 1 soft-deleted record is carried in `deleted.json`, not as a live row |
| revisions | 50 | 49 | 49 | |
| events | 50 | — | 49 | destination-side `central_events` for the restore |
| suppliers | 20 | 20 | 20 | |
| supplier_contacts | 7 | 7 | 7 | |
| dispatches | 151 | 148 | 148 | the soft-deleted record's 3 dispatches travel only in the archive |
| quotations | 71 | 68 | 68 | same, 3 quotations |
| emails | 12 | 12 | 12 | states coerced (below) |
| attachments | 24 | 24 | 24 | 112128 bytes, every blob re-hashed |
| audit | 12 | 7 (producer) | 5 (destination only) | audit is never restored, by design |
| approvals | 1 | — | 0 | never imported |
| restore_journal | — | — | 1 | `3a1ff40c731bd894` |

Verification detail (`evidence/25-verify.json`):

| Check | Result |
|---|---|
| record ids on B == ids the archive carries | true (49) |
| record **body** identical (all fields except `status`) | 49/49 |
| `reporting.platformId` + `reporting.reference` preserved | 49/49 |
| collection (`active`/`deleted`) preserved | 49/49 |
| status forced to `pending` (documented restore rule) | 49/49; 14 changed value |
| `targets` / `approved_hash` / `delivery` cleared | 49/49 each |
| supplier → rfq (`dispatches`) | identical, 148 = 148 |
| quotation → rfq, quotation → supplier | identical, 68 = 68 |
| supplier contacts | identical, 7 = 7 |
| email rows (id + rfq binding) | identical, 12 = 12 |
| attachment bytes, re-hashed from `<data>/blobs/<aa>/<sha256>` | **24/24 byte-identical** |
| soft-deleted record | A has `RFQ-0007`; archive carries it in `deleted.json` and reports `soft_deleted: 1`; **B does not resurrect it** |
| email states | A `{draft:4, held:4, sent:4}` → B `{draft:4, held:8}`; the 4 `sent` rows become `held` (`restore_email_state_downgraded`) |
| emails sent / publications attempted during restore | **0** — no `send_*`/`publish_*` audit row on B; `Restore.prohibitions()` reports `imports_send_or_publish: []` |
| integrity / orphans after apply | `integrity_check: ok`, 0 orphans, 0 unmatched attachments |
| `restore_apply` journal | `3a1ff40c731bd894`, status `complete`, 328 writes |

### An important, correct-by-design absence

A full owner backup **excludes soft-deleted records from the record set**. `ai_bridge/backup.py`
(`_select`) pushes `record.collection == 'deleted'` into `soft_deleted`, reports the count in the
manifest, and writes the records to `deleted.json`. After a restore, that record is therefore
**absent**, not "still soft-deleted" — and, critically, it is not silently promoted back to
`active`. Anyone verifying a real recovery should compare against the manifest's
`requests`/`soft_deleted` pair, not against the raw `central_drafts` count of the lost server.

## 5. Findings

1. **Restore drops publication provenance** (`documentation-gap`). In this dataset the published
   external ids live in `central_drafts.payload.delivery[].externalId` (`PUB-0009`, `PUB-0018`,
   `PUB-0027`, `PUB-0036`, `PUB-0045`). `restore.py::_item` writes restored records with
   `delivery: []` and `targets: []`, so after a disaster recovery the store no longer knows the
   platform-side external id, url or publication timestamp; only `reporting.platformId`/`reference`
   and the archive's `publications.json` survive. `docs/BACKUP-API.md` §4 says external publication
   ids "travel inside each record's reporting metadata" — that is not true for records whose
   provenance is in `delivery[]`. Reproduction: `evidence/25-verify.json` →
   `publications.delivery_external_ids_in_source` vs `delivery_external_ids_on_b`.
2. **The journal binds the derived digest, not the owner's** (`traceability`). `restore_apply`
   checks `confirm` against the owner's archive (`ddd8d52a…`) but the intake view is what the engine
   executes, so `restore_journal.archive_sha256` records `9fb54904609b…`. Joining an owner's
   confirmation to a journal row by `sha256` therefore fails; `plan.archive.source_sha256` is the
   field that carries the owner's digest.
3. **`restore_execute` is not a tool name.** The shipped tool is `restore_apply`, bound to scope
   `restore.execute` (the audit row is `restore.execute`). Task wording aside, that is the only
   restore-execute surface, and it ran.

## 6. Reproduce

```bash
# scripts used (kept here so the drill is re-runnable, not a story)
python qa/rc2/packaged/scripts/seed_env.py  --data-dir <A/data> --rfqs 50 --platforms made-eg,tenders-eg,made-sa
python qa/rc2/packaged/scripts/drill_api.py bootstrap|client|approve-backup|call|counts|verify ...
```

`seed_env.py` imports the packaged `ai_bridge` modules and writes rows through them, so the
synthetic store is a store the bridge itself would produce (same validation, same payload shape,
same content-addressed blob layout). `drill_api.py` drives only shipped surfaces: the owner
bootstrap link, `/api/ai/clients`, `/api/ai/approvals`, `/api/ai/config`, and MCP `tools/call`.
