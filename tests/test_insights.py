"""Independent, offline boundary checks. No provider responses are simulated here."""

import gzip
import json
from datetime import datetime, timedelta
from pathlib import Path

import pytest

from server import auth, insights
from server.app import bootstrap, create_app
from server.db import conn, init_db, one, run
from server.erp_insights import CHINA, board, candidate_forecasts, interval_count
from server.forecast import slot_id
from server.forecast_store import refresh
from server.insight_ai import redact_question, with_names
from server.insight_worker import generate, iso, rounded, work

BASE = "/fy/api/insights"
MOMENT = datetime(2026, 12, 26, 16, 1, tzinfo=CHINA)
DAY = timedelta(days=1)


@pytest.fixture
def app(tmp_path, monkeypatch):
    monkeypatch.delenv("OPENAI_API_KEY", raising=False)
    monkeypatch.setattr(insights, "clock", lambda: MOMENT)
    app = create_app(tmp_path, testing=True)
    bootstrap(app, "boss", "local-tests-only", "QA-team")
    return app


def admin_client(app):
    client = app.test_client()
    sign = client.post(
        "/fy/api/auth/login", json={"username": "boss", "password": "local-tests-only"}
    )
    assert sign.status_code == 200
    return client


def bucket(day, minute, count, amount, paid, store=1):
    run(
        "INSERT INTO erp_buckets VALUES (?,?,?,?,?,?,?)",
        (day.isoformat(), store, minute, count, amount, paid, None),
    )


def sales_fixture():
    # The sales ledger and the time each order became usable are different inputs.
    today = MOMENT.date()
    postings = []
    for i in range(1, 181):
        day = today - i * DAY
        for slot, orders in ((2, 1), (8, i)):
            postings.append([day.isoformat(), slot, slot_id(day, slot), orders])
    run(
        "INSERT INTO forecast_history VALUES(1,?,?,?)",
        ((today - 180 * DAY).isoformat(), iso(MOMENT), gzip.compress(json.dumps(postings).encode())),
    )
    run(
        "INSERT INTO erp_state(id,first_day,last_day,synced_at) VALUES(1,?,?,?)",
        ((today - 119 * DAY).isoformat(), today.isoformat(), iso(MOMENT)),
    )
    # Distinct stores and variable volumes. The evening sale must not be in the 16:01 comparison.
    for i in range(1, 120):
        dt = today - i * DAY
        bucket(dt, 301, 1, 36000, 1)
        bucket(dt, 970, i, 12340 * i, i - 1)
    bucket(today, 695, 2, 10106, 1)
    bucket(today, 750, 1, 999, 1, store=3)


def test_acl_and_invalid_requests(app):
    user = app.test_client()
    cli = admin_client(app)
    paths = [
        ("/overview", "GET"),
        ("/media", "GET"),
        ("/erp", "GET"),
        ("/report", "GET"),
        ("/chat", "POST"),
        ("/erp/notes", "POST"),
    ]
    for route, verb in paths:
        assert user.open(BASE + route, method=verb, json={}).status_code == 401
    assert (
        user.post(
            "/fy/api/auth/register",
            json={
                "username": "helper",
                "password": "staff-tests-only",
                "name": "员工",
                "invite": "QA-team",
            },
        ).status_code
        == 200
    )
    key = "offline-client-token"
    with app.app_context():
        run(
            "INSERT INTO tokens(user_id,digest,name,created_at) VALUES(?,?,?,?)",
            (1, auth.digest(key), "studio", iso(MOMENT)),
        )
    for route, verb in paths:
        assert user.open(BASE + route, method=verb, json={}).status_code == 403
        assert (
            cli.open(
                BASE + route, method=verb, json={}, headers={"Authorization": "Bearer " + key}
            ).status_code
            == 403
        )
    for path in (
        "/erp?days=900",
        "/erp?date=1900-02-31",
        "/erp?date=2027-01-01",
        "/media?date=0001-01-01",
        "/media?hour=-1",
        "/media?hour=23",
        "/media?span=9",
        "/report?id=0",
    ):
        assert cli.get(BASE + path).status_code == 400
    assert cli.post(BASE + "/chat", json={"report_id": True, "question": "?"}).status_code == 400
    assert (
        cli.post(
            BASE + "/chat",
            json={"report_id": 1, "question": "?"},
            headers={
                "Origin": "https://outside.invalid",
            },
        ).status_code
        == 403
    )


