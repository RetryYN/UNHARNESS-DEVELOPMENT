"""Synthetic candidate. Pure rules for wording, disk space, weekly windows and batches."""
from datetime import timedelta
import re

LIMIT = re.compile(r"(?:[0-9０-９]+|[一二三四五六七八九十百]+)件(?:まで|を(?:限度|上限))|承認待ち|上限を")
DENIED = re.compile(r"(?:し|さ|足さ|設け)ない")
DECIDED = re.compile(r"(?:^|\s)決定 \d{4}-\d{2}-\d{2}(?:\s|$)")


def judge(line):
    """Find a limit whose source is not recorded. A quoted or denied limit is not a new rule."""
    plain = re.sub(r"「[^」]*」", "", line)
    if not LIMIT.search(line):
        return "none"
    if not LIMIT.search(plain):
        return "quoted"
    if DENIED.search(plain):
        return "denied"
    return "recorded" if DECIDED.search(plain) else "needs_source"


def disk_reason(free, reserved, needed, floor=30):
    left = free - reserved - needed
    return None if left >= floor else f"left {left} below {floor}"


def week_start(now, weekday=2, hour=11):
    start = (now - timedelta(days=(now.weekday() - weekday) % 7)).replace(hour=hour, minute=0, second=0, microsecond=0)
    return start if start <= now else start - timedelta(days=7)


def plan_chunks(names, sizes, limit=2000):
    """Keep the order stable. An unknown or oversized item is handled alone."""
    chunks, current, used = [], [], 0
    for name in sorted(names):
        size = sizes.get(name)
        alone = size is None or size > limit
        if current and (alone or used + size > limit):
            chunks.append(current)
            current, used = [], 0
        if alone:
            chunks.append([name])
        else:
            current.append(name)
            used += size
    return chunks + [current] if current else chunks
