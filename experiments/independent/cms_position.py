"""Place masked synthetic rows by position. A placement is separate from a name match."""


def ordered(records):
    """Declarations of one file in the order of the spec reporter: a parent is printed after its children."""
    rows = []

    def emit(prefix):
        for item in records:
            names = tuple(item["names"])
            if names[:-1] == prefix:
                if any(tuple(r["names"])[:-1] == names for r in records):
                    emit(names)
                rows.append((item["path"], item["line"], names))

    emit(())
    return rows


def place(declared, observed):
    """Return the only possible places of masked rows, or raise when any other row is out of place."""
    if len(declared) != len(observed):
        raise ValueError("row counts differ")
    gaps = [(i, want, got) for i, (want, got) in enumerate(zip(declared, observed)) if want[2] != got[0]]
    if any("***" not in got[0][-1] for _, _, got in gaps):
        raise ValueError("an unmasked row is out of place")
    if any(b[0] == a[0] + 1 for a, b in zip(gaps, gaps[1:])):
        raise ValueError("neighbouring masked rows cannot be told apart")
    return [dict(position=i, path=want[0], line=want[1], state=got[1]) for i, want, got in gaps]
