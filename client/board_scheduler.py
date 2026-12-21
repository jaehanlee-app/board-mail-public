#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""KST 예약 편지를 한 번 처리한다 (launchd StartInterval 60)."""
import argparse
import datetime as dt
import json
import os
import re
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import board_common as bc

MINUTE = dt.timedelta(minutes=1)


def parse_field(field, low, high):
    result = set()
    for part in field.split(","):
        match = re.fullmatch(r"(\*|[0-9]+(?:-[0-9]+)?)(?:/([0-9]+))?", part)
        if not match:
            raise ValueError("cron 필드 문법 오류")
        base, step = match.groups()
        stride = int(step) if step else 1
        if base == "*":
            start, end = low, high
        elif "-" in base:
            start, end = map(int, base.split("-"))
        else:
            start = int(base)
            end = high if step else start
        if not low <= start <= end <= high or stride < 1:
            raise ValueError("cron 필드 범위 또는 간격 오류")
        result.update(range(start, end + 1, stride))
    return result


class Cron:
    def __init__(self, expression):
        fields = expression.split()
        if len(fields) != 5:
            raise ValueError("cron은 숫자로 된 5필드여야 한다 (별칭 미지원)")
        self.minutes, self.hours, self.days, self.months, self.weekdays = [
            parse_field(f, lo, hi) for f, (lo, hi) in zip(
                fields, [(0, 59), (0, 23), (1, 31), (1, 12), (0, 7)])
        ]
        if 7 in self.weekdays:
            self.weekdays.add(0)
            self.weekdays.remove(7)
        self.day_wild = fields[2].startswith("*")
        self.weekday_wild = fields[4].startswith("*")

    def matches_day(self, day):
        dom = day.day in self.days
        dow = (day.weekday() + 1) % 7 in self.weekdays
        if day.month not in self.months:
            return False
        return (dom and dow) if self.day_wild or self.weekday_wild else (dom or dow)

    def occurrences(self, after, end):
        """(after, end] 구간의 예약 시각을 오름차순으로 생성."""
        day = after.date()
        while day <= end.date():
            if self.matches_day(day):
                for hour in sorted(self.hours):
                    for minute in sorted(self.minutes):
                        instant = dt.datetime.combine(day, dt.time(hour, minute), bc.KST)
                        if after < instant <= end:
                            yield instant
            if day == end.date():
                break
            day += dt.timedelta(days=1)

    def next_times(self, after, count=3):
        # Gregorian calendar repeats every 400 years, including weekdays.
        end = after + dt.timedelta(days=146097)
        result = []
        for instant in self.occurrences(after, end):
            result.append(instant)
            if len(result) == count:
                break
        return result


def parse_time(value):
    instant = dt.datetime.fromisoformat(value.replace("Z", "+00:00"))
    if instant.tzinfo is None:
        instant = instant.replace(tzinfo=bc.KST)
    return instant.astimezone(bc.KST)


def stamp(instant):
    return instant.isoformat(timespec="minutes")


def log(now, message, dry=False):
    prefix = "(시험) " if dry else ""
    print(f"{prefix}{now:%y%m%d %H:%M:%S} {message}", flush=True)


def validate(job):
    if not isinstance(job, dict):
        raise ValueError("작업은 JSON 객체여야 한다")
    name = job.get("name")
    if not isinstance(name, str) or not re.fullmatch(r"[A-Za-z0-9_.-]{1,182}", name):
        raise ValueError("name은 영문·숫자·_.- (1~182자)")
    for key in ("cron", "from", "subject", "body"):
        if not isinstance(job.get(key), str) or not job[key].strip():
            raise ValueError(f"{key} 문자열 필요")
    for key in ("to", "cc"):
        values = job.get(key, [])
        if (not isinstance(values, list) or (key == "to" and not values)
                or any(not isinstance(v, str) or not v.strip() or "\n" in v or "\r" in v for v in values)):
            raise ValueError(f"{key} 주소 목록 오류")
    for key in ("impact", "for_program"):
        if not isinstance(job.get(key, ""), str):
            raise ValueError(f"{key} 문자열 필요")
    catchup = job.get("max_catchup_minutes", 180)
    if type(catchup) is not int or catchup < 0:
        raise ValueError("max_catchup_minutes는 0 이상의 정수")
    if type(job.get("enabled", True)) is not bool:
        raise ValueError("enabled는 참/거짓")
    return Cron(job["cron"])


