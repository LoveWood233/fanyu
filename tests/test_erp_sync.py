"""Offline only. SQLite emulates date functions, not TDS, server locks or ERP performance."""

import sqlite3
import sys
from contextlib import closing
from datetime import date, datetime, timedelta
from types import SimpleNamespace
from unittest.mock import Mock

import pytest

from server import erp_sync as worker
from server.db import connect, init_db

NOW = datetime(2026, 12, 26, 12, tzinfo=worker.SHANGHAI)


class OfflineERP:
    def __init__(self, source):
        self.source = source
        self.calls = []

    def cursor(self):
        return self

    def close(self):
        pass

    def execute(self, query, args=()):
        self.calls.append((query, args))
        if query == "SET LOCK_TIMEOUT 3000":
            return
        assert query.lstrip().startswith("SELECT")
        query = (
            query.replace("dbo.tblRetail", "retail")
            .replace("dbo.tblStore", "shops")
            .replace("CONVERT(char(10), FDate, 23)", "date(FDate)")
            .replace("CONVERT(char(10), MAX(FDate), 23)", "date(MAX(FDate))")
            .replace("CAST(FMakeTime AS date)", "date(FMakeTime)")
            .replace("CAST(FDate AS date)", "date(FDate)")
            .replace("DATEPART(hour,FMakeTime)", "strftime('%H',FMakeTime)")
            .replace("DATEPART(minute,FMakeTime)", "strftime('%M',FMakeTime)")
            .replace("COUNT_BIG", "COUNT")
            .replace("%s", "?")
        )
        self.result = self.source.execute(query, [date.fromisoformat(a).isoformat() for a in args])

    def __iter__(self):
        return iter(self.result)

    def fetchone(self):
        return self.result.fetchone()


@pytest.fixture
def offline(tmp_path, monkeypatch):
    init_db(tmp_path)
    with closing(connect(tmp_path)) as db, closing(sqlite3.connect(":memory:")) as source:
        source.execute("""CREATE TABLE retail(FDate, FStoreID, FMakeTime, FSaleAmount,
                          FMoneyReceived, FPayAmount, FAudited, FCanceled, FType)""")
        source.execute("CREATE TABLE shops(FID integer, FName text)")
        source.execute("INSERT INTO shops VALUES(9, '样例店')")
        erp = OfflineERP(source)
        monkeypatch.setattr(worker, "open_erp", lambda: erp)
        yield db, erp


def buckets(db):
    return [
        tuple(row)
        for row in db.execute("""SELECT day,store,minute,orders,sales_cents,paid,
                                            received_cents FROM erp_buckets ORDER BY day,store""")
    ]


def status(db):
    return dict(db.execute("SELECT * FROM erp_state").fetchone())


def test_aggregates_and_replacement(offline):
    db, erp = offline
    erp.source.executescript("""
        INSERT INTO retail VALUES
          ('2026-12-25',NULL,'2026-12-26 10:10',NULL,0,NULL,1,0,0),
          ('2026-12-26',9,'2026-12-26 10:11:35',8.12,0,3,1,0,0),
          ('2026-12-26 23:59',9,'2026-12-26 10:11:00',10,1,10,1,0,0),
          ('2026-12-26',9,'2026-12-26 10:12',1,NULL,NULL,NULL,NULL,0),
          ('2026-12-26',9,NULL,1,1,1,1,1,0),
          ('2026-12-26',9,NULL,1,1,1,1,0,1),
          ('2026-12-27',9,NULL,1,1,1,1,0,0);
    """)
    assert worker.sync(db, NOW) is None
    assert buckets(db) == [
        ("2026-12-25", -1, -1, 1, None, 0, None),
        ("2026-12-26", 9, 611, 2, 1812, 1, 1300),
        ("2026-12-26", 9, 612, 1, 100, 0, None),
    ]
    assert db.execute("SELECT name FROM erp_stores WHERE store=9").fetchone()[0] == "样例店"
    assert status(db)["first_day"] == "2025-12-27"
    erp.source.execute("UPDATE retail SET FCanceled=1")
    erp.calls.clear()
    assert worker.sync(db, NOW + timedelta(minutes=1)) is None
    assert [args for _, args in erp.calls] == [(), ("20261225", "20261227")]
    assert not buckets(db)
    assert status(db)["first_day"] == "2025-12-27"


def test_first_successful_refresh_each_hour_picks_up_backdated_edits(offline):
    db, erp = offline
    erp.source.execute(
        "INSERT INTO retail VALUES ('2026-12-23',9,'2026-12-23 12:00',50,1,1,NULL,NULL,0)"
    )
    assert worker.sync(db, NOW) is None
    erp.source.execute("UPDATE retail SET FCanceled=1")
    assert worker.sync(db, NOW + timedelta(minutes=30)) is None
    assert len(buckets(db)) == 1
    assert worker.sync(db, NOW + timedelta(minutes=65)) is None
    assert erp.calls[-1][1] == ("20261219", "20261227")
    assert not buckets(db)


def test_older_history_survives_next_rolling_year_refresh(offline):
    db, erp = offline
    erp.source.executemany(
        "INSERT INTO retail VALUES (?,9,?,50,1,1,NULL,NULL,0)",
        [(d, d + " 09:00") for d in ("2024-02-29", "2026-12-26")],
    )
    assert worker.sync(db, NOW) is None
    assert [r[0] for r in buckets(db)] == ["2026-12-26"]
    first = date(2024, 2, 29)
    last = date.fromisoformat(status(db)["first_day"]) - worker.DAY
    assert worker.sync(db, NOW + timedelta(minutes=5), first, last, force=True) is None
    assert status(db)["synced_at"] == NOW.isoformat()
    assert worker.sync(db, NOW + worker.DAY) is None
    assert status(db)["first_day"] == first.isoformat()
    assert [r[0] for r in buckets(db)] == ["2024-02-29", "2026-12-26"]