def test_empty_and_stale_never_fabricate_sales(app):
    cli = admin_client(app)
    r = cli.get(BASE + "/erp").get_json()
    assert r["status"] == "unavailable" and r["current"] is None and not r["series"]
    with app.app_context():
        sales_fixture()
        run("UPDATE erp_state SET error='connection interrupted'")
    result = cli.get(BASE + "/erp").get_json()
    assert result["status"] == "stale" and not result["can_analyze"]
    assert result["current"]["orders"] == 3 and "interrupted" not in result["message"]
    assert cli.post(BASE + "/erp/notes", json={}).status_code == 503


def test_period_comparison_is_weighted_and_not_a_full_day(app):
    with app.app_context():
        sales_fixture()
        today = MOMENT.date()
        live = board(today, 7, MOMENT)
        assert live["previous"]["orders"] == 1
        assert live["current"]["orders"] == 3
        assert live["series"][-2]["orders"] == 2
        assert board(today, 30, MOMENT)["series"][-8]["orders"] == 8
        assert live["current"]["sales"] == 111.05
        assert live["current"]["avg"] == 37.02
        assert live["current"]["rate"] == 66.67
        assert live["current"]["received"] is None
        assert [s["orders"] for s in live["stores"]] == [2, 1]
        for days in (7, 30, 90):
            report = board(today - DAY, days, MOMENT)
            assert len(report["series"]) == days
            assert [r["orders"] for r in report["series"]] == list(range(days + 1, 1, -1))
            assert report["previous"]["orders"] == 9
            expected_cents = sum(36000 + i * 12340 for i in range(1, days + 1))
            assert sum(round(x["sales"] * 100) for x in report["series"]) == expected_cents
        assert board(today - 180 * DAY, 7, MOMENT)["current"] is None
        bucket(today - DAY, -1, 1, None, 0)
        not_comparable = board(today, 7, MOMENT)
        assert not_comparable["series"][-2]["orders"] == 3
        assert not_comparable["series"][-2]["sales"] is None
        assert not_comparable["previous"]["orders"] == 1
        bucket(today - 7 * DAY, -1, 1, 100, 0)
        assert board(today, 7, MOMENT)["previous"] is None
        assert board(today - DAY, 7, MOMENT)["current"]["sales"] is None


def test_verified_changes_use_display_values_and_comparison_period():
    from server.erp_insights import verified_metrics
    from server.insight_ai import qualitative

    view = dict(
        current=dict(orders=91, rate=83.52, sales=239458.5, avg=2631.41),
        previous=dict(orders=98, rate=98.98, sales=302558.25, avg=3087.33),
        comparison="较上周同期",
    )
    correct = verified_metrics(view)
    assert correct["rate"]["change"] == "较上周同期下降 15.46 个百分点。"
    assert correct["sales"]["change"] == "较上周同期减少 63,099.75 元。"
    assert correct["orders"]["change"] == "较上周同期减少 7 张销售单。"
    assert correct["avg"]["change"] == "较上周同期减少 455.92 元。"
    view["previous"].update(orders=0, rate=70, sales=239458.50, avg=None)
    view["comparison"] = "较上周同日"
    changed = verified_metrics(view)
    assert changed["rate"]["change"] == "较上周同日上升 13.52 个百分点。"
    assert changed["sales"]["change"] == "较上周同日持平。"
    assert changed["orders"]["change"] == "较上周同日增加 91 张销售单。"
    assert changed["avg"]["change"] == ""
    assert verified_metrics({"status": "unavailable"}) == {}
    assert qualitative("同比低14.46个百分点。", []) == ""
    stores = [{"store_id": 1}]
    assert qualitative("请核对门店 1。", stores) == "请核对门店 1。"
    assert not qualitative("请核对门店 11。", stores)
    stores.extend([{"store_id": 8}, {"store_id": 14}])
    assert qualitative("核查门店8、14、1的销售贡献。", stores)
    assert not qualitative("核查门店8、14、21的销售贡献。", stores)


