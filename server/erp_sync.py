"""Run once per minute via timer. --start and --end are inclusive business dates."""

import argparse
import os
import sys
from contextlib import closing
from datetime import date, datetime, timedelta
from decimal import ROUND_HALF_UP, Decimal
from zoneinfo import ZoneInfo

from .db import connect, init_db
from .forecast_store import refresh as refresh_forecast

SHANGHAI = ZoneInfo("Asia/Shanghai")
DAY = timedelta(days=1)
LOGIN_ERROR = "销售数据登录失败，请核对连接配置后手动恢复同步。"
TRANSPORT_ERROR = "销售数据连接中断，将在下一分钟重试。"
SYNC_ERROR = "销售数据同步暂时失败，五分钟后重试。"

# Send only aggregates across the ERP boundary. YYYYMMDD parameters also work
# with SQL Server 2008 datetime regardless of the account's language setting.
BUCKETS = """
SELECT business_day, store_id, recorded_minute, COUNT_BIG(*),
       CASE WHEN COUNT_BIG(FSaleAmount)=COUNT_BIG(*) THEN SUM(FSaleAmount) END,
       SUM(CASE WHEN FMoneyReceived=1 THEN 1 ELSE 0 END),
       CASE WHEN COUNT_BIG(FPayAmount)=COUNT_BIG(*) THEN SUM(FPayAmount) END
FROM (
    SELECT CONVERT(char(10), FDate, 23) AS business_day,
           COALESCE(CAST(FStoreID AS bigint), -1) AS store_id,
           CASE WHEN CAST(FMakeTime AS date)=CAST(FDate AS date)
                THEN DATEPART(hour,FMakeTime)*60+DATEPART(minute,FMakeTime)
                ELSE -1 END AS recorded_minute,
           FSaleAmount, FMoneyReceived, FPayAmount
    FROM dbo.tblRetail
    WHERE FType=0 AND (FCanceled=0 OR FCanceled IS NULL)
      AND FDate >= %s AND FDate < %s
) AS retail
GROUP BY business_day, store_id, recorded_minute
"""
LATEST_BEFORE = """
SELECT CONVERT(char(10), MAX(FDate), 23)
FROM dbo.tblRetail
WHERE FType=0 AND (FCanceled=0 OR FCanceled IS NULL) AND FDate < %s
"""


def open_erp():
    import pymssql

    env = os.environ
    encryption = env.get("FY_DB_ENCRYPTION", "require")
    if encryption != "require":
        raise ValueError("需要加密连接")
    return pymssql.connect(
        server=env["FY_DB_HOST"],
        port=env["FY_DB_PORT"],
        database=env["FY_DB_DATABASE"],
        user=env["FY_DB_USER"],
        password=env["FY_DB_PASSWORD"],
        tds_version=env.get("FY_DB_TDS_VERSION", "7.3"),
        encryption=encryption,
        login_timeout=max(1, int(env.get("FY_DB_LOGIN_TIMEOUT", "12"))),
        timeout=max(1, int(env.get("FY_DB_QUERY_TIMEOUT", "15"))),
        autocommit=True,
        charset="UTF-8",
        appname="Fanyu retail aggregates",
    )


def cents(amount):
    if amount is None:
        return None
    return int((Decimal(str(amount)) * 100).to_integral_value(rounding=ROUND_HALF_UP))


def read_range(cursor, start, end):
    while start <= end:
        stop = min(start + 31 * DAY, end + DAY)
        cursor.execute(BUCKETS, (start.strftime("%Y%m%d"), stop.strftime("%Y%m%d")))
        for day, store, minute, orders, sales, paid, received in cursor:
            yield day, store, minute, orders, cents(sales), paid, cents(received)
        start = stop


def collect(cursor, start, end, full):
    cursor.execute("SET LOCK_TIMEOUT 3000")
    rows = list(read_range(cursor, start, end))
    if full:
        latest = max((r[0] for r in rows), default=None)
        if latest is None:
            cursor.execute(LATEST_BEFORE, (start.strftime("%Y%m%d"),))
            latest = cursor.fetchone()[0]
        if latest:
            anchor = date.fromisoformat(latest)
            earlier = anchor - 90 * DAY
            if earlier < start:
                # MAX identifies the empty gap when the ERP has gone quiet.
                rows.extend(read_range(cursor, earlier, min(anchor, start - DAY)))
                start = earlier
    return start, rows


