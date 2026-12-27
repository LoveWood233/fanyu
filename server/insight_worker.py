"""Generate the last completed hour and the last completed two-hour brief, Beijing time."""

import argparse
import json
import sys
from datetime import datetime, timedelta

from . import forecast, insight_ai as ai
from .db import one, run, transaction
from .erp_insights import (
    CHINA,
    HOUR,
    board,
    can_analyze,
    candidate_forecasts,
    facts_for_board,
    interval_count,
    note_values,
    observations,
    report_sales,
    stamp,
    verified_metrics,
)
from .media_insights import media_facts, media_stats


def iso(dt):
    return dt.astimezone(CHINA).isoformat(timespec="seconds")


def pack(data):
    return json.dumps(data, ensure_ascii=False, separators=(",", ":"), allow_nan=False)


def rounded(now, hours=1):
    return now.replace(hour=now.hour - now.hour % hours, minute=0, second=0, microsecond=0)


def media_summary(stats, *, names=True, focus="people"):
    """Let the editor prioritize facts, never infer an uploaded video is a finished work."""
    def who(person):
        return person["name"] if names else "U" + str(person["id"])

    def contributors(role):
        group = [p for p in stats["people"] if p["role"] == role]
        if not group:
            return ""
        entries = [f"{who(p)} {p['total']} 份" for p in group[:5]]
        if len(group) > 5:
            entries.append(f"另有 {len(group) - 5} 人")
        return "（" + "、".join(entries) + "）"

    people = (
        f"当前启用员工 {stats['employees']} 人，{stats['participants']} 名员工上传 "
        f"{stats['employee_total']} 份素材" + contributors("employee")
    )
    admin_n = stats["total"] - stats["employee_total"]
    if admin_n:
        people += f"。管理员另上传 {admin_n} 份" + contributors("admin")
    owners = {}
    for item in stats["works"]:
        uid = item["user_id"]
        label = item["name"] if names else f"U{uid}"
        owners[uid] = (label, owners.get(uid, (label, 0))[1] + 1)
    works = "没有新入库成片"
    if owners:
        works = "、".join(f"{label} 入库 {n} 条成片" for label, n in list(owners.values())[:5])
        if len(owners) > 5:
            works += f"，另有 {len(owners) - 5} 人入库，共 {len(stats['works'])} 条"
    sections = {"people": people, "works": works}
    if stats["ideas"] or stats["douyin"]:
        sections["ideas"] = f"新增 {stats['ideas']} 条创意和 {stats['douyin']} 条视频推荐"
    if focus == "types" and stats["total"]:
        counts = []
        for key, label in (("image", "图片"), ("video", "视频"), ("voice", "人声"), ("audio", "音频")):
            n = sum(p[key] for p in stats["people"])
            if n:
                counts.append(f"{label} {n} 份")
        sections["types"] = "本期上传" + "、".join(counts)
    first = focus if focus in sections and (focus != "works" or owners) else "people"
    return "。".join([sections.pop(first), *sections.values()]) + "。"


def anonymized(stats):
    facts = media_facts(stats)
    # The stored work view counter is lifetime. Only use time-bounded play events here.
    for p in facts["people"]:
        p["id"] = "U" + str(p["id"])
    for upload in facts["uploads"]:
        upload["user_id"] = "U" + str(upload["user_id"])
    for work in facts["works"]:
        work.pop("views", None)
        work["user_id"] = "U" + str(work["user_id"])
        for ref in work["sources"]:
            ref["user_id"] = "U" + str(ref["user_id"])
    facts.update(start=stats["start"], end=stats["end"])
    return facts


def overview_facts(start, end):
    stats = media_stats(start, end)
    facts = {"media": anonymized(stats)}
    if end - start > HOUR:
        prev = media_facts(media_stats(start - (end - start), start))
        facts["previous_media"] = {k: v for k, v in prev.items() if isinstance(v, int)}
    return stats, facts


