"""Replay one independent, past-only forecast per issue time. No writes to the portal."""

import argparse
import csv
import gzip
import hashlib
import json
import os
import time
from collections import Counter
from concurrent.futures import ThreadPoolExecutor
from datetime import date, timedelta
from functools import cache
from pathlib import Path
from statistics import mean

from . import forecast as fc


def load_rows(path):
    with gzip.open(path, "rt") as stream:
        return json.load(stream)


def key_for(data):
    payload = json.dumps([fc.MODEL, fc.TASK, fc.SCHEMA, data], sort_keys=True, ensure_ascii=False)
    return hashlib.sha256(payload.encode()).hexdigest()


def times(start, days, hours):
    for i in range(days):
        for h in hours:
            yield fc.slot_id(start + timedelta(days=i), h // 2)


def inputs_for(rows, slots):
    """Introduce entire posting batches only after their own two-hour bucket has ended."""
    history = fc.Timeline([])
    center_at = cache(history.center)
    pending = sorted((ready, day, slot, n) for day, slot, ready, n in rows if ready is not None)
    pos = 0
    for cutoff in slots:
        while pos < len(pending) and pending[pos][0] < cutoff:
            ready, day, slot, n = pending[pos]
            history.add(day, slot, ready, n)
            pos += 1
        data = history.inputs(cutoff)
        calibration = history.calibration(cutoff, center_at) if data else None
        yield cutoff, data, calibration


def answers(path):
    if not path.exists():
        return {}
    with path.open() as log:
        return {r["t"]: r for r in map(json.loads, log)}


def request_one(item):
    cutoff, data = item
    for attempt in range(3):
        try:
            choice, ref = fc.ask(data)
            if not ref:
                raise fc.ai.ServiceError("no_reference")
            return {"t": cutoff, "key": key_for(data), "model": fc.MODEL, **choice}
        except fc.ai.ServiceError as error:
            if str(error) not in ("connection", "incomplete", "http_429", "http_500", "http_502", "http_503", "http_504") or attempt == 2:
                return {"t": cutoff, "error": str(error)}
            time.sleep(3 * (attempt + 1))


def collect(items, path, workers):
    """Reuse only the same issue time, input, prompt, schema and model."""
    cached = answers(path)
    missing = [(t, data) for t, data in items if cached.get(t, {}).get("key") != key_for(data)]
    print(f"eligible={len(items)} new={len(missing)} model={fc.MODEL}", flush=True)
    if not missing:
        return
    if not fc.ai.configured():
        raise SystemExit("请在服务器配置模型密钥。")
    failures = 0
    with path.open("a") as log, ThreadPoolExecutor(max_workers=workers) as pool:
        for start in range(0, len(missing), 8 * workers):
            batch = missing[start:start + 8 * workers]
            for item in pool.map(request_one, batch):
                if "error" in item:
                    failures += 1
                    print("unavailable", item["t"], item["error"], flush=True)
                else:
                    print(json.dumps(item, separators=(",", ":")), file=log, flush=True)
            print(f"finished={start + len(batch)} failed={failures}", flush=True)
            if failures >= workers:
                break
    if failures:
        raise SystemExit("存在未完成的时点，检查原因后可按原命令续跑。")


def result_rows(prepared, cached, rows):
    """Only score after all forecast inputs, calibrations and API answers are frozen."""
    totals, incomplete = Counter(), set()
    for day, slot, _, n in rows:
        if slot < 0:
            incomplete.add(day)
        else:
            totals[fc.slot_id(date.fromisoformat(day), slot)] += n
    for t, data, calibration in prepared:
        days, slot = divmod(t, fc.DAY)
        day = (fc.EPOCH + timedelta(days=days)).isoformat()
        actual = None if day in incomplete else totals[t]
        record = dict(day=day, hour=slot * 2, actual=actual, eligible=bool(data))
        if data:
            entry = cached.get(t)
            if not entry or entry["key"] != key_for(data) or not calibration:
                raise ValueError(f"{day} {slot * 2} 时缺少匹配的历史输入或正式回应")
            forecast = fc.calibrated(calibration, entry["estimate"])
            record.update(
                band=entry["band"], estimate=entry["estimate"], base=round(calibration[0]),
                n=calibration[2], key=entry["key"],
            )
            for name, n in [("four", 4), ("eight", 8), ("old", 4 if entry["band"] == "recent" else 8)]:
                values = [v[0] for v in data["weeks"][:n]]
                low, high = min(values), max(values)
                record[name + "_low"] = low
                record[name + "_high"] = high
                record[name + "_point"] = (low + high) / 2
            for name in ("point", "low", "high"):
                record["new_" + name] = forecast[name]
        yield record


def metrics(records, method):
    cases = [r for r in records if r["eligible"] and r["actual"] is not None]
    if not cases:
        return {"n": 0}
    errors, widths, distances = [], [], []
    total = 0
    for row in cases:
        low, high, point = (row[method + "_" + k] for k in ("low", "high", "point"))
        actual = row["actual"]
        total += actual
        errors.append(abs(point - actual))
        widths.append(high - low)
        distances.append(max(low - actual, actual - high, 0))
    n = len(cases)
    return dict(
        n=n, hits=distances.count(0), coverage=distances.count(0) / n,
        width=mean(widths), score=mean(widths) + 10 * mean(distances),
        mae=mean(errors), wape=sum(errors) / total if total else None,
        within_five=sum(error <= 5 for error in errors) / n,
    )


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("snapshot", type=Path)
    parser.add_argument("cache", type=Path)
    parser.add_argument("--start", type=date.fromisoformat, required=True)
    parser.add_argument("--days", type=int, default=90)
    parser.add_argument("--daytime", action="store_true")
    parser.add_argument("--workers", choices=range(1, 7), type=int, default=3)
    parser.add_argument("--call-api", action="store_true", help="每个符合条件的时点独立调用正式接口，产生费用")
    parser.add_argument("--csv", type=Path, help="仅本地保存逐时段结果，须已有完整的正式模型记录")
    args = parser.parse_args()
    os.umask(0o077)
    if args.days < 1:
        parser.error("回测天数必须为正整数")
    files = [args.snapshot, args.cache] + ([args.csv] if args.csv else [])
    if len({p.resolve() for p in files}) != len(files):
        parser.error("快照、模型记录和结果表须使用不同的文件")
    rows = load_rows(args.snapshot)
    if not rows:
        parser.error("请提供非空快照")
    first = min(r[0] for r in rows)
    last = max(r[0] for r in rows)
    if first > (args.start - timedelta(days=fc.LOOKBACK)).isoformat() or last < (args.start + timedelta(days=args.days - 1)).isoformat():
        parser.error("快照须包含预测窗口及此前至少 146 天的记录")
    hours = range(8, 22, 2) if args.daytime else range(0, 24, 2)
    slots = list(times(args.start, args.days, hours))
    prepared = list(inputs_for(rows, slots))
    items = [(t, x) for t, x, calibration in prepared if x and calibration]
    if args.call_api:
        collect(items, args.cache, args.workers)
    else:
        print(f"slots={len(slots)} eligible={len(items)} no requests sent")
    if args.csv:
        records = list(result_rows(prepared, answers(args.cache), rows))
        columns = list(dict.fromkeys(key for record in records for key in record))
        with args.csv.open("w", newline="", encoding="utf-8-sig") as output:
            writer = csv.DictWriter(output, fieldnames=columns)
            writer.writeheader()
            writer.writerows(records)
        for group, sample in (
            ("daytime", [r for r in records if 8 <= r["hour"] < 22]),
            ("all", records),
        ):
            for name in ("four", "eight", "old", "new"):
                print(group, name, metrics(sample, name))


if __name__ == "__main__":
    main()
