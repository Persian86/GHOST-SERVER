"""tools_build/backup.sh: consistent database copy, HA history left out, rotation, off-PC copy."""
import os
import sqlite3
import subprocess
import tarfile
from pathlib import Path

SCRIPT = Path(__file__).resolve().parents[1] / "tools_build" / "backup.sh"


def run(tmp_path, **env):
    e = dict(os.environ, GHOST_DIR=str(tmp_path / "ghost"), BACKUP_DIR=str(tmp_path / "out"), **env)
    return subprocess.run(["bash", str(SCRIPT)], env=e, capture_output=True, text=True)


def test_backup(tmp_path):
    g = tmp_path / "ghost"
    (g / "ghost-server" / "models").mkdir(parents=True)
    (g / "ghost-server" / "models" / "big.bin").write_bytes(b"x" * 1000)
    (g / "ghost-server" / "docs").mkdir()
    (g / "ghost-server" / "docs" / "note.txt").write_text("hi")
    db = sqlite3.connect(g / "ghost-server" / "ghost.db")
    db.execute("pragma journal_mode=wal"); db.execute("create table t(x)"); db.execute("insert into t values (42)"); db.commit()
    (g / "homeassistant").mkdir()
    (g / "homeassistant" / "configuration.yaml").write_text("homeassistant:")
    (g / "homeassistant" / "home-assistant_v2.db").write_bytes(b"history")
    (g / "docker-compose.yml").write_text("services: {}")
    nas = tmp_path / "nas"; nas.mkdir()
    r = run(tmp_path, COPY_TO=str(nas), KEEP="1")
    assert r.returncode == 0, r.stderr
    files = list((tmp_path / "out").glob("ghost-*.tar.gz"))
    assert len(files) == 1 and list(nas.glob("ghost-*.tar.gz"))
    with tarfile.open(files[0]) as t:
        names = t.getnames()
        assert "./ghost-server/docs/note.txt" in names and "./homeassistant/configuration.yaml" in names
        assert not any("models" in n or "home-assistant_v2" in n or n.endswith("-wal") for n in names)
        assert names.count("./ghost-server/ghost.db") == 1
        t.extract("./ghost-server/ghost.db", tmp_path / "restore")
    db.close()
    assert sqlite3.connect(tmp_path / "restore" / "ghost-server" / "ghost.db").execute("select x from t").fetchone() == (42,)
    files[0].rename(files[0].with_name("ghost-2000-01-01_0000.tar.gz"))
    assert run(tmp_path, KEEP="1").returncode == 0
    assert len(list((tmp_path / "out").glob("ghost-*.tar.gz"))) == 1, "older backups rotated out"
    assert run(tmp_path, COPY_TO=str(tmp_path / "missing")).returncode == 2
