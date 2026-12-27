"""Read the local, aggregated sales cache. No SQL Server credentials in the web process."""

import json
from datetime import date, datetime, timedelta
from decimal import Decimal
from statistics import median

from .db import one, query
from .media_insights import CHINA

DAY = timedelta(days=1)
HOUR = timedelta(hours=1)
BASIS = "按单据日期汇总销售类收款单，排除明确作废单，含未标收款的单据，未扣退货。收款占比按标记计算，空白不判作欠款。"
METRICS = ("sales", "orders", "avg", "rate")
TOTALS = """SUM(orders) orders, SUM(paid) paid,
       CASE WHEN count(*)=count(sales_cents) THEN sum(sales_cents) END cents,
       CASE WHEN count(*)=count(received_cents) THEN sum(received_cents) END received"""


def money(cents):
    return None if cents is None else cents / 100


def point(day, row, known=True):
    if not known:
        return dict.fromkeys((*METRICS, "paid", "received")) | {"date": day}
    n = row["orders"] if row else 0
    paid = row["paid"] if row else 0
    sales = money(row["cents"]) if row else 0
    return dict(
        date=day,
        orders=n,
        sales=sales,
        paid=paid,
        received=money(row["received"]) if row else 0,
        avg=round(sales / n, 2) if n and sales is not None else None,
        rate=round(100 * paid / n, 2) if n else None,
    )


def stamp(value):
    return datetime.fromisoformat(value).astimezone(CHINA)


def sync_state(now):
    state = one("SELECT * FROM erp_state WHERE id=1")
    if not state or not state["synced_at"]:
        return state, "unavailable", "尚未取得销售数据，连接恢复后会自动更新。"
    if state["error"] or now - stamp(state["synced_at"]) > timedelta(minutes=5):
        return state, "stale", "同步延迟，显示最近一次成功取得的数据。"
    latest = one("SELECT max(day) FROM erp_buckets")[0]
    if not latest or latest <= (now.date() - 7 * DAY).isoformat():
        return state, "quiet", "最近 7 天未查到销售单，请核对营业日期和数据来源。"
    return state, "live", ""


def _stores(today, week, cutoff, compare):
    rows = query(
        f"""SELECT day,store,{TOTALS} FROM erp_buckets
            WHERE day IN (?,?) AND (?=1440 OR (minute>=0 AND minute<?))
            GROUP BY day,store""",
        (today, week, cutoff, cutoff),
    )
    stores = {}
    for r in rows:
        if not compare and r["day"] != today:
            continue
        sid = r["store"]
        data = stores.setdefault(
            sid,
            dict(
                store_id=sid,
                label=f"门店 {sid}" if sid > 0 else f"未分配门店（{sid}）",
                sales=0,
                orders=0,
                paid=0,
                previous_orders=0 if compare else None,
                previous_sales=0 if compare else None,
            ),
        )
        if r["day"] == today:
            data.update(sales=money(r["cents"]), orders=r["orders"], paid=r["paid"])
        else:
            data.update(previous_sales=money(r["cents"]), previous_orders=r["orders"])
    if not any(sid > 0 for sid in stores):
        return []
    return sorted(stores.values(), key=lambda x: (-x["orders"], x["label"]))


def has_recent_orders(day, cutoff=1440):
    key = day.isoformat()
    return (
        one(
            """SELECT 1 FROM erp_buckets WHERE day BETWEEN ? AND ?
               AND (day<? OR minute<?) LIMIT 1""",
            ((day - 6 * DAY).isoformat(), key, key, cutoff),
        )
        is not None
    )