def test_period_activity_separates_ideas_uploads_and_missing_values(app):
    from server.insight_worker import overview_facts, period_activity

    with app.app_context():
        end = rounded(MOMENT, 2)
        _, facts = overview_facts(end - timedelta(hours=2), end)
        facts["business"] = {"status": "unavailable"}
        assert "较前两小时" not in period_activity(facts)
        assert "销售单" not in period_activity(facts)
        facts["previous_media"].update(total=1, ideas=1)
        facts["business"] = {"period_orders": 0}
        text = period_activity(facts)
        assert "新增 0 张销售单" in text
        assert "素材减少 1 份，创意减少 1 条" in text


def test_observation_choices_follow_orders_and_average_independently():
    from server.erp_insights import observations, verified_metrics
    from server.insight_ai import notes_schema

    view = dict(
        current=dict(orders=119, paid=109, rate=91.6, sales=317059.50, avg=2664.37),
        previous=dict(orders=132, paid=130, rate=98.48, sales=527708.25, avg=3997.79),
        comparison="较上周同期",
        stores=[],
    )
    view["verified"] = verified_metrics(view)
    options = observations(view)
    assert "较上周同期，单量减少，单均金额减少。" in options["orders"]
    assert "119 单中有 109 单标为已收款，10 单未标记。" in options["rate"]
    schema = notes_schema(options)
    for name, field in schema["properties"].items():
        assert field["properties"]["summary"]["enum"] == options[name]
        assert not any("单量增加" in choice for choice in options[name])
    view["previous"]["orders"] = 108
    view["verified"] = verified_metrics(view)
    assert "较上周同期，单量增加，单均金额减少。" in observations(view)["orders"]


def test_unverified_store_reference_does_not_poison_valid_advice():
    from server.insight_ai import ServiceError, advice_from

    text = {"advice": "核查门店 8 的标记。", "alternative": "逐单核查未标记记录。"}
    assert advice_from(text, [{"store_id": 8}]) == text["advice"]
    assert advice_from(text, []) == text["alternative"]
    with pytest.raises(ServiceError, match="advice"):
        advice_from({**text, "alternative": "跟进同比少了 2 单的门店。"}, [])


def test_observation_boundaries_for_unknown_amounts_partial_stores_and_zero(app):
    from server.erp_insights import facts_for_board, observations

    with app.app_context():
        sales_fixture()
        inputs = facts_for_board(board(MOMENT.date(), 7, MOMENT))
        readings = observations(inputs)
        assert any("门店 1" in item for item in readings["orders"])
        inputs["stores"] = inputs["stores"][:1]
        assert not any("门店" in item for item in observations(inputs)["orders"])
        bucket(MOMENT.date(), 850, 1, None, 1)
        missing = observations(facts_for_board(board(MOMENT.date(), 7, MOMENT)))
        assert missing["sales"] == missing["avg"] == ["缺少计算这项指标所需的数据。"]
        run("DELETE FROM erp_buckets WHERE day=?", (MOMENT.date().isoformat(),))
        empty = observations(facts_for_board(board(MOMENT.date(), 7, MOMENT)))
        assert empty["rate"] == ["缺少计算这项指标所需的数据。"]
        assert "0 张销售单" in empty["orders"][0]


def test_closed_days_stay_whole_at_midnight_and_during_an_outage(app):
    from server.erp_insights import can_analyze

    with app.app_context():
        sales_fixture()
        midnight = rounded(MOMENT, 2).replace(hour=0)
        run("DELETE FROM erp_buckets WHERE day=?", (midnight.date().isoformat(),))
        run("UPDATE erp_state SET synced_at=?", (iso(midnight),))
        view = board(midnight.date(), 7, midnight)
        assert [p["orders"] for p in view["series"]] == [7, 6, 5, 4, 3, 2, 0]
        assert view["previous"]["orders"] == 0
        run("UPDATE erp_state SET error='interrupted'")
        assert can_analyze(board((midnight - DAY).date(), 7, MOMENT))
        assert not can_analyze(board(midnight.date(), 7, MOMENT))
        generate("business", midnight, MOMENT, replay=True)
        assert json.loads(one("SELECT facts FROM insight_reports")[0])["business"]["current"]["orders"] == 2
        assert not board(midnight.date(), 7, MOMENT, until=rounded(MOMENT, 2))["current"]
        assert candidate_forecasts(rounded(MOMENT, 2), MOMENT, replay=True) is None
        end = rounded(MOMENT, 2) - DAY
        candidates = candidate_forecasts(end, MOMENT, replay=True)
        assert [x[0] for x in candidates["inputs"]["weeks"][:4]] == [8, 15, 22, 29]


