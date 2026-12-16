# owner-backup — the owner's own copy of the RFQ Desk data

One file, standard library only, no service account, no dashboard. It asks the engineer's bridge
for a backup of the whole database, downloads it over a single-use link, encrypts it with
AES-256-GCM on arrival, verifies every byte against the manifest, and keeps a rotating set on a
disk the engineer cannot reach. If the engineer's server is lost, this copy is what rebuilds it.

Full procedure, threat model and retention policy: `docs/OWNER_LOCAL_BACKUP.md` (shipped beside
this file in the package).

---

## 1. Install

```text
C:\RFQ-Owner-Backup\
  tool\owner_backup.py        <- this file
  backups\                    <- archives (NOT a share the engineer controls)
  logs\                       <- log.jsonl, NOTIFY.txt, schedule.json
  keys\backup.key             <- outside backups\
  secrets\backup-token.txt    <- the restricted credential, owner-only ACL
```

Python 3.10+ from python.org. `cryptography` is needed for encryption:

```bash
python -m pip install cryptography
```

Without it, `run` refuses (`encryption_unavailable`) instead of storing plaintext while claiming
otherwise. `--allow-plaintext` is a deliberate, recorded downgrade for a test machine only.

## 2. Create the encryption key

```bash
python C:\RFQ-Owner-Backup\tool\owner_backup.py keygen --key-file C:\RFQ-Owner-Backup\keys\backup.key
```

* The key is written with an owner-only ACL (Windows) or mode 600 (POSIX).
* `keygen` refuses a key path inside `backup_dir` — a key next to the archives protects nothing.
* **Back the key up separately** (password manager, or a printed copy in a safe). Every archive
  becomes unreadable without it; there is no recovery path and no key escrow.
* `--force` overwrites an existing key and makes every existing archive unreadable. It exists so
  a lost key can be replaced loudly, never quietly.

## 3. Configure

Copy `config.sample.json` to `%LOCALAPPDATA%\RFQ-Owner-Backup\config.json` (or anywhere, and
pass `--config`, or set `OWNER_BACKUP_CONFIG`) and replace every placeholder. The file contains
paths and limits only: **the credential never goes in it**.

```json
{
  "base_url": "https://rfq-desk-engineer.example.com",
  "token_file": "C:\\RFQ-Owner-Backup\\secrets\\backup-token.txt",
  "backup_dir": "C:\\RFQ-Owner-Backup\\backups",
  "log_dir": "C:\\RFQ-Owner-Backup\\logs",
  "key_file": "C:\\RFQ-Owner-Backup\\keys\\backup.key",
  "encrypt": true,
  "allow_plaintext": false,
  "retention": { "full": 8, "incremental": 14, "archive": null }
}
```

Validation refuses, before any network call: a missing `base_url`; `http` to anything but
loopback; a `log_dir` inside `backup_dir`; an unknown retention class; a non-positive count.

The credential can also come from `OWNER_BACKUP_TOKEN` in the environment, which wins over
`token_file`. The token file must be readable by the owner account only — inherited ACEs (which
include `BUILTIN\Users`) are refused rather than warned about:

```
icacls "C:\RFQ-Owner-Backup\secrets\backup-token.txt" /inheritance:r /grant:r "%USERNAME%:F"
```

## 4. Prove it works, once, by hand

```bash
python owner_backup.py run --mode full --config <config path>
python owner_backup.py status --config <config path>
python owner_backup.py verify "C:\RFQ-Owner-Backup\backups\<archive>.rfqb" --config <config path>
python owner_backup.py restore-plan "C:\RFQ-Owner-Backup\backups\<archive>.rfqb" --config <config path>
```

`verify` re-reads the container, checks the framing, the AES-GCM tag of every frame, the
archive's member CRCs and the advertised SHA-256. `restore-plan` prints what a restore would do
and writes nothing — it is the safe way to answer "is this copy usable?".

A first `run` may legitimately fail with `approval_required`: a full database copy is an owner
decision, not a credential's. Approve the request in the owner console and run it again. That is
the designed two-step, not a misconfiguration.

## 5. Schedule it (Windows)

```bash
python owner_backup.py schedule install --dry-run --config <config path>   # prints, runs nothing
python owner_backup.py schedule install --config <config path>             # installs
python owner_backup.py schedule remove  --dry-run --config <config path>   # shows the removal
python owner_backup.py schedule remove  --config <config path>             # removes
```

The exact tasks it installs, under the task folder `RFQ Owner Backup`:

```
schtasks /Create /F /TN "RFQ Owner Backup\Incremental" /SC DAILY   /ST 02:15 /TR "<python>" "<tool>" run --mode incremental --config "<config>" /RL LIMITED
schtasks /Create /F /TN "RFQ Owner Backup\Full"        /SC WEEKLY  /D SUN /ST 03:15 /TR "<python>" "<tool>" run --mode full        --config "<config>" /RL LIMITED
schtasks /Create /F /TN "RFQ Owner Backup\Archive"     /SC MONTHLY /D 1   /ST 04:15 /TR "<python>" "<tool>" run --mode archive     --config "<config>" /RL LIMITED
```

and to remove them:

```
schtasks /Delete /F /TN "RFQ Owner Backup\Incremental"
schtasks /Delete /F /TN "RFQ Owner Backup\Full"
schtasks /Delete /F /TN "RFQ Owner Backup\Archive"
```

Times and the weekly day come from `schedule` in the config. `--dry-run` prints the commands and
executes none of them, so nothing is installed by an accident. `schtasks` is Windows-only; on
another OS the tool refuses to execute and prints the commands for your own scheduler.

## 6. Day-to-day

| Command | What it does |
|---|---|
| `run --mode incremental` | daily delta; falls back to a full snapshot only if the server has nothing to continue, and records that in the log |
| `run --mode full` | complete copy; needs the owner approval |
| `run --mode archive` | a kept-as-is copy that retention never prunes (`retention.archive` is `null` by design) |
| `status` | last success, last failure, missed schedules, next expected run |
| `verify <archive>` | re-read one archive: container, tags, members, digests |
| `restore-plan <archive>` | what a restore would create/update/skip — writes nothing |

Exit codes: `0` ok, `2` a run or verification failed (and `NOTIFY.txt` was written next to the
log), `3` the configuration, credential or key was refused before anything was attempted.

## 7. Honest limits

* It protects against **loss**, not against an admin who corrupts data *before* a backup is
  taken. An archive is only as good as the moment it was made.
* The credential it holds can take a backup and read its own archives — nothing else. It cannot
  read records, publish, or restore over the engineer's data.
* The key is the single point of failure for confidentiality *and* for recovery. Two copies,
  two locations, neither of them the backup folder.
* It does not replace the engineer's own backup: this is the copy that survives the engineer.
