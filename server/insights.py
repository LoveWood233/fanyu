"""Administrator web sessions only. The ERP account is never used by a request handler."""

import json
import re
from datetime import date, datetime, time

from flask import Blueprint, current_app, g, request

from . import forecast, insight_ai as ai
from .common import Problem, admin, data, field, require, web_only
from .db import audit, one, query, run, transaction
from .erp_insights import (
    CHINA, HOUR, board, can_analyze, interval_count, report_sales, stamp, sync_state, verified_metrics,
)
from .insight_worker import (
    anonymized,
    history_result,
    iso,
    media_summary,
    report_with_actual,
    rounded,
    update_notes,
)
from .media_insights import media_stats

bp = Blueprint("insights", __name__)
MISSING_AI = "智能分析暂未连接，当前可查看统计和来源。"


@bp.before_request
def restrict():
    admin()
    web_only()


def clock():
    return datetime.now(CHINA)


def identities():
    return {r["id"]: r["name"] for r in query("SELECT id,name FROM users")}


def day_arg(value, now):
    if value in ("", None):
        return now.date()
    require(isinstance(value, str) and re.fullmatch(r"\d{4}-\d{2}-\d{2}", value), "请检查日期")
    try:
        day = date.fromisoformat(value)
    except ValueError:
        raise Problem("请检查日期") from None
    require(date(1900, 1, 1) <= day <= now.date(), "请选择有效的历史日期")
    return day


@bp.get("/insights/media")
def media():
    now = clock()
    raw = request.args.get("hour")
    date_str = request.args.get("date")
    span = request.args.get("span", "1")
    require(span in ("1", "2"), "统计时长有误")
    day = day_arg(date_str, now)
    if raw is None and not date_str:
        end = rounded(now)
        start = end - int(span) * HOUR
    elif raw in ("day", None):
        start = datetime.combine(day, time.min, CHINA)
        end = min(start + 24 * HOUR, now)
    else:
        if raw == "now":
            raw = str(now.hour)
        require(re.fullmatch(r"\d{1,2}", raw) and 0 <= int(raw) <= 23, "请选择有效时段")
        start = datetime.combine(day, time(int(raw)), CHINA)
        end = min(start + int(span) * HOUR, now)
    require(start < end, "所选时段还未开始")
    stats = media_stats(start, end)
    cached = (
        one(
            "SELECT payload,generated_at,ai,facts FROM insight_reports WHERE kind='media' AND end_at=?",
            (iso(end),),
        )
        if end - start == HOUR
        else None
    )
    latest = one("SELECT created_at FROM items ORDER BY created_at DESC LIMIT 1")
    activity = None
    if latest:
        dt = stamp(latest[0])
        activity = dict(date=dt.date().isoformat(), hour=dt.hour)
    summary = media_summary(stats)
    matched = bool(
        cached and cached["ai"] and json.loads(cached["facts"])["media"] == anonymized(stats)
    )
    advice = ""
    if matched:
        payload = json.loads(cached["payload"])
        summary = ai.with_names(payload["summary"], identities())
        advice = payload.get("advice", "")
    stats.update(
        summary=summary,
        advice=advice,
        ai=matched,
        generated_at=cached["generated_at"] if matched else None,
        latest_activity=activity,
    )
    return stats


def erp_response(args, now):
    days = str(args.get("days", "7"))
    require(days in ("7", "30", "90"), "请选择 7、30 或 90 天")
    day = day_arg(args.get("date"), now)
    result = board(day, int(days), now)
    if (
        not args.get("date")
        and result["status"] == "stale"
        and not result["current"]
        and result["latest"]
    ):
        result = board(date.fromisoformat(result["latest"]), int(days), now)
    result["can_analyze"] = ai.configured() and can_analyze(result)
    return result


def store_labels():
    return {r["store"]: r["name"] for r in query("SELECT store,name FROM erp_stores")}


def localize_stores(result):
    # Only the signed-in web view receives names. Stored model facts use numbers.
    names = store_labels()
    for store in result["stores"]:
        name = names.get(store.get("store_id"))
        if name:
            store["label"] = name + " · " + store["label"]
    return result


def later_sales(end_at):
    """Read a missed cutoff from the ledger without rewriting the original brief."""
    end = stamp(end_at)
    view = board((end - HOUR).date(), 30, clock(), until=end)
    return report_sales(view, end) if view["current"] else None


