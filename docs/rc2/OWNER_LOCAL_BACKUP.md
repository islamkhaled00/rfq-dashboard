# Owner local backup (RC.2-E)

`tools/owner-backup/owner_backup.py` keeps a verified, encrypted copy of the RFQ Desk database
and its attachment bytes on the owner's own Windows PC. It is the copy that still exists when
the engineer's server does not.

Plain description of what it buys you: if the engineer's machine is lost, wiped, or its
subscription lapses, the owner holds the bytes needed to rebuild the system. It is **not** a
defence against the engineer's admin account being used to corrupt data before a backup is
taken; that case is called out at the end.

Everything in this tool is Python standard library. Encryption uses the `cryptography` package
when it is installed; if it is not, the tool refuses to run rather than store plaintext while
claiming otherwise.

---

## 1. Requirements

| Requirement | Detail |
|---|---|
| Windows | 10 or 11 (the scheduler uses `schtasks`). Other systems can run `run`/`verify` by hand. |
| Python | 3.10 or newer, from python.org. Standard library only. |
| Optional | `cryptography` for AES-256-GCM: `python -m pip install cryptography` |
| Disk | About 2.5x the size of one archive (current archive + the previous one + staging). |
| Network | HTTPS to the engineer server. Plain HTTP is refused except on loopback (tests only). |

## 2. Install

Run these once, as the Windows account that will own the backups. Paths in the examples use
`C:\RFQ-Owner-Backup`; any folder on any local disk works, but **not** a network share that the
engineer controls, and **not** the folder the engineer's own copies live in.

```
1.  Copy the tool
    C:\RFQ-Owner-Backup\tool\owner_backup.py

2.  Create the folders
    C:\RFQ-Owner-Backup\backups\        <- the archives
    C:\RFQ-Owner-Backup\logs\           <- the log, NOTIFY.txt, schedule.json

3.  Create the encryption key (outside the backup folder)
    python C:\RFQ-Owner-Backup\tool\owner_backup.py keygen ^
        --key-file C:\RFQ-Owner-Backup\keys\backup.key

4.  Save the restricted credential to a file only you can read
    (see section 4; the token goes in this file, never in the script or the config)

5.  Write the config file
    %LOCALAPPDATA%\RFQ-Owner-Backup\config.json     (see section 3)

6.  Prove it works, once, by hand
    python owner_backup.py run --mode full --config <the config path>

7.  See what the schedule would do, without installing it
    python owner_backup.py schedule install --dry-run --config <the config path>

8.  Install the schedule
    python owner_backup.py schedule install --config <the config path>
```

`keygen` (step 3) and the first `run` (step 6) are separate steps on purpose: a run that finds
no key refuses before it contacts the server, so an install where step 3 failed cannot quietly
produce unencrypted copies.

## 3. Configuration

The config is a JSON file. `--config <path>` overrides the default location
(`%LOCALAPPDATA%\RFQ-Owner-Backup\config.json`), and `OWNER_BACKUP_CONFIG` overrides both.

```json
{
  "base_url": "https://rfq-desk-engineer.example.com",
  "token_file": "C:\\RFQ-Owner-Backup\\secrets\\backup-token.txt",
  "backup_dir": "C:\\RFQ-Owner-Backup\\backups",
  "log_dir": "C:\\RFQ-Owner-Backup\\logs",
  "key_file": "C:\\RFQ-Owner-Backup\\keys\\backup.key",
  "encrypt": true,
  "allow_plaintext": false,
  "retention": { "full": 8, "incremental": 14, "archive": null },
  "poll": { "interval": 5, "timeout": 7200 },
  "download_timeout": 120,
  "schedule": {
    "incremental": { "time": "02:15" },
    "full":        { "day": "SUN",  "time": "03:15" },
    "archive":     { "day": "1",    "time": "04:15" }
  },
  "notify": { "toast": false }
}
```

