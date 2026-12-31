"""Logic tests with fake Docker/systemd/findmnt. Real tar, SQLite and files."""
import importlib.machinery, importlib.util, json, shutil, sqlite3, subprocess, tempfile, time, unittest
from pathlib import Path

HERE = Path(__file__).parent

def load():
    ldr = importlib.machinery.SourceFileLoader("hb", str(HERE / "homelab-backup"))
    m = importlib.util.module_from_spec(importlib.util.spec_from_loader("hb", ldr))
    ldr.exec_module(m)
    return m

class T(unittest.TestCase):
    def setUp(self):
        self.t = Path(tempfile.mkdtemp())
        m = self.m = load()
        m.MOUNT = self.t / "mnt"; m.DEST = m.MOUNT / "Backups"; (m.MOUNT / "Music").mkdir(parents=True)
        m.STATE = self.t / "state"; m.LOCK = self.t / "lock"; m.PROJECTS = self.t / "p"
        m.UNIT_DIR = self.t / "units"; m.UNIT_DIR.mkdir(); m.SYSTEM_FILES = []
        m.SETTLE = 0; m.START_TIMEOUT = 1; m.FREE_MARGIN = 0
        self.up = {a: True for a in m.APPS}
        self.drive, self.killed, self.restart_mid = True, False, False
        self.calls = []
        self.state_after = "inactive"
        self.exit_code, self.event_log = "0", []
        for a, c in m.APPS.items():
            data = m.PROJECTS / a / c["data"]
            (m.PROJECTS / a).mkdir(parents=True)
            (m.PROJECTS / a / "compose.yaml").write_text("x")
            if c["control"] == "systemd":
                (m.UNIT_DIR / f"{a}.service").write_text("[Service]\n")
            for rel, table in c["required"]:
                f = data / rel; f.parent.mkdir(parents=True, exist_ok=True)
                if table:
                    con = sqlite3.connect(f)
                    con.execute(f'CREATE TABLE "{table}"(x)'); con.execute(f'INSERT INTO "{table}" VALUES(1)')
                    con.commit(); con.close()
                else:
                    f.write_bytes(b"w" * 5000)
        self.real = m.cmd
        m.cmd = self.fake
        import os; self.cwd = os.getcwd()
        m.main(["check"])

    def tearDown(self):
        import os; os.chdir(self.cwd); shutil.rmtree(self.t)

    def fake(self, *args, check=True, timeout=300):
        a = [str(x) for x in args]
        if a[0] == "tar":
            out = self.real(*a, check=check, timeout=timeout)
            if "--create" in a and self.restart_mid:
                self.restarted = True
            return out
        self.calls.append(a)
        if a[0] == "findmnt":
            return self.m.UUID if self.drive else ""
        if a[0] == "systemctl":
            if a[1] == "is-system-running": return "running"
            if a[1] == "show":
                unit, prop = a[2], a[4]
                if unit == self.m.DOCKERD: return "2" if getattr(self, "restarted", False) else "1"
                app = unit[:-8]
                if prop == "Job": return ""
                if prop == "MainPID": return "9" if self.up[app] else "0"
                if prop == "NRestarts": return "0"
                return {"ActiveState": "active" if self.up[app] else self.state_after,
                        "UnitFileState": "enabled", "InactiveExitTimestampMonotonic": "5"}[prop]
            app = a[-1][:-8]
            if a[1] == "stop": self.up[app] = False
            if a[1] == "start": self.up[app] = True
            return ""
        if a[1] == "ps":
            app = a[4].split("^/")[1].rstrip("$")
            return app if self.up[app] or self.m.APPS[app]["control"] == "compose" else ""
        if a[1] == "inspect":
            app = a[2]
            return json.dumps([{"Id": app, "Image": "sha", "State": {"Status": "running" if self.up[app] else "exited",
                    "StartedAt": "t", "ExitCode": 0}}])
        if a[1] == "image": return json.dumps([{"Id": "sha", "RepoDigests": ["r@sha"]}])
        if a[1] == "events":
            if "event=die" in a:
                return "die " + ("137" if self.killed else self.exit_code)
            return "\n".join(self.event_log)
        if a[1] == "compose":
            app = Path(a[3]).name
            if a[4] == "config": return json.dumps({"services": {"s": {"image": "i:1", "environment": {"VERSION": "1"}}}})
            self.up[app] = a[4] == "start"
            return ""
        raise AssertionError(a)

    def archives(self, app):
        return sorted((self.m.DEST / app).glob("*.tar.gz"))

    def entry(self, app, **kw):
        e = dict(app=app, was_running=True, control=self.m.APPS[app]["control"], time=time.time()); e.update(kw)
        self.m.write_json(self.m.journal(app), e)

    def test_normal_run(self):
        self.assertEqual(self.m.main(["run"]), 0)
        for a in self.m.APPS:
            self.assertEqual(len(self.archives(a)), 1); self.assertTrue(self.up[a])

    def test_stopped_app_stays_stopped(self):
        self.up["uptime-kuma"] = False
        self.assertEqual(self.m.main(["run"]), 0)
        self.assertFalse(self.up["uptime-kuma"])

    def test_kill_mid_archive_then_recover(self):
        self.up["navidrome"] = False; self.entry("navidrome")
        self.assertEqual(self.m.main(["recover"]), 0)
        self.assertTrue(self.up["navidrome"]); self.assertFalse(self.m.journal("navidrome").exists())
        self.assertEqual(self.m.main(["recover"]), 0)

    def test_stale_and_corrupt_journals_start_nothing(self):
        self.up["uptime-kuma"] = self.up["minecraft"] = False
        self.entry("uptime-kuma", time=time.time() - 86400)
        self.m.journal("minecraft").write_text("{broken")
        self.assertEqual(self.m.main(["recover"]), 1)
        self.assertFalse(self.up["uptime-kuma"]); self.assertFalse(self.up["minecraft"])

    def test_hdd_absent_stops_nothing(self):
        self.drive = False
        self.assertEqual(self.m.main(["run"]), 1)
        self.assertFalse([c for c in self.calls if "stop" in c])

    def test_hdd_absent_during_recovery(self):
        self.m.APPS["navidrome"]["control"] = "compose"
        (self.m.UNIT_DIR / "navidrome.service").unlink()
        self.drive = False
        for a in ("uptime-kuma", "navidrome"):
            self.up[a] = False; self.entry(a)
        self.assertEqual(self.m.main(["recover"]), 1)
        self.assertTrue(self.up["uptime-kuma"]); self.assertFalse(self.up["navidrome"])
        self.assertTrue(self.m.journal("navidrome").exists())

    def test_small_source_rejected_and_nothing_pruned(self):
        self.m.main(["run"])
        world = self.m.PROJECTS / "minecraft/data/worlds/OurWorld/level.dat"
        world.write_bytes(b"w")
        (self.m.PROJECTS / "minecraft/data/server.properties").write_bytes(b"w")
        time.sleep(1.1)
        self.assertEqual(self.m.main(["run"]), 1)
        self.assertEqual(len(self.archives("minecraft")), 1); self.assertTrue(self.up["minecraft"])

    def test_reset_database_rejected(self):
        con = sqlite3.connect(self.m.PROJECTS / "navidrome/data/navidrome.db")
        con.execute("DELETE FROM user"); con.commit(); con.close()
        self.assertEqual(self.m.main(["run"]), 1)
        self.assertEqual(self.archives("navidrome"), [])

    def test_force_killed_rejected(self):
        self.killed = True
        self.assertEqual(self.m.main(["run"]), 1)
        self.assertEqual(self.archives("jellyfin"), []); self.assertTrue(self.up["jellyfin"])

    def test_docker_restart_mid_archive_rejected(self):
        self.restart_mid = True
        self.assertEqual(self.m.main(["run"]), 1)
        self.assertEqual(self.archives("uptime-kuma"), []); self.assertTrue(self.up["uptime-kuma"])

    def test_overlap(self):
        held = self.m.lock(0)
        with self.assertRaises(self.m.Fail):
            self.m.main(["run"])
        held.close()

    def test_stale_journal_with_running_app_is_kept(self):
        self.entry("uptime-kuma", time=time.time() - 86400)
        self.assertEqual(self.m.main(["recover"]), 1)
        self.assertTrue(self.m.journal("uptime-kuma").exists())

    def test_invalid_control_with_running_app_is_kept(self):
        for bad in ("magic", "systemd", None):
            self.entry("uptime-kuma", control=bad)
            self.assertEqual(self.m.main(["recover"]), 1)
            self.assertTrue(self.m.journal("uptime-kuma").exists())

    def test_recorded_stopped_but_running_is_kept(self):
        self.entry("minecraft", was_running=False)
        self.assertEqual(self.m.main(["recover"]), 1)
        self.assertTrue(self.m.journal("minecraft").exists())

    def test_recovery_interrupted_before_clear(self):
        self.entry("navidrome")
        real = self.m.clear
        def boom(app): raise OSError("power cut")
        self.m.clear = boom
        self.assertEqual(self.m.main(["recover"]), 1)
        self.m.clear = real
        self.assertEqual(self.m.main(["recover"]), 0)
        self.assertFalse(self.m.journal("navidrome").exists())

    def test_restart_event_rejects_archive(self):
        self.event_log = ["start "]
        self.assertEqual(self.m.main(["run"]), 1)
        for a in self.m.APPS:
            self.assertEqual(self.archives(a), []); self.assertTrue(self.up[a])

    def test_unit_change_during_archive_rejects(self):
        real = self.fake
        def change(*a, **k):
            out = real(*a, **k)
            if str(a[0]) == "tar" and "--create" in a: self.state_after = "activating"
            return out
        self.m.cmd = change
        self.assertEqual(self.m.main(["run"]), 1)
        self.assertEqual(self.archives("minecraft"), [])

    def test_failed_unit_or_bad_exit_rejects(self):
        self.state_after = "failed"
        self.assertEqual(self.m.main(["run"]), 1)
        self.assertEqual(self.archives("jellyfin"), [])
        self.state_after, self.exit_code = "inactive", "1"
        self.up = {a: True for a in self.m.APPS}
        self.assertEqual(self.m.main(["run"]), 1)
        self.assertEqual(self.archives("uptime-kuma"), [])

    def seed(self, app, count, year="2026"):
        d = self.m.DEST / app; d.mkdir(parents=True, exist_ok=True)
        out = []
        for i in range(count):
            n = d / f"{app}-{year}01{i+1:02d}T000000Z.tar.gz"
            n.write_bytes(f"old{i}".encode())
            Path(f"{n}.sha256").write_text(f"{self.m.sha256(n)}  {n.name}\n")
            out.append(n)
        return out

    def test_exactly_14_including_new(self):
        self.seed("minecraft", 20, "2025")
        self.assertEqual(self.m.main(["run"]), 0)
        self.assertEqual(len(self.archives("minecraft")), 14)

    def test_corrupt_or_missing_checksum_is_never_pruned(self):
        old = self.seed("minecraft", 20, "2025")
        old[0].write_bytes(b"bitrot")
        Path(f"{old[1]}.sha256").unlink()
        Path(f"{old[2]}.sha256").write_text("garbage")
        self.assertEqual(self.m.main(["run"]), 1)          # alerts
        self.assertTrue(all(p.exists() for p in old[:3]))
        self.assertEqual(len(self.archives("minecraft")), 17)   # 14 verified + 3 suspect

    def test_future_dated_archive_blocks_pruning(self):
        self.seed("minecraft", 20, "2099")
        self.assertEqual(self.m.main(["run"]), 1)
        self.assertEqual(len(self.archives("minecraft")), 21)

    def test_retention_and_bad_copy(self):
        d = self.m.DEST / "minecraft"; d.mkdir(parents=True)
        for i in range(20):
            n = d / f"minecraft-202601{i+1:02d}T000000Z.tar.gz"
            n.write_bytes(b"old"); Path(f"{n}.sha256").write_text(f"{self.m.sha256(n)}  {n.name}\n")
        (d / "mine.tar.gz").write_bytes(b"keep")
        real_copy = self.m.shutil.copyfileobj
        self.m.shutil.copyfileobj = lambda s, t, n: t.write(b"corrupt")
        self.assertEqual(self.m.main(["run"]), 1)
        self.assertEqual(len(self.archives("minecraft")), 21)
        self.m.shutil.copyfileobj = real_copy
        time.sleep(1.1)
        self.assertEqual(self.m.main(["run"]), 0)
        self.assertEqual(len(self.archives("minecraft")), 15)   # 14 verified plus the foreign file
        self.assertTrue((d / "mine.tar.gz").exists())

    def test_sqlite_wal_scratch_copy(self):
        db = self.m.PROJECTS / "uptime-kuma/data/kuma.db"
        con = sqlite3.connect(db); con.execute("PRAGMA journal_mode=WAL"); con.execute("PRAGMA wal_autocheckpoint=0")
        con.execute("INSERT INTO user VALUES(2)"); con.commit()
        self.assertTrue(Path(f"{db}-wal").exists())
        self.assertEqual(self.m.main(["run"]), 0)
        out = self.t / "restore"; out.mkdir()
        subprocess.run(["tar", "-xzf", self.archives("uptime-kuma")[0], "-C", out], check=True)
        r = sqlite3.connect(out / str(db.relative_to("/")))
        self.assertEqual(r.execute("SELECT COUNT(*) FROM user").fetchone()[0], 2)
        r.close(); con.close()

if __name__ == "__main__":
    unittest.main()
