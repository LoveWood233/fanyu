"""Two-hour order forecasts. All offsets are Beijing time, in half-open two-hour slots."""

from bisect import bisect_left
from collections import defaultdict
from datetime import date, timedelta
from math import ceil, sqrt
from statistics import median

from . import insight_ai as ai

MODEL = "gpt-6.2-sol"
EPOCH = date(2000, 1, 1)
DAY = 12
WEEK = 7 * DAY
LOOKBACK = 146  # 90 days of calibration plus each historical center's eight weeks.


def slot_id(day, slot):
    return (day - EPOCH).days * DAY + slot


class Timeline:
    """Index postings by order interval. A receipt in slot T is invisible at its start."""

    def __init__(self, rows):
        self.posted = defaultdict(list)
        self.incomplete = {}
        for day, slot, ready, count in rows:
            if ready is not None:
                self.add(day, slot, ready, count)
        for events in self.posted.values():
            events.sort()

    def add(self, day, slot, ready, count):
        start = slot_id(date.fromisoformat(day), 0)
        if slot < 0:
            self.incomplete[start] = min(ready, self.incomplete.get(start, ready))
            return
        if ready < start + slot:
            raise ValueError("确认时间不能早于录入时间")
        self.posted[start + slot].extend([ready] * count)

    def count(self, slot, cutoff):
        if slot >= cutoff:
            raise ValueError("预测只能读取已结束的时段")
        start = slot - slot % DAY
        if self.incomplete.get(start, cutoff) < cutoff:
            return None
        return bisect_left(self.posted.get(slot, ()), cutoff)

    def pace(self, cutoff):
        """Compare prior days at the same local clock time and posting maturity."""
        start = cutoff - cutoff % DAY + 4
        if cutoff <= start:
            return None
        values = [self.count(t, cutoff) for t in range(start, cutoff)]
        return None if None in values else sum(values)

    def elapsed(self, cutoff):
        start = cutoff - cutoff % DAY
        return sum(bisect_left(self.posted.get(t, ()), cutoff) for t in range(start, cutoff))

    def center(self, cutoff):
        """Match weekday/weekend, comparing progress at equal posting maturity."""
        day = EPOCH + timedelta(days=cutoff // DAY)
        weekend = day.weekday() >= 5
        values, progress = [], []
        for days in range(2, 57):
            if ((day.weekday() - days) % 7 >= 5) != weekend:
                continue
            previous = cutoff - days * DAY
            units = self.count(previous, cutoff)
            if units is not None:
                values.append(units)
                progress.append(self.elapsed(previous))
        if len(values) < 8:
            return None
        ratio = (self.elapsed(cutoff) + 25) / (median(progress) + 25)
        return median(values) * min(1.35, max(0.65, sqrt(ratio)))

    def calibration(self, cutoff, center_at=None):
        """Use only residuals of predictions made at their own historical cutoffs."""
        center_at = center_at or self.center
        center = center_at(cutoff)
        if center is None:
            return None
        errors = []
        for back in range(7, 91):
            previous = cutoff - back * DAY
            observed = self.count(previous, cutoff)
            predicted = center_at(previous)
            if observed is not None and predicted is not None:
                errors.append(abs(observed - predicted) / (predicted + 1) ** 0.75)
        if len(errors) < 28:
            return None
        scale = sorted(errors)[ceil(0.8 * (len(errors) + 1)) - 1]
        return center, scale, len(errors)

    def inputs(self, cutoff):
        days, slot = divmod(cutoff, DAY)
        current = EPOCH + timedelta(days=days)
        weekly = []
        for offset in range(1, 9):
            t = cutoff - offset * WEEK
            value = self.count(t, cutoff)
            if value is not None:
                weekly.append([value, self.pace(t)])
        if len(weekly) < 4 or not any(row[0] for row in weekly):
            return None
        return {
            "weekday": current.isoweekday(),
            "hour": slot * 2,
            "weeks": weekly,
            "pace": self.pace(cutoff),
            "previous_days": [self.count(cutoff - n * DAY, cutoff) for n in range(1, 8)],
        }


TASK = """预测从 hour 整点开始、未来两小时新增的销售单数。weekday 为周一至周日 1 至 7。
weeks 按由近到远列出同星期同时段的两列数据：[该时段已确认的单数, 该日早八点至该时刻当时已确认单数]。
pace 是今天早八点至当前已确认单量，previous_days 为过去七天相同时段的单量，从近到远。null 表示未知，0 是零单。
先为原规则选择更合适的区间 band：recent 取最近四次的最小和最大值，history 取所有可用周的最小和最大值。
另给一个独立的非负整数 estimate，预测实际单量的中位数。参考星期规律、近期趋势、同时点进度，避免追随极值。"""
SCHEMA = ai.obj(
    band={"type": "string", "enum": ["recent", "history"]},
    estimate={"type": "integer", "minimum": 0},
)


def ask(inputs):
    return ai.request_model(
        TASK, inputs, SCHEMA, tokens=768, model=MODEL,
        instructions="仅依据提供的历史单量和时间信息预测。每次为独立预测，不使用外部信息。",
    )


def calibrated(calibration, estimate):
    """Blend the two centers, bounding the model's move by one historical radius."""
    center, scale, size = calibration
    limit = scale * (center + 1) ** 0.75
    point = center + 0.5 * max(-limit, min(limit, estimate - center))
    radius = scale * (point + 1) ** 0.75
    return {
        "low": max(0, round(point - radius)),
        "point": round(point),
        "high": round(point + radius),
        "calibration_count": size,
    }