| Key | Meaning |
|---|---|
| `base_url` | The engineer server's address, no trailing `/mcp` and no `/backup/download`. |
| `token_file` | File holding the restricted credential. `OWNER_BACKUP_TOKEN` in the environment wins over it. |
| `token` | Inline credential. Supported but discouraged; the file is easier to protect. |
| `backup_dir` | Where archives are written. `log_dir` may not be inside it. |
| `log_dir` | Defaults to a sibling `owner-backup-logs` folder next to `backup_dir`. |
| `key_file` | Must be outside `backup_dir`, or the tool refuses to run. |
| `encrypt` | `true` (default): AES-256-GCM. `false`: plaintext `.zip`, explicitly logged as not encrypted. |
| `allow_plaintext` | Only matters when `cryptography` is missing. `false` means refuse; `true` means store an unencrypted copy and say so in the log and in the metadata. |
| `retention` | Keep-last-N per class. `archive` is always kept; a number there is ignored. |
| `poll` | Job polling interval and the longest a run waits for the archive. |
| `download_*` | Per-request timeout and the retry backoff base (seconds). |
| `schedule` | Times used when building the `schtasks` commands. |
| `notify.toast` | Also raise a `msg.exe` message on failure (in addition to `NOTIFY.txt`). |

## 4. The credential

The tool never accepts a master token, and never contains one. It expects a client credential
created in the owner console with exactly these scopes:

```
backup.create      queue a backup job
backup.read        read a job's state and progress
backup.download    ask for a single-use download link
backup.verify      (optional) ask the server to re-verify its own copy
```

`backup.create` is itself an owner-approval operation on the bridge: a full-database job is
refused with `approval_required` until the owner approves that exact job in the owner console.
That is deliberate — a credential alone should not be able to pull a database copy.

Ways to supply the token, in order of preference:

1. `token_file` pointing at a file the tool checks is owner-only (no inherited ACL, no
   `BUILTIN\Users` entry). A readable-by-others credential file is refused, not warned about.
2. `OWNER_BACKUP_TOKEN` in the environment. Convenient for a task's environment block; keep it
   out of shell history.
3. `token` inside the config file. Works, but the config then holds the secret.

The credential is registered with the log scrubber the moment it is read: every log line, and
`NOTIFY.txt`, is passed through `scrub()` first. That function removes the literal credential,
any `Authorization: Bearer …` value and any `?t=…` link token, whether the tool produced them
or a server error message echoed them. The test suite asserts a token never reaches the log or
the notification file.

## 5. Folder layout

```
C:\RFQ-Owner-Backup\
├─ tool\owner_backup.py                       the tool (no secrets inside)
├─ keys\backup.key                            0600-equivalent; AES-256-GCM key + metadata
├─ secrets\backup-token.txt                   0600-equivalent; restricted credential
├─ backups\                                   retention only ever touches this folder
│  ├─ owner-backup-full-20261214T031502Z-3f2a91cd.zip.enc
│  ├─ owner-backup-full-20261214T031502Z-3f2a91cd.zip.enc.json   (sidecar metadata)
│  ├─ owner-backup-incremental-20261214T021503Z-aa17b3c9.zip.enc
│  ├─ owner-backup-archive-20261201T041500Z-77be02da.zip.enc
│  └─ …                                        (.zip.part / .resume.json only during a run)
└─ logs\
   ├─ owner-backup.jsonl                       append-only JSONL
   ├─ schedule.json                            written by `schedule install`
   └─ NOTIFY.txt                                only exists after a failure
```

Rules the tool enforces:

* the log is **never** inside `backups\`; a config that says otherwise is refused;
* the key is **never** inside `backups\`; both `keygen` and `run` refuse;
* retention only deletes files that match the archive naming pattern **and** carry verified
  sidecar metadata, so a stray file a person put in the folder is left alone;
* a partially downloaded file is named `*.part` and is deleted on failure.

Archive names carry the class, the UTC stamp and the first eight characters of the job id:
`owner-backup-<full|incremental|archive>-<YYYYmmddTHHMMSSZ>-<job8>.zip[.enc]`. The sidecar
`<name>.json` records the job id, both digests, whether the file is encrypted, the server's job
kind and whether that matched the requested class.

## 6. Key management

```
python owner_backup.py keygen --key-file <path>          create (refuses to overwrite)
python owner_backup.py keygen --key-file <path> --force  overwrite: existing archives become unreadable
```

* The key is 32 random bytes from the OS CSPRNG, stored base64 in a JSON envelope with its
  algorithm (`AES-256-GCM`), so a future tool can tell what it is.
* Permissions are rewritten to the current account only: `chmod 600` on POSIX, `icacls
  /inheritance:r /grant:r "<user>:F"` on Windows. `load_key` re-checks and refuses a key other
  accounts can read.
* **Back the key up separately from the backups.** A key sitting next to the encrypted archive
  protects nothing: one stolen folder would then contain both. Put it on a USB stick in a
  drawer, or in the owner's password manager as a file attachment.
* Losing the key loses every archive. There is no recovery path and no back door — that is what
  encryption means. The tool will not rotate a key automatically.
* Rotation is intentionally manual: create a new key elsewhere, change `key_file`, and keep the
  old key until the old archives have aged out. Archives name the algorithm, not the key id, so
  after rotation `verify` on an old archive needs the old key put back temporarily.

### Container format (so the bytes are not a private mystery)

```
b"RFQBK01\n" | 4-byte big-endian header length | header JSON
             | frames: [4-byte length][AES-256-GCM ciphertext+tag] ...