def board(day: date, days: int, now: datetime, until: datetime | None = None):
    """Keep closed days whole in trends. Match the KPI comparison by entry time."""
    state, status, message = sync_state(now)
    today, week = day.isoformat(), (day - 7 * DAY).isoformat()
    output = dict(
        as_of=state["synced_at"] if state else None,
        status=status,
        message=message,
        date=today,
        days=days,
        earliest=None,
        latest=None,
        basis=BASIS,
        comparison="暂无可比数据",
        current=None,
        previous=None,
        series=[],
        notes={},
        generated_at=None,
        stores=[],
    )
    if status == "unavailable":
        return output

    first, last = state["first_day"], state["last_day"]
    sync = stamp(state["synced_at"])
    last_real = one("SELECT max(day) FROM erp_buckets")[0]
    output.update(earliest=first, latest=last_real)
    if today < first or today > last:
        output.update(message="所选日期不在已同步范围内。")
        return output
    # At 00:00 a report uses the previous full business day, never a new day's zeros.
    stop = min(until or now, sync)
    if stop.date() < day or (until and until > sync):
        output.update(message="所选时点尚未同步。")
        return output
    cutoff = 1440
    if stop.date() == day:
        cutoff = min(1440, stop.hour * 60 + stop.minute + (0 if until and stop == until else 1))
    if not has_recent_orders(day, cutoff):
        output.update(message="所选时点及此前 6 天未查到销售单，请核对营业日期和数据来源。")
        return output
    if status == "quiet" and day < now.date():
        output.update(status="live", message="")
    start = day - (days - 1) * DAY
    begin = min(start.isoformat(), week)
    invalid = set()
    if cutoff < 1440:
        invalid = {
            row[0]
            for row in query(
                """SELECT day FROM erp_buckets WHERE day IN (?,?)
               GROUP BY day HAVING min(minute)<0 OR max(minute)=0""",
                (week, today),
            )
        }
        if today in invalid:
            if until:
                output.update(message="历史录入时刻不完整，无法还原当时数据。")
                return output
            # Only a live total is meaningful if the entry time was not captured.
            cutoff = 1440
            output["comparison"] = "录入时间不全，暂停同期比较"
            output["basis"] += " 所选日为已同步合计，其余为日总计。"
        else:
            boundary = "之前" if until else "为止"
            output["basis"] += (
                f" 当日及上周同期对比按录入时间统计至 {stop:%H:%M} {boundary}。"
                "趋势和每日明细中，往日按全天统计。"
            )
    data = {
        r["day"]: r
        for r in query(
            f"""SELECT day,{TOTALS} FROM erp_buckets
           WHERE day BETWEEN ? AND ? AND (day<? OR ?=1440 OR (minute>=0 AND minute<?))
           GROUP BY day""",
            (begin, today, today, cutoff, cutoff),
        )
    }

    def daily(key):
        return point(key, data.get(key), first <= key <= last)

    current = daily(today)
    previous = None
    if not invalid and week >= first:
        if cutoff < 1440:
            matched = one(
                f"""SELECT {TOTALS} FROM erp_buckets
                    WHERE day=? AND minute>=0 AND minute<? GROUP BY day""",
                (week, cutoff),
            )
            previous = point(week, matched)
        else:
            previous = daily(week)
        output["comparison"] = "较上周同期" if cutoff < 1440 else "较上周同日"
    elif week in invalid and today not in invalid:
        output["comparison"] = "上周录入时间不全，暂停同期比较"
    output.update(
        current=current,
        previous=previous,
        series=[daily((start + i * DAY).isoformat()) for i in range(days)],
        stores=_stores(today, week, cutoff, bool(previous)),
    )
    if not output["stores"] and current["orders"] and status == "stale":
        output["message"] = f"同步延迟，仅有 {first} 至 {last} 的每日汇总，暂无门店明细。"
    if until is None:
        note = one("SELECT * FROM insight_notes WHERE day=? AND days=?", (today, days))
        if note:
            stored = json.loads(note["payload"])
            # Do not display a previous conclusion under changed facts.
            if stored.get("values") == note_values(output):
                output.update(notes=stored["notes"], generated_at=note["generated_at"])
    return output


def can_analyze(snapshot):
    """A failed current refresh does not invalidate a previously closed business day."""
    return bool(
        snapshot["current"]
        and (
            snapshot["status"] == "live"
            or (
                snapshot["status"] == "stale"
                and snapshot["date"] < stamp(snapshot["as_of"]).date().isoformat()
            )
        )
    )


def note_values(snapshot):
    return [snapshot[key] for key in ("current", "previous", "series", "stores", "comparison")]


def verified_metrics(view):
    """Subtract the two values actually displayed, including percentage points."""
    current, previous = view.get("current"), view.get("previous")
    if not current:
        return {}
    verified = {}
    for key, label, unit in (
        ("sales", "当日销售额", "元"),
        ("orders", "当日累计", "张销售单"),
        ("avg", "单均销售额", "元"),
        ("rate", "已收款单占比", "%"),
    ):
        value = current[key]
        if value is None:
            continue
        spec = "," if key == "orders" else ",.2f"
        suffix = unit if key == "rate" else " " + unit
        title = f"{label} {value:{spec}}{suffix}"
        change = ""
        if previous and previous[key] is not None:
            diff = Decimal(str(value)) - Decimal(str(previous[key]))
            change = view["comparison"]
            if diff:
                action = ("上升" if diff > 0 else "下降") if key == "rate" else (
                    "增加" if diff > 0 else "减少"
                )
                diff_unit = " 个百分点" if key == "rate" else suffix
                change += f"{action} {abs(diff):{spec}}{diff_unit}。"
            else:
                change += "持平。"
        verified[key] = {"title": title, "change": change}
    return verified


