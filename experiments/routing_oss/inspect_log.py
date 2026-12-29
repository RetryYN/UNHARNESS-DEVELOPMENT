"""Read a narrow Inspect v2 JSON projection. An evaluation log alone is never a dispatch grant."""
from dataclasses import dataclass
from decimal import Decimal
from math import isfinite
from pathlib import Path
import sys

sys.path.insert(0, str(Path(__file__).resolve().parents[2] / "unharness"))
from benchmarks import Trial


def require(ok, reason):
    if not ok:
        raise ValueError(reason)


def number(value):
    return type(value) is int and value >= 0


@dataclass(frozen=True)
class Observation:
    case: str
    matched: bool
    sample_ms: int
    tokens: int

    def bind(self, *, independent_match, time_to_receipt_ms):
        """Host-supplied independent check and elapsed time, not the provider's self-evaluation."""
        require(type(independent_match) is bool and independent_match == self.matched, "check")
        require(number(time_to_receipt_ms) and time_to_receipt_ms >= self.sample_ms, "receipt")
        return Trial(self.case, independent_match, time_to_receipt_ms, self.tokens)


def project(log, *, run_id, task, model, output_model, cases):
    """One preselected run, one epoch, one model event per case. Reject partial or ambiguous records."""
    require(isinstance(log, dict) and log.get("version") == 2 and log.get("status") == "success", "run")
    require(all(isinstance(v, str) and v.strip() and v.lower() != "unknown"
                for v in (run_id, task, model, output_model)), "manifest")
    require(isinstance(cases, tuple) and cases and len(set(cases)) == len(cases)
            and all(isinstance(v, str) and v.strip() for v in cases), "manifest")
    try:
        spec, totals, rows = log["eval"], log["results"], log["samples"]
        require((spec["run_id"], spec["task"], spec["model"]) == (run_id, task, model), "identity")
        require(isinstance(rows, list) and len(rows) == len(cases) and
                all(number(totals[k]) and totals[k] == len(cases)
                    for k in ("completed_samples", "total_samples")), "coverage")
        seen, results = set(), {}
        for sample in rows:
            require(type(sample["id"]) in (str, int) and type(sample["epoch"]) is int
                    and sample["epoch"] == 1 and not sample.get("error") and not sample.get("error_retries"),
                    "attempt")
            case, uid = str(sample["id"]), sample["uuid"]
            require(case in cases and case not in results and isinstance(uid, str) and uid and uid not in seen,
                    "duplicate")
            seen.add(uid)
            seconds = sample.get("total_time")
            require(type(seconds) in (int, float) and isfinite(seconds) and seconds >= 0, "time")
            duration_ms = int((Decimal(str(seconds)) * 1000).to_integral_value(rounding="ROUND_CEILING"))
            events = [e for e in sample["events"] if e["event"] == "model"]
            require(len(events) == 1 and events[0]["model"] == model and not events[0].get("error")
                    and sample["output"]["model"] == events[0]["output"]["model"] == output_model, "model")
            require(set(sample["model_usage"]) == {model}, "extra-model")
            usage = sample["model_usage"][model]
            tokens = usage["total_tokens"]
            require(number(tokens) and events[0]["output"]["usage"]["total_tokens"] == tokens
                    and sample["output"]["usage"]["total_tokens"] == tokens, "consumption")
            match = sample["scores"]["match"]["value"]
            require(match in ("C", "I"), "score")
            results[case] = Observation(case, match == "C", duration_ms, tokens)
        return tuple(results[c] for c in cases)
    except (AttributeError, KeyError, TypeError, OverflowError, IndexError):
        raise ValueError("incomplete") from None
