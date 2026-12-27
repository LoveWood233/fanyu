"""Refresh a bounded aggregate snapshot from the ERP worker, never from the website."""

import gzip
import json
from contextlib import closing
from datetime import datetime, timedelta

# Epoch and slot numbering are shared with forecast.slot_id. A missing confirmation
# is kept for evaluation of the final order count only, never for model inputs.
POSTINGS = """
SELECT sale_day, slot, available, COUNT_BIG(*) FROM (
    SELECT CONVERT(char(10), FDate, 23) sale_day,
           CASE WHEN CAST(FMakeTime AS date)=CAST(FDate AS date)
                THEN DATEPART(hour,FMakeTime)/2 ELSE -1 END slot,
           CASE WHEN FAccountTime IS NULL OR FReceiveDate IS NULL OR FMakeTime IS NULL
                THEN NULL ELSE DATEDIFF(hour,'20000101',
                (SELECT MAX(ts) FROM (VALUES (FMakeTime),(FReceiveDate),(FAccountTime),(FDate))
                 AS eventtime(ts)))/2 END available
    FROM dbo.tblRetail
    WHERE FType=0 AND (FCanceled=0 OR FCanceled IS NULL) AND FDate >= %s AND FDate < %s
) b GROUP BY sale_day,slot,available ORDER BY sale_day,slot,available
"""


def refresh(db, now, open_erp):
    state = db.execute("SELECT synced_at,error FROM erp_state WHERE id=1").fetchone()
    end = now.replace(hour=now.hour // 2 * 2, minute=0, second=0, microsecond=0)
    if not state or state["error"] or not state["synced_at"] or datetime.fromisoformat(state["synced_at"]) < end:
        return
    last = db.execute("SELECT synced_at FROM forecast_history WHERE id=1").fetchone()
    if last and datetime.fromisoformat(last[0]) >= end:
        return
    start = now.date() - timedelta(days=365)
    end_day = now.date() + timedelta(days=1)
    rows = []
    with closing(open_erp()) as erp, closing(erp.cursor()) as cursor:
        cursor.execute("SET LOCK_TIMEOUT 3000")
        day = start
        while day < end_day:
            stop = min(day + timedelta(days=91), end_day)
            cursor.execute(POSTINGS, (day.strftime("%Y%m%d"), stop.strftime("%Y%m%d")))
            rows.extend(cursor.fetchall())
            day = stop
    if not rows:
        raise ValueError("未获得预测样本")
    payload = gzip.compress(json.dumps(rows, separators=(",", ":")).encode(), compresslevel=3)
    db.execute(
        "INSERT OR REPLACE INTO forecast_history VALUES(1,?,?,?)",
        (start.isoformat(), now.isoformat(timespec="seconds"), payload),
    )