@pytest.mark.parametrize("anchor", ["2024-06-30", "2026-01-01"])
def test_latest_window_and_manual_backfill(offline, anchor):
    db, erp = offline
    first = date.fromisoformat(anchor) - 90 * worker.DAY
    erp.source.executemany(
        "INSERT INTO retail VALUES (?,1,NULL,10,0,0,1,0,0)", [(first.isoformat(),), (anchor,)]
    )
    assert worker.sync(db, NOW) is None
    assert status(db)["first_day"] == first.isoformat()
    assert len(buckets(db)) == 2
    erp.source.execute("UPDATE retail SET FSaleAmount=20")
    assert worker.sync(db, NOW, first, first) is None
    assert [row[4] for row in buckets(db)] == [2000, 1000]
    assert worker.sync(db, NOW, first - 2 * worker.DAY, first - 2 * worker.DAY)
    assert status(db)["first_day"] == first.isoformat()


def test_atomic_failure_and_login_pause(offline, monkeypatch):
    db, erp = offline
    erp.source.execute("INSERT INTO retail VALUES ('2026-12-26',1,NULL,1,1,1,1,0,0)")
    assert worker.sync(db, NOW) is None
    old = buckets(db)
    db.execute("""CREATE TRIGGER fail BEFORE INSERT ON erp_buckets
                  BEGIN SELECT RAISE(ABORT,'private details'); END""")
    assert worker.sync(db, NOW + worker.DAY) == worker.SYNC_ERROR
    assert buckets(db) == old
    assert status(db)["synced_at"] == status(db)["last_full_at"] == NOW.isoformat()
    login = Mock(side_effect=RuntimeError(18456, "private details"))
    monkeypatch.setattr(worker, "open_erp", login)
    assert worker.sync(db, NOW + worker.DAY + timedelta(minutes=4)) is None
    login.assert_not_called()
    assert worker.sync(db, NOW + worker.DAY + timedelta(minutes=5)) == worker.LOGIN_ERROR
    worker.sync(db, NOW + 2 * worker.DAY)
    login.assert_called_once()
    assert "private details" not in str(status(db))
    db.execute("DROP TRIGGER fail")
    monkeypatch.setattr(worker, "open_erp", lambda: erp)
    assert worker.sync(db, NOW + 2 * worker.DAY, force=True) is None
    assert status(db)["error"] is None
    assert status(db)["last_full_at"] == (NOW + 2 * worker.DAY).isoformat()


def test_encrypted_read_connection(monkeypatch):
    driver = Mock()
    monkeypatch.setitem(sys.modules, "pymssql", SimpleNamespace(connect=driver))
    for key in ("HOST", "DATABASE", "USER", "PASSWORD", "PORT", "TDS_VERSION"):
        monkeypatch.setenv("FY_DB_" + key, "dummy")
    monkeypatch.setenv("FY_DB_ENCRYPTION", "off")
    with pytest.raises(ValueError):
        worker.open_erp()
    driver.assert_not_called()
    monkeypatch.setenv("FY_DB_ENCRYPTION", "require")
    monkeypatch.setenv("FY_DB_QUERY_TIMEOUT", "11")
    monkeypatch.setenv("FY_DB_LOGIN_TIMEOUT", "3")
    worker.open_erp()
    kwargs = driver.call_args.kwargs
    assert kwargs["encryption"] == "require" and kwargs["autocommit"]
    assert kwargs["timeout"] == 11 and kwargs["login_timeout"] == 3


def test_interrupted_full_read_keeps_previous_cache(offline, monkeypatch):
    db, erp = offline
    erp.source.execute("INSERT INTO retail VALUES ('2026-01-10',1,NULL,1,1,1,1,0,0)")
    assert worker.sync(db, NOW) is None
    old = buckets(db)
    erp.source.execute("UPDATE retail SET FSaleAmount=200")
    original = erp.execute

    def interrupt(query, args=()):
        if args and args[0] == "20260128":
            raise ConnectionError("private connection details")
        original(query, args)

    monkeypatch.setattr(erp, "execute", interrupt)
    assert worker.sync(db, NOW + worker.DAY) == worker.SYNC_ERROR
    assert buckets(db) == old
    assert status(db)["synced_at"] == status(db)["last_full_at"] == NOW.isoformat()
    assert "private" not in str(status(db))


def test_driver_disconnect_does_not_miss_next_short_online_window(offline, monkeypatch):
    db, erp = offline
    erp.source.execute(
        "INSERT INTO retail VALUES ('2026-12-26',9,'2026-12-26 10:00',45,1,1,NULL,NULL,0)"
    )
    login = Mock(side_effect=[RuntimeError((20002, b"private transport details")), erp])
    monkeypatch.setattr(worker, "open_erp", login)
    assert worker.sync(db, NOW) == worker.TRANSPORT_ERROR
    assert status(db)["synced_at"] is None and "private" not in str(status(db))
    assert worker.sync(db, NOW + timedelta(minutes=1)) is None
    assert buckets(db) == [("2026-12-26", 9, 600, 1, 4500, 1, 100)]
    assert status(db)["error"] is None
