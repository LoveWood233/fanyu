import json
from datetime import UTC, datetime, timedelta

import pytest
from flask import Flask

from server.db import close_db, init_db, run
from server.media_insights import media_facts, media_stats

START = datetime.fromisoformat("2026-12-26T00:00:00+08:00")
HOUR = timedelta(hours=1)


@pytest.fixture
def library(tmp_path):
    app = Flask(__name__)
    app.config["DATA"] = tmp_path
    app.teardown_appcontext(close_db)
    init_db(tmp_path)
    with app.app_context():
        for uid, role in enumerate(("admin", "employee", "employee"), 1):
            run(
                """INSERT INTO users(id,username,name,department,role,password_hash,recovery_hash,created_at)
                   VALUES(?,?,'私密姓名','私密部门',?,'secret','secret','2025')""",
                (uid, f"user{uid}", role),
            )
        yield


def add(kind, second, uid=2):
    created = (START + timedelta(seconds=second)).astimezone(UTC).isoformat()
    key = None if kind in ("idea", "douyin") else f"secret/{kind}/{second}/{uid}"
    return run(
        """INSERT INTO items(kind,user_id,title,file_key,body,created_at)
           VALUES(?,?,'私密标题',?,'secret',?)""",
        (kind, uid, key, created),
    ).lastrowid


def test_windows_and_roles(library):
    add("image", -1)
    add("video", 0)
    add("image", 3599)
    add("voice", 0, 1)
    add("idea", 0, 3)
    add("douyin", 1)
    add("audio", 3600)
    add("image", 7200)
    add("video", 86400)
    stats = media_stats(START.astimezone(UTC), START + HOUR)
    assert stats["start"] == START.isoformat()
    assert stats["end"] == (START + HOUR).isoformat()
    assert stats["employees"] == 2
    assert stats["participants"] == 1
    assert stats["total"] == 3 and stats["employee_total"] == 2
    assert stats["ideas"] == stats["douyin"] == 1
    employee, admin = stats["people"]
    assert employee["video"] == employee["image"] == 1
    assert admin["role"] == "admin" and admin["voice"] == 1
    assert stats["uploads"][0]["created_at"] == "2026-12-26T00:59:59+08:00"
    assert media_stats(START, START + 2 * HOUR)["total"] == 4
    assert media_stats(START, START + 24 * HOUR)["total"] == 5
    assert media_stats(START + 24 * HOUR, START + 25 * HOUR)["total"] == 1


def test_sources_and_plays(library):
    old = add("image", -10, 3)
    current = add("video", 1)
    other = add("audio", 2)
    idea = add("idea", -2)
    first, second, future = (add("work", t, 1) for t in (10, 20, 3600))
    for link in (
        (first, current, "画面"),
        (first, current, "原声"),
        (first, old, "画面"),
        (first, idea, "灵感"),
        (second, current, "画面"),
        (future, other, "配乐"),
    ):
        run("INSERT INTO sources VALUES(?,?,?)", link)
    run("UPDATE items SET views=42 WHERE id=?", (first,))
    for offset in (-1, 100, 3600):
        run(
            "INSERT INTO plays(work_id,viewer_id,played_at) VALUES(?,2,?)",
            (first, int(START.timestamp()) + offset),
        )
    stats = media_stats(START, START + HOUR)
    assert stats["plays"] == 1
    assert stats["used_sources"] == 2 and stats["adopted"] == 1
    assert [w["id"] for w in stats["works"]] == [second, first]
    assert stats["works"][1]["views"] == 42
    assert len(stats["works"][1]["sources"]) == 4
    unused, used = stats["uploads"]
    assert unused["works"] == []
    assert [w["id"] for w in used["works"]] == [second, first]
    assert "secret" not in json.dumps(stats)
    facts = media_facts(stats)
    assert "私密" not in json.dumps(facts, ensure_ascii=False)
    assert facts["works"][1]["sources"] == [
        {"code": f"M{current:06d}", "user_id": 2},
        {"code": f"M{old:06d}", "user_id": 3},
    ]


def test_uploaded_video_never_counts_as_a_finished_work(library):
    from server.insight_worker import media_summary

    add("video", 5, 1)
    add("image", 15, 2)
    stats = media_stats(START, START + HOUR)
    for focus in ("people", "works", "types", "ideas"):
        text = media_summary(stats, names=False, focus=focus)
        assert "1 名员工上传 1 份素材（U2 1 份）" in text
        assert "管理员另上传 1 份（U1 1 份）" in text
        assert "没有新入库成片" in text and "入库 1 条成片" not in text
        assert "私密" not in text
    assert "图片 1 份、视频 1 份" in media_summary(stats, focus="types")
    add("work", 45, 2)
    result = media_summary(media_stats(START, START + HOUR), names=False, focus="works")
    assert result.startswith("U2 入库 1 条成片") and "U1 入库" not in result


def test_empty_and_bounded_model_input(library):
    stats = media_stats(START, START + HOUR)
    assert stats["total"] == stats["participants"] == stats["adopted"] == 0
    assert stats["people"] == stats["works"] == stats["uploads"] == []
    for second in range(51):
        add("image", second)
    facts = media_facts(media_stats(START, START + HOUR))
    assert facts["total"] == 51 and len(facts["uploads"]) == 50


def test_inactive_history_and_app_isolation(library, tmp_path):
    add("image", 0)
    run("UPDATE users SET active=0 WHERE id=2")
    stats = media_stats(START, START + HOUR)
    assert stats["employees"] == 1
    assert stats["people"][0]["id"] == 2 and stats["employee_total"] == 1

    other = Flask(__name__)
    other.config["DATA"] = tmp_path / "other"
    init_db(other.config["DATA"])
    other.teardown_appcontext(close_db)
    with other.app_context():
        assert media_stats(START, START + HOUR)["total"] == 0
    assert media_stats(START, START + HOUR) == stats