def test_two_hour_history_uses_prior_weeks_only(app):
    with app.app_context():
        sales_fixture()
        at = rounded(MOMENT, 2)
        candidates = candidate_forecasts(at, MOMENT)
        assert [x[0] for x in candidates["inputs"]["weeks"]] == [7, 14, 21, 28, 35, 42, 49, 56]
        assert candidates["calibration"][2] == 84
        assert all(x["at"] <= iso(at) for x in candidates["series"])
        state = one("SELECT * FROM erp_state")
        assert interval_count(at, state) is None
        assert interval_count(at - 7 * DAY, state) == 7
        assert candidate_forecasts(at - 2 * DAY, MOMENT) is None
        run("UPDATE erp_state SET error='sync error'")
        assert candidate_forecasts(at, MOMENT) is None


def test_new_forecast_requires_fresh_history_and_no_future_day_filter(app):
    with app.app_context():
        sales_fixture()
        end = rounded(MOMENT, 2)
        before = candidate_forecasts(end, MOMENT)
        # An invalid late posting prevents the daily breakdown from being shown,
        # but must not retroactively exclude this slot from the decision set.
        bucket(end.date(), -1, 1, 400, 1)
        generate("business", end, MOMENT, replay=True)
        facts = json.loads(one("SELECT facts FROM insight_reports")[0])
        assert facts["business"]["status"] == "unavailable"
        assert facts["forecast_candidates"]["inputs"] == before["inputs"]
        run("UPDATE forecast_history SET synced_at=?", (iso(end - DAY),))
        assert candidate_forecasts(end, MOMENT) is None
        run("DELETE FROM forecast_history")
        assert candidate_forecasts(end, MOMENT, replay=True) is None


def test_prediction_cache_is_reused_then_retained_on_read_failure(app):
    with app.app_context():
        sales_fixture()
        original = one("SELECT * FROM forecast_history")
        refresh(conn(), MOMENT, lambda: pytest.fail("already refreshed"))
        later = MOMENT + timedelta(hours=2)
        run("UPDATE erp_state SET synced_at=?", (iso(later),))

        def unavailable():
            raise ConnectionError()

        with pytest.raises(ConnectionError):
            refresh(conn(), later, unavailable)
        assert one("SELECT * FROM forecast_history") == original
        assert candidate_forecasts(rounded(later, 2), later) is None
        assert candidate_forecasts(rounded(MOMENT, 2), later, replay=True)


def test_hour_rollover_and_real_report_selection(app):
    cli = admin_client(app)
    with app.app_context():
        # 23:59 and 00:00 in Beijing belong to two separate days.
        for k, stamp in enumerate(("2026-12-25T15:59:59+00:00", "2026-12-25T16:00:00+00:00")):
            run(
                "INSERT INTO items(user_id,kind,title,created_at,file_key) VALUES(1,'image',?,?,?)",
                (f"内部素材{k}", stamp, f"test-{k}"),
            )
        init_db(Path(app.config["DATA"]))
        at = MOMENT.replace(hour=0, minute=0)
        assert work(MOMENT, at) == {"media": "unconfigured", "business": "unconfigured"}
        assert work(MOMENT, at) == {"media": "cached", "business": "cached"}
        work(MOMENT)
        assert one("SELECT COUNT(*) FROM insight_reports")[0] == 4
        assert one("PRAGMA foreign_key_check") is None
        assert "内部素材" not in json.dumps(
            [dict(r) for r in insights.query("SELECT facts,payload FROM insight_reports")],
            ensure_ascii=False,
        )
        with pytest.raises(ValueError):
            generate("business", at + timedelta(hours=1), MOMENT)
    yesterday = cli.get(BASE + "/media?date=2026-12-25&hour=23").get_json()
    assert yesterday["total"] == 1 and yesterday["participants"] == 0
    assert yesterday["latest_activity"] == {"date": "2026-12-26", "hour": 0}
    assert cli.get(BASE + "/media?date=2026-12-26&hour=day").get_json()["total"] == 1
    assert cli.get(BASE + "/media?date=2026-12-25&hour=22&span=2").get_json()["total"] == 1
    basic = cli.get(BASE + "/report").get_json()
    assert not basic["can_chat"] and len(basic["history"]) == 2
    older = basic["history"][1]
    assert older["retrospective"] and not older["ai"] and not older["forecast"]
    assert cli.get(BASE + "/report?id=" + str(older["id"])).get_json()["report"] == older
    assert (
        cli.post(
            BASE + "/chat", json={"report_id": older["id"], "question": "有多少成片？"}
        ).status_code
        == 503
    )
    with app.app_context():
        assert one("SELECT count(*) FROM insight_messages")[0] == 0


