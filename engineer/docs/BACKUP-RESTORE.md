# Backup and restore

Two things need protecting on this machine, and they are protected differently:

1. **the data directory** — `rfq.sqlite3` plus the `blobs/` attachment store. Commercial
   records, attachments, audit trail, hashed credentials. Covered by `scripts/backup.py`.
2. **the service credential** — `env/bridge.env`. Small, stable, and **not** part of the
   database backup: store it in the owner's secret manager, not inside an archive that
   travels with the data.

Not covered here, because it is not on this machine: the owner gateway's D1 database
(clients, controls, audit, recovery). The owner backs that up from their own Cloudflare
account. If both sides are lost, the bridge can still serve its own records, but no client
can be authorised until the owner re-issues credentials.

## 1. What a backup contains

`scripts/backup.py` produces `rfq-backup-<UTC timestamp>.zip`:

```
manifest.json        per-file size + SHA-256, table count, timestamp, format version
data/rfq.sqlite3     consistent snapshot via SQLite's backup API (safe while running)
data/blobs/...       content-addressed attachment bytes, unchanged
```

Deliberately excluded: `owner-access.html` (a live single-use code, regenerated on the next
start), and nothing else from the store.

The archive contains credential rows (hashes, never raw secrets) and the full audit trail.
It is written with mode `600` on POSIX. Treat it as confidential: the engineer's own storage,
not a shared drive, not an issue tracker attachment.

## 2. Schedule

| When | What |
|---|---|
| Daily (cron/systemd timer) | `backup.py` into a dedicated directory |
| Before every upgrade | `backup.py`, then verify the archive |
| Before a restore drill | a fresh backup of the current state |
| Before changing `RFQ_ATTACHMENT_*` limits | not required, but cheap |

Example timer (systemd):

```ini
# /etc/systemd/system/rfq-backup.service
[Service]
Type=oneshot
User=rfq
ExecStart=/srv/rfq-desk/.venv/bin/python /srv/rfq-desk/scripts/backup.py \
          --data-dir /srv/rfq-data --out /srv/rfq-backups

# /etc/systemd/system/rfq-backup.timer
[Timer]
OnCalendar=daily
Persistent=true
[Install]
WantedBy=timers.target
```

Retention: keep 14 daily, 8 weekly, and one archive per release. Rotate by deleting the
oldest — never by editing an archive in place.

## 3. Verify a backup (do this, every time)

```bash
python3 scripts/backup.py --data-dir /srv/rfq-data --json | tee /tmp/backup.json
# the printed sha256 is the archive's identity; record it with the run
sha256sum /srv/rfq-backups/rfq-backup-*.zip
```

The backup script already refuses to archive a store whose `PRAGMA integrity_check` is not
`ok`, and it computes the snapshot inside a transaction, so a running bridge cannot produce a
torn file. A backup that cannot be restored is not a backup — see the drill below.

## 4. Restore

Restore into a **new** directory first. That is safe while the bridge is running and gives a
side-by-side comparison before anything is overwritten.

```bash
python3 scripts/restore.py \
    --archive /srv/rfq-backups/rfq-backup-20261214T220000Z.zip \
    --data-dir /srv/rfq-data-restored
```

The script refuses unsafe member paths, verifies every member against the archive's own
manifest, then opens the restored store read-only and requires `integrity_check == ok` and
the full table count (25+). It never merges: the target must be empty unless `--force`.

To make the restored copy live:

```bash
systemctl stop rfq-bridge rfq-ui
mv /srv/rfq-data /srv/rfq-data-broken-$(date -u +%Y%m%dT%H%M%SZ)
mv /srv/rfq-data-restored /srv/rfq-data
chmod 700 /srv/rfq-data && chown -R rfq:rfq /srv/rfq-data
systemctl start rfq-bridge rfq-ui
python3 db/init-db.py --check --data-dir /srv/rfq-data
curl -s http://127.0.0.1:8798/api/ai/status
```

The bridge writes a fresh `owner-access.html` on start: the previous single-use code is gone
by design, so you need to re-consume the new one.

## 5. Restore drill (quarterly, 15 minutes)

1. `backup.py --data-dir /srv/rfq-data --out /tmp/drill`
2. `restore.py --archive /tmp/drill/rfq-backup-*.zip --data-dir /tmp/drill-data`
3. `db/init-db.py --check --data-dir /tmp/drill-data` → 27 tables, integrity ok
4. Start a bridge against the restored copy on an unused port and read one RFQ through the
   owner UI; confirm attachments open.
5. Delete `/tmp/drill*` (it is a full copy of commercial data).

Record the date, the archive digest and the table count. A drill that has never been run is
an assumption, not a capability.

## 6. Failure scenarios

| Scenario | Response |
|---|---|
| `rfq.sqlite3` corrupt | restore the last verified archive; audit rows after the backup are lost, so note the gap |
| `blobs/` partially lost | metadata survives; affected attachments answer a digest/read error. Restore from the same archive as the database |
| Disk full during backup | the script fails before writing a truncated archive; free space and re-run |
| Backup archived on a machine that later dies | keep one copy off the host (encrypted, engineer-controlled). The owner does not hold your commercial data |
| Credential compromise | not a backup problem: ask the owner to rotate the service credential and every client token, then restore only if records were tampered with |
