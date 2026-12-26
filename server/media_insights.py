"""Management reporting over the local media library. No file or archive access."""

from datetime import UTC, datetime
from zoneinfo import ZoneInfo

from .db import one, query
from .items import MEDIA

CHINA = ZoneInfo("Asia/Shanghai")


def media_stats(start: datetime, end: datetime) -> dict:
    """Count uploads, new works and play events independently in [start, end)."""
    if start.utcoffset() is None or end.utcoffset() is None or start >= end:
        raise ValueError("请使用带时区且起点早于终点的统计时段")
    bounds = (
        start.astimezone(UTC).isoformat(),
        end.astimezone(UTC).isoformat(),
    )
    uploads, people, works = {}, {}, {}
    ideas = douyin = 0
    for row in query(
        """SELECT i.id,i.code,i.title,i.kind,i.user_id,u.name,u.department,u.role,i.created_at,i.views
           FROM items i JOIN users u ON u.id=i.user_id
           WHERE i.created_at>=? AND i.created_at<? ORDER BY i.created_at DESC,i.id DESC""",
        bounds,
    ):
        kind = row["kind"]
        if kind == "idea":
            ideas += 1
            continue
        if kind == "douyin":
            douyin += 1
            continue
        item = {key: row[key] for key in ("id", "code", "title", "user_id", "name")}
        item["created_at"] = datetime.fromisoformat(row["created_at"]).astimezone(CHINA).isoformat()
        if kind == "work":
            works[row["id"]] = dict(item, views=row["views"], sources=[])
            continue
        uploads[row["id"]] = dict(item, kind=kind, works=[])
        uid = row["user_id"]
        if uid not in people:
            people[uid] = dict(
                id=uid,
                name=row["name"],
                department=row["department"],
                role=row["role"],
                total=0,
                **dict.fromkeys(MEDIA, 0),
            )
        people[uid][kind] += 1
        people[uid]["total"] += 1

    # A work can use the same material for several purposes. Keep the purposes
    # in the detail, but count one adoption and one reverse link per pair.
    used, linked = set(), set()
    for row in query(
        """SELECT s.work_id,i.id,i.code,i.title,u.name,i.user_id,i.kind,s.usage
           FROM items w JOIN sources s ON s.work_id=w.id
           JOIN items i ON i.id=s.source_id JOIN users u ON u.id=i.user_id
           WHERE w.kind='work' AND w.created_at>=? AND w.created_at<?
           ORDER BY w.created_at DESC,w.id DESC,s.rowid""",
        bounds,
    ):
        source = dict(row)
        wid = source.pop("work_id")
        if wid not in works:
            continue
        work = works[wid]
        work["sources"].append(source)
        sid = source["id"]
        if source["kind"] in MEDIA:
            used.add(sid)
            if sid in uploads and (wid, sid) not in linked:
                uploads[sid]["works"].append({k: work[k] for k in ("id", "code", "title")})
                linked.add((wid, sid))

    ranking = sorted(people.values(), key=lambda p: (-p["total"], p["id"]))
    employees = [p for p in ranking if p["role"] == "employee"]
    return {
        "start": start.astimezone(CHINA).isoformat(),
        "end": end.astimezone(CHINA).isoformat(),
        "employees": one("SELECT count(*) FROM users WHERE role='employee' AND active")[0],
        "participants": len(employees),
        "total": len(uploads),
        "employee_total": sum(p["total"] for p in employees),
        "ideas": ideas,
        "douyin": douyin,
        "plays": one(
            "SELECT count(*) FROM plays WHERE played_at>=? AND played_at<?",
            (start.timestamp(), end.timestamp()),
        )[0],
        "people": ranking,
        "uploads": list(uploads.values()),
        "works": list(works.values()),
        "used_sources": len(used),
        "adopted": len(used.intersection(uploads)),
    }


def media_facts(stats: dict) -> dict:
    """Bound model input while retaining exact totals. Never forward free text."""
    facts = {
        k: stats[k]
        for k in (
            "employees",
            "participants",
            "total",
            "employee_total",
            "ideas",
            "douyin",
            "plays",
            "used_sources",
            "adopted",
        )
    }
    facts["people_count"] = len(stats["people"])
    facts["people"] = [
        {k: p[k] for k in ("id", "role", "total", *MEDIA)} for p in stats["people"][:30]
    ]
    facts["uploads"] = [
        {"code": item["code"], "user_id": item["user_id"]} for item in stats["uploads"][:50]
    ]
    facts["work_count"] = len(stats["works"])
    facts["works"] = []
    for work in stats["works"][:20]:
        sources = {s["code"]: s["user_id"] for s in work["sources"] if s["kind"] in MEDIA}
        facts["works"].append(
            {
                "code": work["code"],
                "user_id": work["user_id"],
                "views": work["views"],
                "source_count": len(sources),
                "sources": [{"code": c, "user_id": sources[c]} for c in list(sources)[:10]],
            }
        )
    return facts