def test_private_conversations_are_scoped_even_for_admins(app):
    with app.app_context():
        work(MOMENT)
        rid = one("SELECT id FROM insight_reports WHERE kind='business'")[0]
        other_id = auth.add_user(
            "second",
            auth.generate_password_hash("other-test-pass"),
            "二号管理员",
            "",
            "admin",
            auth.new_code(),
        )
        run(
            "INSERT INTO insight_messages(report_id,user_id,role,content,created_at) VALUES(?,?,?,?,?)",
            (rid, other_id, "user", "限本人查看", iso(MOMENT)),
        )
    assert admin_client(app).get(BASE + "/report").get_json()["messages"] == []
    other = app.test_client()
    other.post("/fy/api/auth/login", json={"username": "second", "password": "other-test-pass"})
    assert other.get(BASE + "/report").get_json()["messages"][0]["content"] == "限本人查看"
    assert (
        redact_question("小李的 13800000000 和 mail@example.org", {42: "小李"})
        == "U42的 （已隐藏） 和 （已隐藏）"
    )
    assert with_names("U42上传 3 份", {42: "小李"}) == "小李上传 3 份"


def test_no_partial_replay_when_entry_time_is_unknown(app):
    with app.app_context():
        sales_fixture()
        today = MOMENT.date()
        bucket(today, -1, 1, 4000, 0)
        live = board(today, 7, MOMENT)
        assert live["current"]["orders"] == 4 and live["previous"] is None
        historical = board(today, 7, MOMENT, until=rounded(MOMENT, 2))
        assert historical["current"] is None
        assert "录入时刻不完整" in historical["message"]
        generate("business", rounded(MOMENT, 2), MOMENT)
        facts = json.loads(one("SELECT facts FROM insight_reports")[0])
        assert facts["business"] == {"status": "unavailable"}
        assert "forecast_candidates" not in facts


def test_first_order_after_a_quiet_week_does_not_change_earlier_report(app):
    with app.app_context():
        sales_fixture()
        day = MOMENT.date()
        run("DELETE FROM erp_buckets WHERE day>=?", ((day - 7 * DAY).isoformat(),))
        end = rounded(MOMENT).replace(hour=10)
        assert board(day, 7, MOMENT, until=end)["current"] is None
        bucket(day, 600, 2, 1000, 1)
        assert board(day, 7, MOMENT, until=end)["current"] is None
        assert board(day, 7, MOMENT, until=end + timedelta(hours=2))["current"]["orders"] == 2


