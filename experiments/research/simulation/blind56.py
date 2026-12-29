"""Batch-size trials with independent reference outputs and no automatic timing."""
import sqlite3


def _validate(width):
    if type(width) is not int or not 1 <= width <= 128:
        raise ValueError("expected a batch width between 1 and 128")


def _read_pages(n):
    """Read an ordered stream of readings by primary-key range."""
    rows = [(i, (i * 103 + 17) % 997, "station-%02d" % (i % 23))
            for i in range(n)]
    db = sqlite3.connect(":memory:")
    try:
        with db:
            db.execute("CREATE TABLE readings (seq INTEGER PRIMARY KEY, value INTEGER, site TEXT)")
            db.executemany("INSERT INTO readings VALUES (?, ?, ?)", rows)
        db.execute("PRAGMA query_only = ON")
    except Exception:
        db.close()
        raise
    query = "SELECT seq, value, site FROM readings WHERE seq >= ? AND seq < ? ORDER BY seq"

    def run(width):
        _validate(width)
        result = []
        for start in range(0, n, width):
            result.extend(db.execute(query, (start, start + width)))
        return result

    return run, rows, db.close


def _local_stream(n):
    """Chunk fixed-size records in memory. This does not measure socket costs."""
    payload = b"".join(i.to_bytes(8, "big") + b"reading\n" for i in range(n))

    def run(width):
        _validate(width)
        step = width * 16
        result = bytearray()
        for start in range(0, len(payload), step):
            result.extend(payload[start:start + step])
        return bytes(result)

    return run, payload, lambda: None


def make(s, n):
    """Return reusable run(width), the expected output, and close()."""
    if type(n) is not int or n < 1:
        raise ValueError("expected a positive record count")
    if s == "I":
        return _read_pages(n)
    if s == "J":
        return _local_stream(n)
    raise ValueError("unknown trial")