def letter_for(job, instant):
    values = {"date": instant.strftime("%Y-%m-%d"), "yymmdd": instant.strftime("%y%m%d"),
              "time": instant.strftime("%H:%M"), "weekday": "월화수목금토일"[instant.weekday()],
              "name": job["name"]}

    def render(template):
        return re.sub(r"\{([^{}]+)\}", lambda m: values.get(m[1], m[0]), template)

    return {
        "id": f"{instant:%y%m%d-%H%M}_sched_{job['name']}",
        "from": job["from"], "to": job["to"], "cc": job.get("cc", []),
        "subject": render(job["subject"]),
        "body_md": f"> 예약 편지(자동) — {job['name']} · {values['date']} {values['time']} KST\n\n"
                   + render(job["body"]),
        "impact": job.get("impact", ""), "for_program": job.get("for_program", ""),
    }


def run_jobs(jobs, state, path, now, dry=False, listing=False):
    minute = now.replace(second=0, microsecond=0)
    result = 0
    names = set()
    for index, job in enumerate(jobs, 1):
        try:
            cron = validate(job)
            name = job["name"]
            if name in names:
                raise ValueError("중복 name")
            names.add(name)
        except ValueError as exc:
            log(now, f"⚠ 작업 #{index}: {exc}", dry)
            result = 2
            continue
        if listing:
            times = ", ".join(stamp(t) for t in cron.next_times(now)) or "예약 없음"
            print(f"{name}: {times}" + ("" if job.get("enabled", True) else " (비활성)"))
            continue
        if not job.get("enabled", True):
            continue

        def checkpoint(instant):
            state[name] = {"last_fired": stamp(instant)}
            if not dry:
                bc.save_json(path, state)

        # 첫 실행은 현재 분부터. 첫 발송 실패에도 같은 분을 다시 찾을 수 있게 기준을 저장한다.
        if name not in state:
            checkpoint(minute - MINUTE)
        after = parse_time(state[name]["last_fired"])
        cutoff = dt.timedelta(minutes=job.get("max_catchup_minutes", 180))
        for instant in cron.occurrences(after, minute):
            target = ", ".join(job["to"])
            if minute - instant > cutoff:
                log(now, f"⏹ 놓침 {name} {stamp(instant)}", dry)
            elif dry:
                log(now, f"✉ 보냄 {name} → {target}", True)
            else:
                token = bc.token_for(job["from"])
                if not token:
                    log(now, f"⚠ 토큰 없음 {name}")
                    result = 2
                    break
                try:
                    response = bc.Client(token=token).post(letter_for(job, instant))
                except bc.Unreachable:
                    log(now, f"⚠ 서버 불통 {name}")
                    result = max(result, 1)
                    break
                except bc.ApiError as exc:
                    # 응답 본문에는 비밀값이 포함될 수 있어 상태 코드만 기록.
                    log(now, f"⚠ 서버 거절 {name} HTTP {exc.status}")
                    if not 400 <= exc.status < 500:
                        result = max(result, 1)
                        break
                    result = 2
                else:
                    duplicate = " (중복 무시)" if response.get("duplicate") else ""
                    log(now, f"✉ 보냄 {name} → {target}{duplicate}")
            checkpoint(instant)
    return result


def main(argv=None):
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--config", required=True)
    ap.add_argument("--once", action="store_true", help="한 번 실행 (기본)")
    ap.add_argument("--now", help="시험용 ISO 시각")
    ap.add_argument("--dry-run", action="store_true")
    ap.add_argument("--list", action="store_true")
    a = ap.parse_args(argv)
    bc.utf8_stdio()
    now = dt.datetime.now(bc.KST)
    try:
        if a.now:
            now = parse_time(a.now)
        with open(a.config, encoding="utf-8") as fh:
            config = json.load(fh)
        if not isinstance(config, dict) or not isinstance(config.get("jobs"), list):
            raise ValueError("jobs 목록 필요")
    except (OSError, ValueError):
        log(now, "⚠ 설정 파일 또는 시각 오류", a.dry_run)
        return 2
    directory = os.path.join(bc.config_dir(), "state")
    path = os.path.join(directory, "scheduler.json")
    if a.list:
        return run_jobs(config["jobs"], {}, path, now, listing=True)

    def run():
        try:
            with open(path, encoding="utf-8") as fh:
                state = json.load(fh)
        except FileNotFoundError:
            state = {}
        return run_jobs(config["jobs"], state, path, now, dry=a.dry_run)

    try:
        if a.dry_run:
            return run()
        import fcntl
        os.makedirs(directory, exist_ok=True)
        with open(os.path.join(directory, "scheduler.lock"), "a") as lock:
            try:
                fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
            except BlockingIOError:
                return 0
            return run()
    except (OSError, ValueError, TypeError, KeyError):
        log(now, "⚠ 상태 파일 또는 예약 처리 오류", a.dry_run)
        return 2


if __name__ == "__main__":
    sys.exit(main())