```

Header JSON: `v`, `alg`, `chunk` (bytes per frame), `nonce` (base64, 12 bytes),
`plain_bytes`, `plain_sha256`, `frames`, `archive`. Each frame's nonce is
`base[0:4] || frame_index(8 bytes)`; its associated data is the header bytes plus the frame
index. Consequences: a modified header, a reordered frame, a removed frame or a truncated file
fails authentication instead of decrypting into something plausible. A plaintext archive is
simply a ZIP, and `verify` accepts both.

## 7. Commands

| Command | What it does |
|---|---|
| `run --mode full\|incremental\|archive` | Queue, wait, download, verify, encrypt, store, prune. Exit 0 on success. |
| `verify <archive>` | Whole-file digest, then every member against `checksums.sha256`; decrypts to a temp folder when the archive is encrypted. |
| `restore-plan <archive>` | Prints the ordered restore steps for that archive. It prints, it does not restore. |
| `schedule install` / `schedule remove` | Writes or deletes the three `schtasks` entries. Prints every exact command first. |
| `status` | Last success per class, last failure, schedule state, missed-schedule findings. `--json` for machines. |
| `keygen` | Creates the key file (see section 6). |

Exit codes:

| Code | Meaning |
|---|---|
| `0` | Success. |
| `2` | A run or a verification failed. `NOTIFY.txt` was written. Nothing was deleted. |
| `3` | The tool refused to start: missing/incomplete config, missing credential, missing key, key or credential readable by others, key inside the backup folder. |

## 8. The schedule

| Task name (`RFQ Owner Backup\…`) | Trigger | Command |
|---|---|---|
| `Incremental` | daily, 02:15 | `run --mode incremental --config <config>` |
| `Full` | weekly, Sunday 03:15 | `run --mode full --config <config>` |
| `Archive` | monthly, day 1, 04:15 | `run --mode archive --config <config>` |

`schedule install` builds those with `schtasks /Create /F /TN "RFQ Owner Backup\Incremental"
/SC DAILY /ST 02:15 /TR "\"<python>\" \"<script>\" run --mode incremental --config
\"<config>\"" /RL LIMITED`, prints each one exactly, writes `logs\schedule.json`, and only then
runs it. `--dry-run` prints the same lines and does not execute anything; the test suite uses an
injected runner and asserts schtasks is never called.

Operational notes:

* The tasks run as the account that installed them, at `LIMITED` run level — no elevation, no
  service account.
* `schtasks` defaults to "run only when the user is logged on". For a laptop that is the right
  default (a backup that needs an unlocked profile is better than none), but it means a PC that
  is shut down at 02:15 misses the run — see section 11.
* Times in the config are 24-hour local time in the PC's timezone. The archives are stamped in
  UTC; Cairo summer time therefore never produces a duplicate or missing archive name.
* `schedule remove` deletes all three tasks. A task that was never created is reported by
  `schtasks` and ignored, so removal is safe to repeat.
* Changing the times means: edit the config, `schedule remove`, `schedule install`.

## 9. Retention

Retention runs only after a new archive has been verified, and only inside `backup_dir`.

| Rule | Behaviour |
|---|---|
| Keep last N per class | `retention.full` (default 8), `retention.incremental` (default 14). Older verified copies beyond N are deleted. |
| The archive class is forever | `owner-backup-archive-*` files are **never** deleted automatically, whatever the config says. A monthly copy is meant to outlive every mistake. |
| Never delete the last known good backup | Deleting candidates is refused if it would leave zero verified copies. This is why a failed verification never ends in an empty folder. |
| Unverified or unknown files are never deleted | A file with no sidecar, or one whose sidecar says `verified: false`, is kept. The tool does not delete what it cannot prove is redundant. |
| N can never mean zero | A typo'd `0` is clamped to `1`, so a class always keeps its newest copy. |
| Only verified files count | A `.part`, a `.resume.json`, a person's own file, or an archive whose sidecar is missing is ignored by the plan. |

Order of work inside a run: the new archive is downloaded to `*.part`, verified, encrypted,
renamed into place, given its sidecar, **and only then** does retention run with the new file
explicitly protected. A run that fails before the rename leaves the folder exactly as it was.

## 10. What "verified" means, in order

1. The download is complete: bytes on disk equal the `bytes` the job reported.
2. The whole-file SHA-256 equals the job's `sha256`, which the server computed over its own
   archive before offering it.
3. The single-use link's advertised `sha256`/`bytes` agree with the job result (a link that
   disagrees is refused before the transfer starts).
4. Inside the ZIP: `checksums.sha256` exists, lists every member except itself, matches the
   member list exactly, and every member's digest matches.
5. `manifest.json` exists and parses. Member names are checked for absolute paths, `..` and
   drive letters, so a crafted archive cannot escape an extraction folder.
6. When encrypted: the container header authenticates each frame, and its `plain_sha256` must
   equal the digest of the ZIP that comes out — a valid-but-different archive cannot be
   substituted.

Only after all six does the file get its `verified: true` sidecar and become eligible for
retention.

## 11. Logs, status, notifications

`logs\owner-backup.jsonl` is append-only, one JSON object per line, flushed and fsynced per
event. Nothing truncates or rotates it. Events: `backup_started`, `job_payload_accepted`/
`job_payload_retry`, `job_created`, `mode_downgraded`, `job_progress`, `job_succeeded`,
`download_link_issued`, `download_complete`, `download_retry`, `download_range_unsupported`,
`download_verified`, `archive_verified`, `archive_encrypted`, `backup_ok`, `retention_plan`,
`retention_deleted`, `backup_failed`, `run_refused`, `notify_written`, `verify_ok`,
`verify_failed`, `restore_plan`, `key_created`, `schedule_installed`, `schedule_removed`.

`status` prints, in plain text or `--json`:

* the config path, backup folder, archive count and total size;
* the last success overall and per class (timestamp, file, size);
* the last failure (timestamp, reason);
* whether the schedule is installed, from `logs\schedule.json`;
* missed schedules — per installed class, the age of the last success against a window plus
  grace: incremental 24h + 4h, full 7d + 12h, archive 31d + 24h. A class that has never
  succeeded is reported as missed;
* how encryption is provided (`AES-256-GCM (cryptography x.y)` or `unavailable`).

A failure exits `2`, writes `logs\NOTIFY.txt` (timestamp, mode, reason, and the sentence that
nothing was deleted), and, with `notify.toast` or `--toast`, sends a `msg.exe` message to the
console session. A toast is best-effort: if no one is logged on it does nothing.

Typical weekly habit for the owner: open `status`. Three lines matter — last success recent
enough, no `MISSED`, no `NOTIFY.txt` in the log folder.

## 12. When the owner's PC is offline

Nothing here runs while the PC is off; there is no cloud component and no catch-up burst on the
next boot. Three consequences, all acceptable but worth stating:

1. **The engineer-side copies are the backstop.** The bridge keeps its own archives for 72 hours
   (`RFQ_BACKUP_RETENTION_HOURS`). If the owner's PC is away for a weekend, the engineer-side
   copies taken for other reasons still cover that window, and the next owner run pulls a fresh
   full copy that reflects the current database.
2. **A missed run is visible, not silent.** `status` reports it (section 11). Nothing "makes up"
   for it by running three backups at once on Monday morning.
3. **A long outage means one fresh copy, not a chain.** Come back after two weeks and the next
   run is a normal full/incremental request against the current data; the archives that were
   missed simply never existed. Nothing in the folder was deleted, so the last good copy before
   the outage is still there.

If the engineer server itself is unreachable, every call fails with a clear message
(`bridge_unreachable`, `download_refused`, `job_timeout`), the run exits 2, and `NOTIFY.txt`
records it. That is the correct outcome: an unreachable server must never look like a successful
backup.

## 13. Recovery

`restore-plan <archive>` verifies the archive and prints the ordered steps: keep the archive,
copy the live database aside, extract to a scratch folder, verify again, restore database then
attachment blobs by their SHA-256 paths, start the bridge, compare counts against
`manifest.json`. It performs none of those steps. The engine-side restore engine (RC.2-C,
`ai_bridge/restore.py`) is the transactional path on the server; this document is the owner's
side of the same operation.

Practice once: take a full archive, run `restore-plan` on it, and read the output. A restore
plan nobody has ever read is not a plan.

## 14. What this protects against — and what it does not

Protects against:

* the engineer's server being lost, corrupted, re-imaged or decommissioned;
* the engineer's business ending while the owner still needs the data;
* a bad restore on the server destroying the only copy;
* silent corruption, because every copy is verified twice before it is kept.

Does **not** protect against:

* **a malicious engineer administrator.** An admin who can write to the live database can hand
  this tool a self-consistent archive of tampered data; the checksums prove the bytes arrived
  intact, not that they are the truth. Mitigating that needs an independent audit trail the
  engineer cannot rewrite, not a backup tool. The bridge's audit log, the owner console and
  contract terms are the relevant controls.
* **ransomware or theft on the owner's PC.** An encrypted archive protects confidentiality when
  the file leaves the machine; it does not stop the machine's own user (or malware running as
  that user) from deleting the folder, and the key is on the same machine. Keep a second copy
  of the newest archive and the key elsewhere periodically.
* **a lost key** — see section 6.
* **a wrong clock.** `status` compares timestamps; a PC whose clock jumps can show a false
  "missed". Archive names are UTC and monotonic in practice, so retention is unaffected.

## 15. The bridge contract this tool speaks

Everything is MCP JSON-RPC over `POST <base_url>/mcp` with `Authorization: Bearer <credential>`,
stateless (`initialize` once, then `tools/call`).

| Tool | Arguments used | Response read |
|---|---|---|
| `backup_create` | `{"kind": "<full\|incremental>", "include_attachments": true}`, falling back to `{"include_attachments": true}` on an argument error | `job.id`, `job.request.kind` |
| `backup_status` | `{"id": "<job>"}` | `job.state`, `job.progress`, `job.stage`, `job.error`, `job.result.bytes`, `job.result.sha256` |
| `backup_download_link` | `{"id": "<job>"}` | `url`, `bytes`, `sha256`, `expires_in`, `single_use` |

`GET <url>` with the same bearer credential streams the archive. Range requests are used when
the server answers `206`; a server that ignores `Range` (a `200`) causes a clean restart from
zero, recorded as `download_range_unsupported`.

Two honest limits in the current bridge revision:

* **`kind` is not always honoured.** RC.2-B's `backup_create` takes `platforms` and
  `include_attachments`; a `kind` it does not understand is ignored, so an "incremental" run can
  return a full snapshot. Rather than file that under the incremental class silently, the tool
  compares the requested class with `job.request.kind`, logs `mode_downgraded`, prints a warning
  and records `mode_honoured: false` in the sidecar. `full` and `archive` are satisfied by a
  database/full snapshot; `incremental` is only honoured when the server says `incremental`.
* **the archive must carry `checksums.sha256`.** The RC.2-A writer does; the RC.2-B default
  runner's archive does not, and this tool refuses such an archive
  (`archive_checksums_missing`) instead of storing something it cannot verify. The merged bridge
  must serve the RC.2-A archive format for owner backups.

## 16. Troubleshooting

| Message | Cause | Fix |
|---|---|---|
| `config_not_found` | No config at the given/default path | Write `config.json` (section 3) or pass `--config`. |
| `credential_missing` | No `token`/`token_file`/`OWNER_BACKUP_TOKEN` | Create the restricted client and store its token (section 4). |
| `credential_permissions` | Token file readable by other accounts | `icacls <file> /inheritance:r /grant:r "%USERNAME%:F"` |
| `key_missing` | `encrypt: true` and no key file | `keygen`, or restore the key from its offline copy. |
| `key_permissions` / `key_inside_backup_dir` | Key is too readable or in the wrong place | Move it outside `backups\`, restrict the ACL. |
| `encryption_unavailable` | `cryptography` not installed | `python -m pip install cryptography`, or set `allow_plaintext: true` deliberately. |
| `approval_required` | Full database copies need owner approval | Approve that job in the owner console, then run again. |
| `job_timeout` | Archive still building after `poll.timeout` | Raise the timeout, or check the bridge; the job may have finished later. |
| `download_refused` (401/403) | Link expired or belongs to another credential | Run again; links are single-use and short-lived by design. |
| `sha256_mismatch` / `short_read` | Transfer was corrupted | Run again. The partial file was discarded; the previous copy is untouched. |
| `archive_checksums_missing` | Server archive predates the RC.2-A format | Update the bridge; nothing is stored. |
| `archive_member_mismatch` | A member does not match its recorded digest | Do not restore that archive; take a new copy and investigate the server. |
| `schedule_create_failed` | `schtasks` refused (policy, permissions) | Read the printed command, run it by hand in an elevated shell, or ask IT. |
| `schedule_windows_only` | `schedule install` on a non-Windows machine | Add the printed commands to the local scheduler by hand. |

## 17. Tests

`tools/owner-backup/test_owner_backup.py` — `unittest`, standard library only, 41 tests, no
network beyond `127.0.0.1`, and no `schtasks` execution:

```
python -m unittest discover -s tools/owner-backup -v
```

Covered: retention keeps last N and never deletes the last known good copy, the archive class is
protected, partial downloads are discarded and never replace a good copy, checksum mismatches
are refused, missing or group-readable keys refuse to run, Range resume assembles the archive
correctly against a fake HTTP server on loopback (and restarts cleanly when Range is ignored),
missed-schedule detection, `schedule install` prints without executing (injected runner),
`mode_downgraded` is recorded when the server builds a full copy, and the credential never
appears in the log or in `NOTIFY.txt`.
