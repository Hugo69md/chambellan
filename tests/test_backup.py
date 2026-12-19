import sqlite3
from contextlib import closing
from datetime import UTC, datetime, timedelta
from pathlib import Path

from app.db.backup import backup_once


def test_backup_copies_data_and_keeps_14(tmp_path: Path) -> None:
    db = tmp_path / "bot.db"
    with closing(sqlite3.connect(db)) as c:
        c.execute("CREATE TABLE t (x)")
        c.execute("INSERT INTO t VALUES (42)")
        c.commit()

    t0 = datetime(2026, 11, 12, tzinfo=UTC)
    for i in range(16):
        newest = backup_once(db, tmp_path / "backups", t0 + timedelta(days=i))

    assert len(list((tmp_path / "backups").glob("bot-*.db"))) == 14
    with closing(sqlite3.connect(newest)) as c:
        assert c.execute("SELECT x FROM t").fetchone() == (42,)