def test_next_hour_fills_delayed_sales_only_once_without_changing_report_id(app):
    cli = admin_client(app)
    with app.app_context():
        sales_fixture()
        end = rounded(MOMENT, 2)
        bucket(end.date(), 959, 1, 2400, 0)
        run("UPDATE erp_state SET synced_at=?,error='offline'", (iso(end - timedelta(minutes=10)),))
        assert work(MOMENT, kind="business", retry=True)["business"] == "unconfigured"
        old = one("SELECT * FROM insight_reports")
        assert not json.loads(old["payload"])["erp_date"]
        assert "15:50" in json.loads(old["payload"])["erp_status"]
        prior = json.loads(old["facts"])
        assert prior["business_preview"]["current"]["orders"] == 3
        assert prior["business"] == {"status": "unavailable"}
        assert "forecast_candidates" not in prior
        assert "supplement" not in cli.get(BASE + "/report").get_json()["report"]
        path = BASE + "/erp?report=" + str(old["id"])
        assert cli.get(path).status_code == 404
        later = MOMENT + timedelta(hours=1)
        assert work(later, kind="business", retry=True)["business"] == "cached"
        assert one("SELECT generated_at FROM insight_reports")[0] == old["generated_at"]
        # The connection is down again, but a successful read covered this slot.
        run("UPDATE erp_state SET synced_at=?", (iso(end + timedelta(minutes=20)),))
        bucket(end.date(), end.hour * 60, 7, 1300, 1)
        # A read must work before the next worker run, including for immutable briefs.
        visible = cli.get(BASE + "/report?id=" + str(old["id"])).get_json()["report"]
        assert visible["supplement"]["period_orders"] == 1
        assert visible["supplement"]["orders"] == 4
        assert visible["erp_date"] == end.date().isoformat()
        detail = cli.get(path).get_json()
        assert detail["supplemented"] and not detail["revision"]
        assert detail["current"]["orders"] == 4 and detail["period_orders"] == 1
        assert insights.later_sales(old["end_at"])["current"] == detail["current"]
        context = insights.chat_context(old, [])
        assert context["sales_supplement"]["current"] == detail["current"]
        assert context["snapshot"]["business"] == {"status": "unavailable"}
        assert context["report"]["actual"] is None and "sales_revision" not in context
        assert dict(one("SELECT * FROM insight_reports")) == dict(old)
        assert work(later, kind="business", retry=True)["business"] == "unconfigured"
        new = one("SELECT * FROM insight_reports")
        assert new["id"] == old["id"] and new["retrospective"] and not new["ai"]
        facts = json.loads(new["facts"])
        assert facts["business"]["current"]["orders"] == 4
        assert facts["business"]["period_orders"] == 1 and "business_preview" not in facts
        assert "新增 1 张销售单" in json.loads(new["payload"])["media"]
        assert "supplement" not in cli.get(BASE + "/report").get_json()["report"]
        assert not cli.get(path).get_json()["supplemented"]
        assert work(later, kind="business", retry=True)["business"] == "cached"
        assert one("SELECT COUNT(*) FROM insight_reports")[0] == 1


def test_long_unused_database_shows_last_real_date_instead_of_zero(app):
    cli = admin_client(app)
    with app.app_context():
        sales_fixture()
        anchor = (MOMENT.date() - 80 * DAY).isoformat()
        run("DELETE FROM erp_buckets WHERE day>?", (anchor,))
    snapshot = cli.get(BASE + "/erp").get_json()
    assert snapshot["latest"] == anchor and snapshot["current"] is None
    assert snapshot["status"] == "quiet" and not snapshot["can_analyze"]
    assert cli.get(BASE + "/overview").get_json()["erp_status"] == "quiet"
    previous = cli.get(BASE + "/erp?date=" + anchor).get_json()
    assert previous["current"]["orders"] == 81 and previous["status"] == "live"


def test_archived_drilldown_and_replay_do_not_use_later_sales(app):
    cli = admin_client(app)
    with app.app_context():
        sales_fixture()
        end = rounded(MOMENT, 2) - DAY
        generate("business", end, MOMENT, replay=True)
        row = one("SELECT * FROM insight_reports")
        info = json.loads(row["facts"])
        assert info["business"]["current"]["orders"] == 1
        assert [v[0] for v in info["forecast_candidates"]["inputs"]["weeks"][:4]] == [8, 15, 22, 29]
        assert "actual" not in info["forecast_candidates"]
        bucket(end.date(), end.hour * 60 + 5, 123, 10000, 123)
    path = BASE + "/erp?report=" + str(row["id"])
    assert cli.get(path).get_json()["revision"] is None
    with app.app_context():
        bucket(end.date(), 793, 11, 3000, 0)
    page = cli.get(BASE + "/report").get_json()["report"]
    assert page["actual"] == 124 and page["forecast"] is None
    frozen = cli.get(path).get_json()
    assert frozen["status"] == "snapshot" and frozen["current"]["orders"] == 1
    assert frozen["revision"]["current"]["orders"] == 12
    assert frozen["revision"]["current"]["sales"] == 390
    assert frozen["revision"]["current"]["paid"] == 1
    assert not frozen["can_analyze"] and frozen["end"] == iso(end)
    with app.app_context():
        context = insights.chat_context(row, [])
        assert context["report"]["actual"] == page["actual"]
        assert context["sales_revision"] == frozen["revision"]
        assert context["snapshot"]["business"]["current"] == frozen["current"]
        assert "sales_supplement" not in context
        assert "actual" not in json.loads(one("SELECT payload FROM insight_reports")[0])
    updated = cli.get(BASE + "/erp?date=" + end.date().isoformat()).get_json()
    assert updated["current"]["orders"] == 136
    assert cli.get(BASE + "/erp?report=0").status_code == 400
    assert cli.get(BASE + "/erp?report=98765").status_code == 404


