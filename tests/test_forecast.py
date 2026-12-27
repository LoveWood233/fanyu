from datetime import date, timedelta

from server.backtest_forecast import inputs_for, metrics
from server.forecast import DAY, Timeline, calibrated, slot_id


def test_prefix_is_unchanged_by_later_receipts_and_invalid_late_days():
    day = date(2026, 9, 30)
    t = slot_id(day, 7)
    prior = []
    for lag in range(1, 155):
        earlier = (day - timedelta(days=lag)).isoformat()
        prior.extend([
            [earlier, 4, t - lag * DAY - 1, 12],
            [earlier, 7, t - lag * DAY + 1, 20 + lag % 5],
        ])
    prior.append([day.isoformat(), 4, t - 1, 12])
    later = [
        [day.isoformat(), 7, t, 4000],  # exactly at issue time
        [day.isoformat(), 4, t, 500],   # earlier receipt, later accounting
        [day.isoformat(), 5, None, 123],
        [(day - timedelta(days=7)).isoformat(), 7, t + 2, 99],
        [(day - timedelta(days=14)).isoformat(), -1, t + 4, 1],
    ]
    before, after = Timeline(prior), Timeline(prior + later)
    assert after.inputs(t) == before.inputs(t)
    assert after.calibration(t) == before.calibration(t)
    assert list(inputs_for(prior + later, [t])) == [(t, before.inputs(t), before.calibration(t))]
    assert before.elapsed(t) == 12 and after.elapsed(t + 1) == 4512
    assert after.count(t, t + 1) == 4000
    assert after.count(t - 7 * DAY, t + 3) == before.count(t - 7 * DAY, t) + 99


def test_recompute_previous_centers_at_their_original_maturity():
    day = date(2026, 10, 21)
    t = slot_id(day, 7)
    rows = []
    for i in range(1, 155):
        prior = (day - timedelta(days=i)).isoformat()
        rows += [[prior, 4, t - DAY*i - 1, 11], [prior, 7, t - DAY*i, 20]]
        # These 100 orders were not known when the 14:00 report was built.
        rows.append([prior, 5, t - DAY*i + 1, 100])
    rows.append([day.isoformat(), 4, t - 1, 11])
    hist = Timeline(rows)
    assert hist.inputs(t)["weeks"] == [[20, 11]] * 8
    assert hist.calibration(t) == (20, 0, 84)
    assert calibrated(hist.calibration(t), 999)["point"] == 20


def test_interval_score_penalizes_both_misses_and_width():
    rows = [
        dict(eligible=True, actual=5, new_low=5, new_high=9, new_point=7),
        dict(eligible=True, actual=11, new_low=5, new_high=9, new_point=7),
        dict(eligible=True, actual=None),
        dict(eligible=False, actual=12),
    ]
    scored = metrics(rows, "new")
    assert (scored["coverage"], scored["mae"], scored["width"], scored["score"]) == (0.5, 3, 4, 14)
