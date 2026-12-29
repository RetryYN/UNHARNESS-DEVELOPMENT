"""Translate one completed tool response. The host supplies the route and receiver."""
import json


_OPERATIONS = {
    "dispatch": "Request one registered local check by its existing operation ID. Reuse that ID on retry.",
    "status": "Read the receipt of the existing operation ID without starting a check.",
}


def tools(provider):
    """Return the provider's tools array. No credentials or network are involved."""
    result = []
    for name, description in _OPERATIONS.items():
        schema = dict(type="object", properties={"operation": {"type": "string"}},
                      required=["operation"], additionalProperties=False)
        tool = dict(name=name, description=description)
        if provider == "openai":
            tool.update(type="function", strict=True, parameters=schema)
        elif provider == "anthropic":
            tool.update(input_schema=schema)
        elif provider == "gemini":
            tool.update(parametersJsonSchema=schema)
        else:
            raise ValueError("unsupported route")
        result.append(tool)
    return [{"functionDeclarations": result}] if provider == "gemini" else result


def _require(ok):
    if not ok:
        raise ValueError("expected one complete direct call with one operation ID")


def _unique(pairs):
    obj = dict(pairs)
    _require(len(obj) == len(pairs))
    return obj


def _objects(items):
    _require(isinstance(items, list) and all(isinstance(x, dict) for x in items))
    return items


def _single(items):
    _require(len(items) == 1)
    return items[0]


def _id(value):
    _require(isinstance(value, str) and value and value == value.strip() and value.isprintable())
    return value


def _block(items, kind, passive):
    rows = _objects(items)
    _require(all(row.get("type") in (kind, *passive) for row in rows))
    return _single([row for row in rows if row["type"] == kind])


def _parse(provider, response):
    if isinstance(response, (str, bytes)):
        response = json.loads(response, object_pairs_hook=_unique)
    _require(isinstance(response, dict) and response.get("error") is None
             and len(response.keys() & {"output", "content", "candidates"}) == 1)
    if provider == "openai":
        _require(response.get("status") == "completed" and not response.get("incomplete_details"))
        call = _block(response.get("output"), "function_call", ("reasoning", "message"))
        _require(call.keys() <= {"type", "id", "name", "arguments", "call_id", "status", "namespace"}
                 and call.get("status", "completed") == "completed" and call.get("namespace") is None
                 and isinstance(call.get("arguments"), str))
        args = json.loads(call["arguments"], object_pairs_hook=_unique)
        key = _id(call.get("call_id"))
    elif provider == "anthropic":
        _require(response.get("stop_reason") == "tool_use" and response.get("role", "assistant") == "assistant")
        call = _block(response.get("content"), "tool_use", ("text", "thinking", "redacted_thinking"))
        _require(call.keys() <= {"type", "id", "name", "input", "caller"}
                 and ("caller" not in call or call["caller"] == {"type": "direct"}))
        args, key = call.get("input"), _id(call.get("id"))
    elif provider == "gemini":
        candidate = _single(_objects(response.get("candidates")))
        content = candidate.get("content")
        _require(candidate.get("finishReason") == "STOP" and isinstance(content, dict)
                 and content.get("role") == "model")
        parts = _objects(content.get("parts"))
        _require(all(p.keys() <= {"text", "functionCall", "thought", "thoughtSignature"}
                     and ("functionCall" in p) != ("text" in p) for p in parts))
        part = _single([p for p in parts if "functionCall" in p])
        call = part["functionCall"]
        _require(not part.get("thought") and isinstance(call, dict) and call.keys() <= {"name", "id", "args"})
        args, key = call.get("args"), _id(call["id"]) if "id" in call else None
    else:
        raise ValueError("unsupported route")
    _require(call.get("name") in ("dispatch", "status") and isinstance(args, dict) and args.keys() == {"operation"})
    return call["name"], _id(args["operation"]), key


def handle(provider, response, receiver):
    """Return one input item, content block or part. Never transfer provider call IDs into the ledger."""
    name, operation, key = _parse(provider, response)
    result = receiver.dispatch(operation) if name == "dispatch" else receiver.status(operation)
    if provider == "openai":
        return {"type": "function_call_output", "call_id": key, "output": json.dumps(result)}
    if provider == "anthropic":
        return {"type": "tool_result", "tool_use_id": key, "content": json.dumps(result)}
    reply = {"name": name, "response": result}
    if key is not None:
        reply["id"] = key
    return {"functionResponse": reply}