def test_revised_interval_agrees_across_both_briefs_and_their_followups(app):
    cli = admin_client(app)
    with app.app_context():
        sales_fixture()
        end = rounded(MOMENT, 2)
        bucket(end.date(), 855, 2, 1200, 1)
        for cutoff in [end - timedelta(hours=2), end]:
            generate("business", cutoff, MOMENT, replay=True)
        first, following = insights.query("SELECT * FROM insight_reports ORDER BY end_at")
        def report(row):
            return cli.get(BASE + "/report?id=" + str(row["id"])).get_json()["report"]

        assert report(first)["actual"] == 2 and "actual_revision" not in report(first)
        assert "period_revision" not in report(following)
        bucket(end.date(), 959, 4, 1800, 3)
        bucket(end.date(), 960, 10, 2300, 6)
        expected = {"original": 2, "orders": 6, "as_of": iso(MOMENT)}
        assert report(first)["actual"] == 6
        for row, key in [(first, "actual_revision"), (following, "period_revision")]:
            assert report(row)[key] == expected
            assert insights.chat_context(row, [])["report"][key] == expected
            assert dict(one("SELECT * FROM insight_reports WHERE id=?", (row["id"],))) == dict(row)
        assert report(following)["actual"] is None


def test_notes_match_all_dates_stores_and_period(app):
    from server.erp_insights import note_values

    with app.app_context():
        sales_fixture()
        day = MOMENT.date()
        current = board(day, 7, MOMENT)
        assert note_values(current) != note_values(board(day, 30, MOMENT))
        bucket(day - DAY, 900, 5, 2000, 5)
        assert note_values(current) != note_values(board(day, 7, MOMENT))
        newer = board(day, 7, MOMENT)
        run("UPDATE erp_buckets SET store=123 WHERE day=?", (day.isoformat(),))
        assert newer["current"] == board(day, 7, MOMENT)["current"]
        assert note_values(newer) != note_values(board(day, 7, MOMENT))


def test_store_names_stay_in_local_view(app):
    cli = admin_client(app)
    with app.app_context():
        sales_fixture()
        run("INSERT INTO erp_stores(store,name) VALUES(1,'内部门店名')")
        generate("business", rounded(MOMENT, 2), MOMENT)
        report = one("SELECT id,facts FROM insight_reports WHERE kind='business'")
        assert "内部门店名" not in report["facts"] and "门店 1" in report["facts"]
    for path in ("/erp", "/erp?report=" + str(report["id"])):
        page = cli.get(BASE + path).get_json()
        assert page["stores"][0]["label"] == "内部门店名 · 门店 1"


def test_daily_only_cache_keeps_its_actual_date_during_outage(app):
    cli = admin_client(app)
    last = MOMENT - DAY
    with app.app_context():
        run(
            "INSERT INTO erp_state(id,first_day,last_day,synced_at,error) VALUES(1,?,?,?,?)",
            ((last.date() - 7 * DAY).isoformat(), last.date().isoformat(), iso(last), "offline"),
        )
        for i in range(8):
            bucket(last.date() - i * DAY, -1, i + 1, 10000, 1, store=-1)
        assert interval_count(rounded(last - DAY, 2), one("SELECT * FROM erp_state")) is None
        assert candidate_forecasts(rounded(last - DAY, 2), MOMENT, replay=True) is None
    current = cli.get(BASE + "/erp?days=30").get_json()
    assert current["status"] == "stale" and "每日汇总" in current["message"]
    assert not current["can_analyze"] and current["previous"] is None
    assert current["date"] == last.date().isoformat() and not current["stores"]
    assert [d["orders"] for d in current["series"]] == [None] * 22 + list(range(8, 0, -1))
    explicit = cli.get(BASE + "/erp?date=" + MOMENT.date().isoformat()).get_json()
    assert explicit["current"] is None
