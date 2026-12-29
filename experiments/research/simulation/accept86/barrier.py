"""Process pending explicit retries before each withdrawal or end of second."""
from collections import defaultdict
from copy import deepcopy


def reschedule(case):
    """Return a copy with retries deferred only within their withdrawal interval."""
    result = deepcopy(case)
    messages = result["messages"]
    indices = defaultdict(list)

    def flush(slots):
        notices, retries = [], []
        for i in slots:
            message = messages[i]
            if message[1] == "R":
                retries.append(message)
            else:
                notices.append(message)
        for i, message in zip(slots, notices + retries):
            messages[i] = message
        slots.clear()

    for i, (second, event) in enumerate(messages):
        if event == "V":
            flush(indices[second])
        else:
            indices[second].append(i)
    for slots in indices.values():
        flush(slots)
    return result