def sync(db, now, start=None, end=None, force=False):
    db.execute("INSERT OR IGNORE INTO erp_state(id) VALUES(1)")
    state = db.execute("SELECT * FROM erp_state WHERE id=1").fetchone()
    if not force and state["error"]:
        if state["error"] == LOGIN_ERROR:
            return
        delay = 1 if state["error"] == TRANSPORT_ERROR else 5
        if now - datetime.fromisoformat(state["attempted_at"]) < timedelta(minutes=delay):
            return

    today = now.date()
    first = date.fromisoformat(state["first_day"]) if state["first_day"] else None
    last = date.fromisoformat(state["last_day"]) if state["last_day"] else None
    previous = state["last_full_at"]
    full = False
    if start is None:
        full = not previous or (
            now.hour >= 2 and datetime.fromisoformat(previous).astimezone(SHANGHAI).date() < today
        )
        # Sales can be revised several days after entry. Refresh the whole
        # comparison week on the first successful sync of each local hour.
        hour = now.replace(minute=0, second=0, microsecond=0)
        new_hour = not state["synced_at"] or datetime.fromisoformat(state["synced_at"]) < hour
        start = today - (364 if full else 7 if new_hour else 1) * DAY
        end = today
        if last and last + DAY < start:
            start = last + DAY
    elif first and (start > last + DAY or end < first - DAY):
        return "回填日期须与已有数据范围相邻或重叠。"

    stamp = now.isoformat(timespec="seconds")
    try:
        with closing(open_erp()) as erp, closing(erp.cursor()) as cursor:
            start, rows = collect(cursor, start, end, full)
            if full or force:
                cursor.execute(
                    "SELECT FID,FName FROM dbo.tblStore WHERE FID>0 AND FName IS NOT NULL"
                )
                stores = [(int(k), str(v).strip()) for k, v in cursor]
        # Do not lock the portal database while waiting on SQL Server.
        with db:
            db.execute("BEGIN IMMEDIATE")
            if full or force:
                db.execute("DELETE FROM erp_stores")
                db.executemany("INSERT INTO erp_stores(store,name) VALUES (?,?)", stores)
            db.execute(
                "DELETE FROM erp_buckets WHERE day BETWEEN ? AND ?",
                (start.isoformat(), end.isoformat()),
            )
            db.executemany(
                """INSERT INTO erp_buckets(day,store,minute,orders,sales_cents,paid,received_cents)
                   VALUES(?,?,?,?,?,?,?)""",
                rows,
            )
            db.execute(
                """UPDATE erp_state SET first_day=?,last_day=?,synced_at=?,attempted_at=?,
                   error=NULL,last_full_at=? WHERE id=1""",
                (
                    min(first or start, start).isoformat(),
                    max(last or end, end).isoformat(),
                    stamp if not last or end >= last else state["synced_at"],
                    stamp,
                    stamp if full else previous,
                ),
            )
    except Exception as exc:
        # Driver exceptions may contain host names, account names or raw SQL.
        code = exc.args[0] if exc.args else None
        if isinstance(code, tuple) and code:
            code = code[0]
        if "18456" in str(exc):
            error = LOGIN_ERROR
        elif code in (20002, 20004, 20009):
            error = TRANSPORT_ERROR
        else:
            error = SYNC_ERROR
        db.execute("UPDATE erp_state SET attempted_at=?,error=? WHERE id=1", (stamp, error))
        return error


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--start", type=date.fromisoformat)
    parser.add_argument("--end", type=date.fromisoformat)
    parser.add_argument("--force", action="store_true", help="跳过登录暂停和重试等待")
    args = parser.parse_args()
    now = datetime.now(SHANGHAI)
    if bool(args.start) != bool(args.end) or (
        args.start and not args.start <= args.end <= now.date()
    ):
        parser.error("回填须同时提供起止日期，结束日期不可晚于今天。")
    try:
        root = os.environ["FY_DATA"]
        init_db(root)
        with closing(connect(root)) as db:
            error = sync(db, now, args.start, args.end, args.force)
            if not error and args.start is None:
                try:
                    refresh_forecast(db, now, open_erp)
                except Exception:
                    # Do not expose driver errors or invalidate a successful sales sync.
                    error = "预测样本同步失败，保留已有数据，下次同步重试。"
    except Exception:
        error = "无法启动销售数据同步，请检查服务配置或存储。"
    if error:
        print(error, file=sys.stderr)
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main())