def sales_revision(snapshot, end_at):
    """Compare the original cutoff, excluding orders from the next period."""
    revised = board(date.fromisoformat(snapshot["date"]), 1, clock(), until=stamp(end_at))
    if revised["current"] and any(
        revised["current"][field] != snapshot["current"][field]
        for field in ("orders", "sales", "paid")
    ):
        return {"as_of": revised["as_of"], "current": revised["current"]}


@bp.get("/insights/erp")
def erp():
    rid = request.args.get("report")
    if rid is not None:
        require(re.fullmatch(r"[1-9]\d{0,17}", rid), "请选择有效报告")
        report = one(
            "SELECT end_at,facts FROM insight_reports WHERE id=? AND kind='business'", (int(rid),)
        )
        require(report, "找不到该期报告", 404)
        snapshot = json.loads(report["facts"])["business"]
        supplemented = not snapshot.get("current")
        if supplemented:
            snapshot = later_sales(report["end_at"])
            require(snapshot, "这期报告没有销售快照。", 404)
        return localize_stores(
            dict(
                snapshot,
                status="snapshot",
                supplemented=supplemented,
                report_id=int(rid),
                end=report["end_at"],
                revision=None if supplemented else sales_revision(snapshot, report["end_at"]),
                message="",
                notes={},
                generated_at=None,
                latest=None,
                can_analyze=False,
            )
        )
    return localize_stores(erp_response(request.args, clock()))


@bp.post("/insights/erp/notes")
def notes():
    args, now = data(), clock()
    dashboard = erp_response(args, now)
    require(dashboard["can_analyze"], "当前没有可供分析的销售数据，或智能分析尚未连接。", 503)
    try:
        if update_notes(dashboard, now):
            audit("erp_notes", dashboard["date"])
    except ai.ServiceError as exc:
        current_app.logger.warning("insights.notes %s", str(exc))
        raise Problem("智能分析暂时不可用，请稍后重试。", 503) from None
    return localize_stores(erp_response(args, clock()))


@bp.get("/insights/overview")
def overview():
    row = one(
        """SELECT payload,end_at,generated_at,ai FROM insight_reports
           WHERE kind='business' ORDER BY end_at DESC LIMIT 1"""
    )
    now = clock()
    state, status, _ = sync_state(now)
    return dict(
        latest=row["end_at"] if row else None,
        generated_at=row["generated_at"] if row else None,
        title=ai.with_names(json.loads(row["payload"])["title"], identities()) if row else "",
        next_at=iso(rounded(now, 2) + 2 * HOUR),
        ai=bool(row and row["ai"]),
        erp_status=status,
        erp_stamp=state["synced_at"] if state else None,
    )


def messages(report_id):
    return [
        dict(r)
        for r in query(
            """SELECT role,content,created_at FROM insight_messages
           WHERE report_id=? AND user_id=? ORDER BY id DESC LIMIT 60""",
            (report_id, g.user["id"]),
        )[::-1]
    ]


def add_order_updates(result, end_at, state):
    """Compare each interval with the report that originally counted it."""
    end = stamp(end_at)
    for row in query(
        "SELECT end_at,facts FROM insight_reports WHERE kind='business' AND end_at IN (?,?)",
        (end_at, iso(end + 2 * HOUR)),
    ):
        original = json.loads(row["facts"])["business"].get("period_orders")
        if original is None:
            continue
        same = row["end_at"] == end_at
        orders = interval_count(end - 2 * HOUR, state) if same else result["actual"]
        if orders is not None and orders != original:
            result["period_revision" if same else "actual_revision"] = {
                "original": original,
                "orders": orders,
                "as_of": state["synced_at"],
            }


