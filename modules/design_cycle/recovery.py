"""Optional, synthetic recovery contention comparison.

The 2021 AWS US-EAST-1 event and 2025 Google Cloud Service Control outage
motivate testing bursts on recovery, not the numerical workload. Unlike a
real sender we know the exact loss at each isolated source. Offer only that
volume once more, in 1 MB units. These are not UI actions or delivery receipts.
"""
from flow import simulate


def replay(model, event, lost, span):
    """One wave at restoration, or divide each source's wave over span ticks."""
    end, seconds = event["end"], model["seconds"]
    if not 0 <= span <= seconds - end:
        raise ValueError("retry wave must fit inside observation window")
    traffic = {}
    for source, period in model["sources"].items():
        ticks = [period[t % len(period)] for t in range(seconds)]
        # Consecutive differences of cumulative quotas preserve the exact budget.
        for i in range(span):
            n = lost[source]
            ticks[end+i] += (i+1)*n//span - i*n//span
        traffic[source] = ticks
    return simulate({**model, "sources": traffic}, event)


def compare(model, event):
    start, end = event["start"], event["end"]
    if not 0 < start < end < model["seconds"]:
        raise ValueError("need a healthy prefix, shared outage and recovery")
    base = simulate(model, event)
    prefix = simulate({**model, "seconds": end}, event)
    prior = base["timeline"][start-1]
    if (set(base["isolated"]) != set(model["sources"]) or prior["pending"]
            or prior["dropped"] or prefix["delivered"] != prior["delivered"]):
        raise ValueError("loss attribution requires complete isolation from empty queues")
    lost = {k: int(prefix["queues"][k]["dropped"]) for k in model["sources"]}
    if sum(lost.values()) != prefix["dropped"]:
        raise ValueError("expected integral MB lost at isolated senders only")
    cases = {}
    for name, span in (("control", 0), ("immediate", 1), ("spread", end-start)):
        run = replay(model, event, lost, span)
        budget = sum(lost.values()) if span else 0
        if run["total"] != base["total"] + budget or run["timeline"][:end] != prefix["timeline"]:
            raise ValueError("unfair comparison: changed input budget or pre-recovery history")
        post = run["timeline"][end:]
        if any(row["state"] != "restored" for row in post):
            raise ValueError("route restoration not observed")
        # Count through the first empty tick after the last nonempty one,
        # never earlier than the last scheduled injection. Do not extrapolate past the observation window.
        clear = max([1, span] + [i+2 for i, row in enumerate(post) if row["pending"]])
        cases[name] = {
            "wave_s": span, "retried_mb": budget,
            "post_dropped_mb": run["dropped"] - prefix["dropped"],
            "post_delivered_mb": run["delivered"] - prefix["delivered"],
            "peak_post_pending_mb": max(row["pending"] for row in post),
            "final_pending_mb": run["pending"],
            "clear_after_s": clear if clear <= len(post) else None,
        }
    return {"loss_by_sender_mb": lost, "pending_at_restore_mb": prefix["pending"], "cases": cases}
