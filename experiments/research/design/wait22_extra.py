"""Hold the target jobs fixed when changing the visible queue."""
from wait22 import EPOCH, DAY, Job, features, load, panels, read_data, scores, train_model, valid


def jobs():
    ids = [rid for rid, _ in load("extra-index")]
    rows = load("extra-jobs")
    if [rid for rid, _ in rows] != ids or len(set(ids)) != len(ids):
        raise ValueError("run list")
    records = []
    for rid, group in rows:
        for name, created, start, end, status in group:
            if not created or created - EPOCH < DAY*51:
                raise ValueError("before cutoff")
            records.append(Job(rid, 1, name, created - EPOCH, start-created if start else None,
                               end-EPOCH if end else None, status))
    return records


def assess(history, targets, model):
    states = features(history)
    rows = [(states[j.created], j.wait) for j in targets if valid(j)]
    return dict(n=len(rows), visible=sum(s.queued > 0 for (s, _, _), _ in rows),
                middle=scores([(max(3, s.middle), w) for (s, _, _), w in rows]),
                history=scores([(model("job", x), w) for (_, _, x), w in rows]))


def report():
    a, b = panels()
    full = jobs()
    model = train_model(a)
    past = {j.run for group in read_data()[0].values() for j in group}
    old = {j.run for j in b}
    shared = [j for j in full if j.run in old]
    fresh = [j for j in full if j.run not in past]
    if not set(j for j in shared if valid(j)).issubset(set(b)):
        raise ValueError("inconsistent previously recorded job")
    return dict(shared_runs=len({j.run for j in shared}), other_runs=len({j.run for j in fresh}),
                narrow=assess(shared, shared, model), wide=assess(full, shared, model),
                other=assess(full, fresh, model))
