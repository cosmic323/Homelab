# Homelab backup: review package

Status: **draft for review**. Nothing has been installed or run on `homelab`.

The drive UUID is replaced with `REPLACE-WITH-HOMELAB-UUID` because this repository is public. With the placeholder the script refuses to write any backup.

## Recovery behavior
- Before an app is stopped, a journal entry (was it running, how it is controlled, when) is written atomically to `/var/lib/homelab-backup/journal/APP.json`.
- The app is restarted right after archiving, before the slower checks and the HDD copy.
- `ExecStopPost` recovers after a failed or killed run. It does nothing during a system shutdown; `homelab-backup-recover.service` handles that at boot.
- An app that was stopped stays stopped. Running recovery twice is safe.
- Entries that are unreadable, older than 12 hours, or from a different control method start nothing. They stay, alert, and that app is skipped until you check it and run `homelab-backup clear-journal APP`.
- Systemd apps are started with `systemctl`, so their own drive checks run as their own user. No cloud-writable script is run as root.
- Do not manage these four services by hand during the backup window: recovery cannot tell your stop from its own. Enabled units also start at boot regardless of the journal.

## Test results
**Simulated:** 23 logic tests pass with fake Docker, systemd and findmnt, and real tar, SQLite and files. `systemd-analyze verify` (systemd 255, in a sandbox) reports nothing.

**On real hardware:** none.

Untested: real exit codes and unit states after a stop, real Docker events, script kill, reboot or power loss mid-backup, shutdown detection, low disk space, wrong-UUID drive, Discord alert, and all four restores.

## Stop verification and retention (v2)
- A stop counts only with a die event of exit code 0 or 143, and a fully inactive unit (no job, no process, no container) or an exited container.
- A unit left `failed` rejects the backup. This may happen with real units, so test it first.
- Docker keeps a limited event history; the before/after snapshot is the second check.
- Retention keeps exactly 14 checksum-verified archives including the new one. Unverifiable ones are never deleted, do not count, and raise an alert until you deal with them.
- If a verified archive is dated later than the new one, nothing is pruned.
- Every run re-hashes the stored archives, which adds HDD read time.
- A stale journal is never cleared automatically, even if the app is running again. After a long power cut, check the app and run `clear-journal`.

## Assumptions to verify
- Database files and tables: Kuma `kuma.db`/`user`, Navidrome `navidrome.db`/`user`, Jellyfin `data/jellyfin.db`/`Users`. A wrong name makes that app fail safely.
- Python's SQLite can integrity-check the Navidrome and Jellyfin databases.
- Container names match the project folders.
- The emptied-database and size checks cannot detect every partial loss.
- Schedule: 04:00 America/Los_Angeles.

## Files
- Script goes to `/usr/local/sbin/homelab-backup`, root:root, 0755.
- Units go to `/etc/systemd/system/`.
- Webhook: the URL alone in `/etc/homelab-backup/discord-webhook`, root, 0600. It is never archived; recreate it by hand after a rebuild. Without the file the alert unit fails.
- Archives: `/mnt/homelab/Backups/homelab/APP/`, each with a `.sha256`.
- Each archive holds the data folder, Compose file, `.env`, `*.sh`, unit file, fstab, Wi-Fi unit, backup files and a `manifest.json` (image digests, pinned Minecraft version).
- Navidrome's `navidrome.service.bak`, `compose.yaml.bak` and `start-navidrome.sh.srv-media` are old copies. They are **not** archived or restored.

## Before any enabling (each step needs your approval)
1. Restore Navidrome's systemd management. Until then its backup is refused (or set `NAVIDROME_CONTROL = "compose"` with the unit disabled).
2. Install the files and webhook. Run `sudo homelab-backup check`; fix every PROBLEM.
3. Run `sudo systemctl start homelab-backup-alert.service` and confirm the Discord message.
4. Run the backup once by hand, when nobody is using the apps.
5. Run the failure tests with disposable data, then the four restores.
6. Enable `homelab-backup-recover.service`, and only last `homelab-backup.timer`. Enable the recovery unit before any interruption test that involves a reboot.

## Isolated restore (procedure only, not yet run)
Extract as root into a new folder, never over live data: `mkdir -m 700 /root/restore-test && tar -xzpf ARCHIVE --numeric-owner -C /root/restore-test`.
In a copy of the Compose file: use a new project and container name, point volumes at the extracted folders, set `restart: "no"`, and never enable a unit.
- Kuma: `network_mode: none`, so it sends no alerts; inspect with `docker exec`.
- Navidrome, Jellyfin: other ports, and an empty or read-only media folder. Note Snap Docker may not read `/root`; if so, use a root-only folder under `/home`.
- Minecraft: other TCP and UDP ports and matching port settings, then join and check a known build.
