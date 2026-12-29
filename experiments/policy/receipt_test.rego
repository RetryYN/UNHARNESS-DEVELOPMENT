package receipt_test

import data.receipt

request := {
	"work": "w1", "epoch": 3, "owner": "codex-a", "head": "h1", "base": "b1", "tree": "t1",
	"decision": "d1", "grant": "g1",
}

current := object.union(request, {
	"decision_result": "pass", "grant_state": "active", "now": 100, "grant_expires": 200,
	"revision": 5, "last_seen_revision": 5, "received": false,
})

given(asked, answer) := {"request": object.union(request, asked), "current": object.union(current, answer)}

test_current_request_is_received if receipt.allow with input as given({}, {})

test_missing_input_is_never_received if {
	not receipt.allow with input as {}
	every key in object.keys(request) {
		not receipt.allow with input as {"request": object.remove(request, [key]), "current": current}
	}
	every key in object.keys(current) {
		not receipt.allow with input as {"request": request, "current": object.remove(current, [key])}
	}

	# The same empty value on both sides is not a match.
	every key in object.keys(request) {
		not receipt.allow with input as given({key: ""}, {key: ""})
		not receipt.allow with input as given({key: null}, {key: null})
	}
}

# A request of an earlier generation, also when only its number was rewritten.
test_old_generation_is_stopped if {
	not receipt.allow with input as given({"epoch": 2}, {})
	not receipt.allow with input as given({}, {"grant": "g2"})
}

# Valid when the work started, no longer valid just before it is received.
test_lapse_just_before_receipt_is_stopped if {
	receipt.allow with input as given({}, {"now": 199})
	not receipt.allow with input as given({}, {"now": 200})
	not receipt.allow with input as given({}, {"grant_state": "withdrawn"})
	not receipt.allow with input as given({}, {"decision_result": "reject"})
	not receipt.allow with input as given({}, {"decision": "d2"})
}

test_changed_target_is_stopped if {
	not receipt.allow with input as given({}, {"head": "h2"})
	not receipt.allow with input as given({}, {"base": "b2"})
	not receipt.allow with input as given({}, {"tree": "t2"})
}

# An older answer that arrives late must not bring a withdrawn grant back.
test_older_answer_is_stopped if {
	not receipt.allow with input as given({}, {"revision": 4})
	receipt.allow with input as given({}, {"revision": 6})
}

# The former owner answers after the work was given to somebody else.
test_late_result_after_reassignment_is_stopped if {
	moved := {"epoch": 4, "owner": "codex-b", "grant": "g2"}
	not receipt.allow with input as given({}, moved)
	receipt.allow with input as given(moved, moved)
}

test_second_receipt_is_stopped if not receipt.allow with input as given({}, {"received": true})