def observations(view):
    """Comparable statements for the editor, derived from the very same dashboard."""
    current, previous = view["current"], view["previous"]
    values = view["verified"]
    options = {}
    for key in METRICS:
        metric = values.get(key)
        if metric:
            change = metric["change"]
            options[key] = [metric["title"] + ("，" + change if change else "。")]
        else:
            options[key] = ["缺少计算这项指标所需的数据。"]

    # A qualitative comparison must agree with both displayed series as well.
    if previous:
        directions = {}
        for key, label in (("sales", "销售额"), ("orders", "单量"), ("avg", "单均金额")):
            a, b = current[key], previous[key]
            if a is not None and b is not None:
                directions[key] = label + ("增加" if a > b else "减少" if a < b else "持平")
        for first, second in (("sales", "orders"), ("orders", "avg"), ("avg", "sales")):
            if first in directions and second in directions:
                options[first].append(
                    f"{view['comparison']}，{directions[first]}，{directions[second]}。"
                )
    n = current["orders"]
    if n:
        options["rate"].append(
            f"{n} 单中有 {current['paid']} 单标为已收款，{n - current['paid']} 单未标记。"
        )
    stores = view["stores"]
    if stores and n and sum(s["orders"] for s in stores) == n:
        top = max(stores, key=lambda s: s["orders"])
        if top["store_id"] > 0:
            label = f"门店 {top['store_id']}"
            options["orders"].append(f"{label}有 {top['orders']} 单，占当日单量的 {top['orders']/n:.1%}。")
            if top["sales"] is not None and "avg" in values:
                options["avg"].append(
                    f"{label}有 {top['orders']} 单，单均 {top['sales']/top['orders']:,.2f} 元。"
                )
        if "sales" in values and all(s["sales"] is not None for s in stores):
            best = max(stores, key=lambda s: s["sales"])
            if best["store_id"] > 0:
                options["sales"].append(
                    f"门店 {best['store_id']} 销售额最高，为 {best['sales']:,.2f} 元。"
                )
    return options


def facts_for_board(result):
    keep = ("date", "as_of", "status", "comparison", "basis", "current", "previous", "series")
    return {k: result[k] for k in keep} | {
        "verified": verified_metrics(result),
        "store_count": len(result["stores"]),
        "stores": result["stores"][:30],
    }


def report_sales(overview, end):
    """The same cutoff applies to the day total and the two-hour count."""
    return facts_for_board(overview) | {
        "period_orders": interval_count(end - 2 * HOUR, one("SELECT * FROM erp_state"))
    }


def interval_count(start: datetime, state):
    """Count a complete two-hour interval. Unknown timing is not treated as zero."""
    first = start.date().isoformat()
    if (
        not state
        or not state["synced_at"]
        or not state["first_day"] <= first <= state["last_day"]
        or stamp(state["synced_at"]) < start + 2 * HOUR
    ):
        return None
    minute = start.hour * 60
    row = one(
        """SELECT min(minute),max(minute),
           sum(CASE WHEN minute>=? AND minute<? THEN orders ELSE 0 END)
           FROM erp_buckets WHERE day=?""",
        (minute, minute + 120, first),
    )
    if row[0] is None:
        return 0 if has_recent_orders(start.date()) else None
    if row[0] < 0 or row[1] == 0:
        return None
    return row[2]


def candidate_forecasts(end: datetime, now: datetime, *, replay=False):
    """Forecast options from prior weeks only. The model selects a band, never invents sales."""
    state, status, _ = sync_state(now)
    if not state or not state["synced_at"] or end > min(now, stamp(state["synced_at"])):
        return None
    if not replay and (status != "live" or now - end > timedelta(minutes=15)):
        return None
    if not one(
        "SELECT 1 FROM erp_buckets WHERE day>=? AND day<? LIMIT 1",
        ((end.date() - 7 * DAY).isoformat(), end.date().isoformat()),
    ):
        return None
    samples = []
    for i in range(1, 9):
        slot = end - i * 7 * DAY
        value = interval_count(slot, state)
        if value is not None:
            samples.append({"date": slot.date().isoformat(), "value": value})
    if len(samples) < 4 or not any(v["value"] for v in samples):
        return None
    series = []
    for i in range(5, 0, -1):
        at = end - i * 2 * HOUR
        count = interval_count(at, state)
        if count is not None:
            series.append({"at": (at + 2 * HOUR).isoformat(), "value": count})
    all_values = sorted(v["value"] for v in samples)
    recent = [v["value"] for v in samples[:4]]
    bands = {
        "history": [min(all_values), max(all_values)],
        "recent": [min(recent), max(recent)],
    }
    return dict(samples=samples, bands=bands, series=series, median=median(all_values))