@bp.get("/insights/report")
def report():
    now, names = clock(), identities()
    requested = request.args.get("id")
    if requested is not None:
        require(re.fullmatch(r"[1-9]\d{0,17}", requested), "请选择有效报告")
    cols = "id,end_at,generated_at,payload,ai,retrospective"
    rows = query(
        f"SELECT {cols} FROM insight_reports WHERE kind='business' ORDER BY end_at DESC LIMIT 180"
    )
    state, _, _ = sync_state(now)
    history = [history_result(r, names, state) for r in rows]
    current = history[0] if history else None
    if requested is not None:
        current = next((r for r in history if r["id"] == int(requested)), None)
        if not current:
            old = one(
                f"SELECT {cols} FROM insight_reports WHERE kind='business' AND id=?",
                (int(requested),),
            )
            require(old, "找不到该期报告", 404)
            current = history_result(old, names, state)
    if current:
        add_order_updates(current, current["end"], state)
    if current and not current["erp_date"]:
        supplement = later_sales(current["end"])
        if supplement:
            current["erp_date"] = supplement["date"]
            current["supplement"] = {
                "as_of": supplement["as_of"],
                "orders": supplement["current"]["orders"],
                "period_orders": supplement["period_orders"],
            }
    available = bool(current and ai.configured())
    return dict(
        report=current,
        history=history,
        can_chat=available,
        messages=messages(current["id"]) if current else [],
        message=(
            "首期分析正在准备，稍后刷新即可。" if not current else "" if available else MISSING_AI
        ),
    )


def chat_context(row, conversation):
    state = one("SELECT * FROM erp_state WHERE id=1")
    context = {
        "end": row["end_at"],
        "snapshot": json.loads(row["facts"]),
        "report": report_with_actual(row, state),
        "conversation": conversation,
    }
    add_order_updates(context["report"], row["end_at"], state)
    context["snapshot"].pop("forecast_candidates", None)
    sales = context["snapshot"]["business"]
    if sales.get("current"):
        sales["verified"] = verified_metrics(sales)
        if revision := sales_revision(sales, row["end_at"]):
            context["sales_revision"] = revision
    elif supplement := later_sales(row["end_at"]):
        context["sales_supplement"] = supplement
    # Both intervals can change on the same sync. Name their closing reports explicitly.
    end = stamp(row["end_at"])
    updates = []
    for field_name, label, cutoff in (
        ("period_revision", "本期统计时段", end),
        ("actual_revision", "随后两小时（本期预测对应时段）", end + 2 * HOUR),
    ):
        revision = context["report"].get(field_name)
        if revision:
            updates.append(
                f"{label} {cutoff - 2 * HOUR:%Y-%m-%d %H:%M} 至 {cutoff:%m-%d %H:%M}，"
                f"{cutoff:%H:%M} 报告原记新增 {revision['original']} 单，"
                f"最新账本重算此时段实际新增 {revision['orders']} 单。"
            )
    if updates:
        context["verified_intervals"] = updates
    return context


@bp.post("/insights/chat")
def chat():
    obj = data()
    rid = obj.get("report_id")
    require(type(rid) is int and 0 < rid < 2**63, "请选择有效报告")
    text = field(obj, "question", 1000, True)
    require(not re.search(r"(?i)sk-[a-z0-9_-]{12,}", text), "请移除问题中的密钥后再发送")
    row = one(
        "SELECT facts,payload,end_at FROM insight_reports WHERE id=? AND kind='business'", (rid,)
    )
    require(row, "找不到该期报告", 404)
    require(ai.configured(), MISSING_AI, 503)
    uid = g.user["id"]
    names = identities()
    store_names = store_labels()

    def redact(content):
        for sid, name in store_names.items():
            if len(name) >= 2:
                content = content.replace(name, f"门店 {sid}")
        return ai.redact_question(content, names)

    thread = messages(rid)
    conversation = [{"role": m["role"], "content": redact(m["content"])} for m in thread[-10:]]
    conversation.append({"role": "user", "content": redact(text)})
    context = chat_context(row, conversation)
    try:
        answer, _ = ai.request_model(
            ai.CHAT_TASK, context, ai.obj(answer=ai.TEXT), tokens=3200, model=forecast.MODEL
        )
    except ai.ServiceError as exc:
        if str(exc) == "http_429":
            raise Problem("智能分析暂时繁忙，请稍后重试。", 429) from None
        raise Problem("分析服务暂未返回回答，问题已保留，请稍后重试。", 503) from None
    response = ai.with_names(answer["answer"], names)
    require(response, "没有收到可用回答，请重试。", 502)
    ts = iso(clock())
    with transaction():
        for role, content in (("user", text), ("assistant", response)):
            run(
                "INSERT INTO insight_messages(report_id,user_id,role,content,created_at) VALUES(?,?,?,?,?)",
                (rid, uid, role, content, ts),
            )
        audit("business_chat", rid)
    return {"messages": messages(rid)}