def update_notes(snapshot, now):
    """Reuse an analysis only while its displayed inputs still agree."""
    if not can_analyze(snapshot) or snapshot["notes"]:
        return False
    if not ai.configured():
        raise ai.ServiceError("unconfigured")
    inputs = facts_for_board(snapshot)
    notes, reference = ai.request_model(ai.ERP_TASK, inputs, ai.notes_schema(observations(inputs)))
    notes = {
        key: dict(summary=obj["summary"], advice=ai.advice_from(obj, inputs["stores"]), ai=True)
        for key, obj in notes.items()
    }
    run(
        """INSERT INTO insight_notes(day,days,generated_at,as_of,payload,api_ref) VALUES(?,?,?,?,?,?)
           ON CONFLICT(day,days) DO UPDATE SET generated_at=excluded.generated_at,
           as_of=excluded.as_of,payload=excluded.payload,api_ref=excluded.api_ref
           WHERE excluded.as_of>=insight_notes.as_of""",
        (
            snapshot["date"],
            snapshot["days"],
            iso(now),
            snapshot["as_of"],
            pack({"values": note_values(snapshot), "notes": notes}),
            reference,
        ),
    )
    return True


def period_activity(facts):
    media, previous = facts["media"], facts.get("previous_media", {})
    period = facts["business"].get("period_orders")
    when = f"{media['start'][11:16]}–{media['end'][11:16]}"
    activity = f"{when} 新增 {period} 张销售单。\n" if period is not None else when + "，"
    activity += (
        f"{media['people_count']} 人上传 {media['total']} 份素材，"
        f"入库 {media['work_count']} 条成片，站内播放 {media['plays']} 次。"
    )
    extra, changes = [], []
    for key, label, unit in (
        ("total", "素材", "份"),
        ("work_count", "成片", "条"),
        ("ideas", "创意", "条"),
        ("douyin", "视频推荐", "条"),
    ):
        if key in ("ideas", "douyin") and media[key]:
            extra.append(f"{media[key]} {unit}{label}")
        if key in previous and (delta := media[key] - previous[key]):
            changes.append(f"{label}{'增加' if delta > 0 else '减少'} {abs(delta)} {unit}")
    if extra:
        activity += "另有 " + "、".join(extra) + "。"
    if changes:
        activity += "\n较前两小时，" + "，".join(changes) + "。"
    return activity


def _business(end, now, facts, stats, retrospective):
    day = (end - timedelta(seconds=1)).date()
    overview = board(day, 30, now, until=end)
    # board(until=...) only returns a current value when the cache covers
    # this exact cutoff, even if a later connection attempt failed.
    valid = overview["current"] is not None
    synced = stamp(overview["as_of"]) if overview["as_of"] else None
    status = "本期销售快照不完整，未计算销售变化。"
    if valid:
        facts["business"] = report_sales(overview, end)
        status = f"销售数据按单据日期统计，最近同步 {synced:%m/%d %H:%M}。"
    else:
        facts["business"] = {"status": "unavailable"}
        if synced and end - 2 * HOUR < synced < end:
            # The last known total is useful, but cannot stand in for a full slot.
            partial = board(day, 30, now)
            if partial["current"] and partial["as_of"] == overview["as_of"]:
                facts["business_preview"] = facts_for_board(partial)
                status = (
                    f"销售数据仅同步至 {synced:%m/%d %H:%M}，当日已记录 "
                    f"{partial['current']['orders']} 单。尚未覆盖本期末，未计算时段新增和预测。"
                )
    # Require a working sales feed for live reports. During replay a later
    # undated posting must not veto a forecast that was possible at cutoff.
    if valid or retrospective:
        candidates = candidate_forecasts(end, now, replay=retrospective)
        if candidates:
            facts["forecast_candidates"] = candidates
    result = dict(
        title=f"{stats['total']} 份素材，{len(stats['works'])} 条新成片",
        summary="本期仅显示已核对的统计数据。",
        media=period_activity(facts),
        erp_date=day.isoformat() if valid else None,
        advice="",
        forecast=None,
        erp_status=status,
        suggestions=["本期哪些员工提交了素材？", "有哪些新成片，引用了谁的素材？"],
    )
    if valid:
        current = overview["current"]
        result["title"] = f"当日累计 {current['orders']} 张销售单"
        result["summary"] = f"其中 {current['paid']} 张标记为已收款。"
        if current["sales"] is not None:
            result["summary"] += f"销售额 {current['sales']:,.2f} 元，未扣退货。"
    return result


