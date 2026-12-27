"""Check a historical slot in memory. Only --call-api sends six paid requests."""

import argparse
import json
import os
import re
import secrets
import sqlite3
from contextlib import closing
from datetime import datetime
from pathlib import Path
from tempfile import TemporaryDirectory

from flask import g
from werkzeug.security import generate_password_hash

from . import auth, insight_ai
from .app import create_app
from .db import one
from .erp_insights import CHINA, HOUR, board, can_analyze, candidate_forecasts, stamp
from .insight_worker import generate, iso, rounded
from .media_insights import media_stats


def check(condition, message):
    if not condition:
        raise SystemExit(message)


def verify(app, end, now, call_api):
    check(not one("PRAGMA database_list")["file"], "验收只能在内存副本运行。")
    day = (end - HOUR).date()
    sales = board(day, 30, now, until=end)["current"]
    check(sales and can_analyze(board(day, 7, now)), "请选择已经同步的历史营业日。")
    check(candidate_forecasts(end, now, replay=True), "该时段没有足够的历史预测样本。")
    hours = [media_stats(t - HOUR, t) for t in (end - HOUR, end)]
    busiest = max(hours, key=lambda h: h["total"])
    check(busiest["total"], "请选择有实际投稿的两小时时段。")
    login, password = "check-" + secrets.token_hex(6), secrets.token_urlsafe(24)
    auth.add_user(
        login,
        generate_password_hash(password),
        "报告验收",
        "",
        "admin",
        auth.new_code(),
    )
    client = app.test_client()

    def post(path, **fields):
        response = client.post("/fy/api/" + path, json=fields)
        check(
            response.status_code == 200, f"{path} 未通过，HTTP {response.status_code}。"
        )
        return response.get_json()

    post("auth/login", username=login, password=password)
    uri = (
        "/fy/api/insights/media?date="
        + day.isoformat()
        + "&hour="
        + str((end - 2 * HOUR).hour)
        + "&span=2"
    )
    shown = client.get(uri).get_json()
    count = sum(h["total"] for h in hours)
    check(shown.get("total") == count, "管理员页和两个小时的投稿数不符。")
    print("已检查管理员会话、历史投稿、销售快照和预测样本。", flush=True)
    if not call_api:
        print("仅检查输入，未调用模型。")
        return
    check(insight_ai.configured(), "未配置后端密钥，尚未执行正式调用。")

    # The only writable connection belongs to this isolated in-memory app.
    # Force new responses even when a successful archive already exists.
    for kind, cutoff in (("media", stamp(busiest["end"])), ("business", end)):
        g.db.execute(
            "UPDATE insight_reports SET ai=0 WHERE kind=? AND end_at=?",
            (kind, iso(cutoff)),
        )
        status = generate(kind, cutoff, now, replay=True, retry=True)
        check(status == "completed", f"{kind} 调用未完成，状态为 {status}。")
        row = one(
            "SELECT id,ai,api_ref,payload FROM insight_reports WHERE kind=? AND end_at=?",
            (kind, iso(cutoff)),
        )
        check(row["ai"] and row["api_ref"], "缺少正式响应记录。")
        print(f"{kind} 已获得新响应。", flush=True)

    report = json.loads(row["payload"])
    check(report["advice"] and report["suggestions"], "本期建议或追问为空。")
    forecast = report["forecast"]
    check(
        forecast and forecast.get("version") == 2 and
        forecast["low"] <= forecast["point"] <= forecast["high"] and forecast["actual"] is None,
        "未取得历史回算区间或中心估计有误。",
    )
    print("已返回历史回算区间及中心估计。")
    g.db.execute("DELETE FROM insight_notes WHERE day=? AND days=7", (day.isoformat(),))
    result = post("insights/erp/notes", date=day.isoformat(), days=7)
    notes = result["notes"]
    check(
        len(notes) == 4
        and all(n["ai"] and n["advice"] and n["summary"] for n in notes.values()),
        "四项指标的 AI 总结与建议不完整。",
    )
    print("四项指标均有 AI 总结与建议。", flush=True)
    questions = [
        (
            "这两小时内，员工和管理员合计新上传了多少份媒体素材？",
            count,
        ),
        ("沿用上一问的报告，截至该时点当天累计多少张销售单？", sales["orders"]),
    ]
    for i, (question, expected) in enumerate(questions, 1):
        messages = post(
            "insights/chat",
            report_id=row["id"],
            question=question + "只用阿拉伯数字回答。",
        )["messages"]
        answer = messages[-1]["content"].replace(",", "").strip()
        check(
            len(messages) == 2 * i and messages[-1]["role"] == "assistant",
            "对话轮次错误。",
        )
        check(
            re.fullmatch(str(expected) + r"[份张单。]*", answer),
            f"第 {i} 轮回答与快照不符或格式有误。",
        )
    saved = client.get("/fy/api/insights/report?id=" + str(row["id"])).get_json()
    check(saved["messages"] == messages, "刷新后对话不一致。")
    print("两轮追问与历史统计相符，刷新后对话保留。")


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("--end", required=True, type=datetime.fromisoformat)
    parser.add_argument(
        "--call-api", action="store_true", help="调用正式接口，产生费用"
    )
    args = parser.parse_args()
    end = (
        args.end.astimezone(CHINA)
        if args.end.tzinfo
        else args.end.replace(tzinfo=CHINA)
    )
    now = datetime.now(CHINA)
    check(end == rounded(end, 2) and end <= now, "请选择已结束的北京时间偶数整点。")
    check(os.environ.get("FY_DATA"), "需要设置 FY_DATA。")
    source = (Path(os.environ["FY_DATA"]) / "fy.sqlite3").resolve()
    check(source.is_file(), "找不到网站数据库。")
    with TemporaryDirectory() as tmp:
        app = create_app(tmp, testing=True)
        with app.app_context():
            g.db = sqlite3.connect(":memory:", isolation_level=None)
            g.db.row_factory = sqlite3.Row
            with closing(
                sqlite3.connect(source.as_uri() + "?mode=ro", uri=True)
            ) as live:
                live.backup(g.db)
            verify(app, end, now, args.call_api)


if __name__ == "__main__":
    main()
