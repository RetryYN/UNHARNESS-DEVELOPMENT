"""Observe one scoped AG system notification. No sender, external calls or GUI controls."""
from dataclasses import dataclass

from gui_delivery import digest
from gui_notify import ag_check_text
from gui_wake import IncompleteAppend


@dataclass(frozen=True)
class Display:
    # Only the host which pinned the visible conversation supplies this observation.
    binding: str
    response: str
    visible_matches: int
    after_checkpoint: bool


def completed_turn(row, model):
    """A control acknowledgment must come from the selected model without actions."""
    return (isinstance(model, str) and model.startswith("gemini-")
            and row.get("type") == "PLANNER_RESPONSE" and row.get("source") == "MODEL"
            and row.get("model") == model and row.get("status") == "DONE"
            and not row.get("tool_calls"))


def verified_exchange(transcript, branch, challenge, model, note, response):
    """Check the system event and the immediately following completed model turn."""
    head = branch.last(transcript, branch.cursor)
    step = head.get("step_index")
    if type(step) is not int or step < 0 or not completed_turn(head, model):
        raise ValueError("missing completed AG turn")
    observed = []
    matches = 0
    for row in branch.appended(transcript, branch.cursor):
        index = row.get("step_index")
        if type(index) is not int or index != step + 1:
            raise ValueError("divergent AG history")
        step = index
        text = row.get("content")
        if isinstance(text, str) and challenge in text:
            matches += 1
        if len(observed) < 2:
            observed.append(row)
    if not observed:
        raise IncompleteAppend("no AG notification yet")
    incoming = observed[0]
    if (incoming.get("type") != "SYSTEM_MESSAGE" or incoming.get("source") != "SYSTEM"
            or incoming.get("status") != "DONE" or not isinstance(incoming.get("content"), str)
            or incoming["content"].count(note) != 1 or incoming["content"].count(challenge) != 1
            or response in incoming["content"]):
        raise ValueError("unexpected AG notification")
    if len(observed) == 1:
        raise IncompleteAppend("no AG reply yet")
    answer = observed[1]
    if (matches != 2 or not completed_turn(answer, model) or not isinstance(answer.get("content"), str)
            or answer["content"].strip() != response):
        raise ValueError("unexpected AG turn or acknowledgment")
    return head, incoming, answer


def observe(transcript, branch, challenge, model, *, binding, display=None):
    """Separate the response on the expected branch from visibility in the expected pane."""
    note = ag_check_text(challenge)
    response = "ACK UH-" + challenge
    head, incoming, answer = verified_exchange(transcript, branch, challenge, model, note, response)
    visible = (isinstance(display, Display) and bool(binding) and display.binding == binding
               and display.response == digest(response) and type(display.visible_matches) is int
               and display.visible_matches == 1 and display.after_checkpoint is True)
    return {"checkpoint": head["step_index"], "system": incoming["step_index"],
            "ack": answer["step_index"], "model": model, "visible": visible}