def forecast_result(candidates):
    decision, ref = forecast.ask(candidates["inputs"])
    values = forecast.calibrated(candidates["calibration"], decision["estimate"])
    candidates.update(estimate=decision["estimate"], model=forecast.MODEL, api_ref=ref)
    return dict(
        **values, actual=None, series=candidates["series"], version=2,
        method=(
            "按工作日和周末分别参考过去八周，结合当日入账进度和 AI 估计。"
            f"用此前 {values['calibration_count']} 个同时段的误差估算范围，仅供参考。"
        ),
    )


def analyze_business(facts, result):
    """The model chooses what matters. Numbers and comparison labels come from the ledger."""
    sales = facts["business"]
    metrics = verified_metrics(sales)
    inputs = facts | {"business": sales | {"verified": metrics}}
    inputs.pop("forecast_candidates", None)
    media = facts["media"]
    choices = [f"当前启用员工 {media['employees']} 人，本期 {media['participants']} 名员工投稿。"]
    if metrics:
        for candidates in observations(inputs["business"]).values():
            choices.extend(candidates[1:])
    model, ref = ai.request_model(
        ai.BUSINESS_TASK, inputs, ai.business_schema(choices), model=forecast.MODEL
    )
    focus = metrics.get(model["focus"]) or metrics.get("orders")
    support = metrics.get(model["support"])
    title = f"{media['total']} 份素材，{media['work_count']} 条新成片"
    summary = ""
    if focus:
        title = focus["title"]
        summary = focus["change"]
        if support and support is not focus:
            summary += support["title"] + ("，" + support["change"] if support["change"] else "。")
    stores = facts.get("business_preview", sales).get("stores", [])
    summary += model["summary"]
    advice = ai.advice_from(model, stores)
    if not summary or not model["questions"]:
        raise ai.ServiceError("format")
    result.update(
        title=title,
        summary=summary,
        advice=advice,
        media=period_activity(facts),
        suggestions=model["questions"][:3],
    )
    if "forecast_candidates" in facts:
        try:
            result["forecast"] = forecast_result(facts["forecast_candidates"])
        except ai.ServiceError as exc:
            result["forecast_note"] = "预测服务未返回结果，本期保留已生成的经营分析。"
            facts["forecast_error"] = str(exc)
    return ref


