# Trial rules for the moment before a result is received.
# `request` is what the worker carries, `current` is what the issuers answer at that moment.
package receipt

default allow := false

bound := ["work", "epoch", "owner", "head", "base", "tree", "decision", "grant"]

allow if {
	every key in bound {
		present(input.request[key])
		input.request[key] == input.current[key]
	}
	input.current.decision_result == "pass"
	input.current.grant_state == "active"
	is_number(input.current.now)
	is_number(input.current.grant_expires)
	input.current.now < input.current.grant_expires

	# The answer itself may be an older record that arrived late.
	is_number(input.current.revision)
	is_number(input.current.last_seen_revision)
	input.current.revision >= input.current.last_seen_revision
	input.current.received == false
}

present(value) if not value in {null, ""}