def generate(kind, end, now, *, replay=False, retry=False):
    hours = 1 if kind == "media" else 2
    if end > now or end != rounded(end, hours):
        raise ValueError("只能统计已经结束的整点时段")
    old = one("SELECT ai,payload FROM insight_reports WHERE kind=? AND end_at=?", (kind, iso(end)))
    if old and (old["ai"] or not retry):
        return "cached"
    # At the next hourly run, a delayed sync may now cover the previous
    # two-hour report. Keep its original timestamp until new facts are ready.
    catch_up = old and not replay and not ai.configured()
    if catch_up and (kind == "media" or json.loads(old["payload"]).get("erp_date")):
        return "cached"
    retrospective = replay or now - end > timedelta(minutes=15)
    start = end - hours * HOUR
    stats, facts = overview_facts(start, end)
    facts["retrospective"] = retrospective
    if kind == "media":
        result = {"summary": media_summary(stats, names=False)}
    else:
        result = _business(end, now, facts, stats, retrospective)
        if catch_up and not result["erp_date"]:
            return "cached"
    ref = failure = None
    try:
        if kind == "media":
            model, ref = ai.request_model(ai.MEDIA_TASK, facts, ai.MEDIA_SCHEMA)
            result["summary"] = media_summary(stats, names=False, focus=model["focus"])
            if stats["total"] or stats["works"] or stats["ideas"] or stats["douyin"]:
                result["advice"] = ai.qualitative(model["advice"], [])
        else:
            ref = analyze_business(facts, result)
    except ai.ServiceError as e:
        ref, failure = None, str(e)
    with transaction():
        # Never overwrite a successful archived result, including during concurrent retries.
        run(
            """INSERT INTO insight_reports
                (kind,end_at,generated_at,facts,payload,ai,retrospective,error,api_ref)
               VALUES (?,?,?,?,?,?,?,?,?) ON CONFLICT(kind,end_at) DO UPDATE SET
                generated_at=excluded.generated_at,facts=excluded.facts,payload=excluded.payload,
                ai=excluded.ai,retrospective=excluded.retrospective,error=excluded.error,
                api_ref=excluded.api_ref WHERE insight_reports.ai=0""",
            (
                kind,
                iso(end),
                iso(now),
                pack(facts),
                pack(result),
                int(bool(ref)),
                int(retrospective),
                failure,
                ref,
            ),
        )
    return "completed" if ref else failure


def report_with_actual(row, state):
    """Only attach the outcome on read, once the following two hours are covered."""
    result = json.loads(row["payload"])
    result["actual"] = interval_count(stamp(row["end_at"]), state)
    if result["forecast"]:
        result["forecast"]["actual"] = result["actual"]
    return result


def history_result(row, identities, state):
    result = report_with_actual(row, state)
    end = stamp(row["end_at"])
    start = end - 2 * HOUR
    for key in ("title", "summary", "advice", "media"):
        result[key] = ai.with_names(result[key], identities)
    result["suggestions"] = [ai.with_names(q, identities) for q in result["suggestions"]]
    result.update(
        id=row["id"],
        start=iso(start),
        end=row["end_at"],
        next_at=iso(end + 2 * HOUR),
        generated_at=row["generated_at"],
        ai=bool(row["ai"]),
        retrospective=bool(row["retrospective"]),
        media_date=start.date().isoformat(),
        media_hour=start.hour,
    )
    return result


def work(now, at=None, kind=None, retry=False):
    status = {}
    for name, n in (("media", 1), ("business", 2)):
        if kind and kind != name:
            continue
        end = rounded(now, n) if at is None else at
        status[name] = generate(name, end, now, replay=at is not None, retry=retry)
    if not kind or kind == "business":
        day = (at - timedelta(seconds=1)).date() if at else now.date()
        try:
            snapshot = board(day, 7, now)
            if update_notes(snapshot, now):
                status["notes"] = "completed"
        except ai.ServiceError as exc:
            status["notes"] = str(exc)
    return status


def main():
    from .app import create_app

    p = argparse.ArgumentParser(description=__doc__)
    p.add_argument("--at", type=datetime.fromisoformat, help="复盘的结束时点，北京时间整点")
    p.add_argument("--kind", choices=("media", "business"))
    p.add_argument("--retry", action="store_true", help="只重试没有成功生成的报告")
    args = p.parse_args()
    now = datetime.now(CHINA)
    at = args.at
    if at:
        at = at.astimezone(CHINA) if at.tzinfo else at.replace(tzinfo=CHINA)
        if at > now or rounded(at, 1 if args.kind == "media" else 2) != at:
            p.error("复盘只能选择已结束的整点，经营分析请选择偶数整点")
    with create_app().app_context():
        status = work(now, at, args.kind, args.retry)
    print(pack(status))
    return int(any(v not in {"cached", "completed", "unconfigured"} for v in status.values()))


if __name__ == "__main__":
    sys.exit(main())
