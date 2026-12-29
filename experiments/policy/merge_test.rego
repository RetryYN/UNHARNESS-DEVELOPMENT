package merge_test

import data.merge

run := {
	"record": 0, "os": "Windows", "clean": true, "exit": 0, "affected": false, "at": 100, "ended": 110,
	"tree": "planned", "own_tree": true, "planned": true, "trial": false, "together": null,
	"declared": ["T.one", "T.two"], "names_known": true,
	"selected": ["T.one", "T.two"], "events": [["T.one", "pass"], ["T.two", "pass"]],
}

suite := {
	"path": "experiments/a/test_a.py", "document": false, "systems": [],
	"removed": [], "deleted": false, "hosted_fetched": true, "covered": false,
	"workflow_known": true, "hosted": [], "local": [run], "unread": [],
}

passed := {
	"integer_pr": true, "said": "words", "head": "h", "base": "b", "source": "s", "family": "gemini", "result": "pass", "verified": true, "same_head": true, "moved": false, "at": 100,
	"findings": [], "removals": [],
}

at(row, time) := object.union(row, {"at": time})

ran(row, start, end) := object.union(row, {"at": start, "ended": end})

# Each record has its own number, in the order of delivery.
in_turn(rows) := [object.union(row, {"record": n}) | some n, row in rows]

red_run := object.union(run, {"exit": 1, "events": [["T.one", "fail"], ["T.two", "pass"]]})

skipping := object.union(run, {"events": [["T.one", "skip"], ["T.two", "pass"]]})

unread := {
	"own_tree": false, "trial": false, "commit_known": false, "commit_own_tree": false, "other_tree": false,
	"legible": true, "names_this": false, "names_any": false, "record": 1, "together": null,
}

good := {
	"draft": false, "merged": false, "conflicts": false, "planned_conflicts": false, "stale_leads": [], "waits_for_parent": false,
	"suites": [suite], "together": [], "verdicts": [passed], "writers": {"complete": true, "families": ["openai"]},
	"github": {"fetched": true, "reviews": [], "open_threads": 0},
}

hosted := {
	"run": 1, "attempt": 1, "integers": true, "record": 0, "same_head": true, "os": "Linux", "conclusion": "success",
	"base_known": true, "affected": false, "tests": 2, "skipped": 0,
}

on_ci := object.union(suite, {"covered": true, "hosted": [hosted], "local": []})

changed(value) := object.union(good, value)

with_suite(value) := changed({"suites": [object.union(suite, value)]})

with_ci(value) := changed({"suites": [object.union(on_ci, {"hosted": [object.union(hosted, value)]})]})

with_run(value) := with_suite({"local": [object.union(run, value)]})

rules(given) := {row.rule | some row in merge.deny with input as given}

# Exactly these rules stop the case, so another rule cannot hide a broken one.
stopped(given, names) if {
	not merge.allow with input as given
	rules(given) == names
}

allowed(given) if {
	merge.allow with input as given
	rules(given) == set()
}

test_normal_case_is_allowed if allowed(good)

test_hosted_success_is_allowed if allowed(with_ci({}))

test_missing_input_is_never_allowed if {
	not merge.allow with input as {}
	every key in object.keys(good) {
		not merge.allow with input as object.remove(good, [key])
	}
	every key in object.keys(suite) {
		not merge.allow with input as changed({"suites": [object.remove(suite, [key])]})
	}
	every key in object.keys(run) {
		not merge.allow with input as with_suite({"local": [object.remove(run, [key])]})
	}
	every key in object.keys(passed) {
		not merge.allow with input as changed({"verdicts": [object.remove(passed, [key])]})
	}
	every key in object.keys(hosted) {
		not merge.allow with input as changed({"suites": [object.union(on_ci, {"hosted": [object.remove(hosted, [key])]})]})
	}
}

test_draft_and_conflicts_stop if {
	stopped(changed({"draft": true}), {"draft"})
	stopped(changed({"conflicts": true}), {"conflict"})
	stopped(changed({"planned_conflicts": true}), {"planned_conflict"})
	stopped(changed({"stale_leads": [7]}), {"stale_lead"})
	stopped(changed({"waits_for_parent": true}), {"waits_for_parent"})
}

test_skipped_test_is_not_a_pass if {
	stopped(with_run({"events": [["T.one", "pass"], ["T.two", "skip"]]}), {"test_unproved"})
	stopped(with_ci({"skipped": 1}), {"test_unproved"})
	stopped(with_ci({"conclusion": "skipped"}), {"test_unproved"})
	stopped(with_ci({"tests": 0}), {"test_unproved"})
}

test_local_pass_does_not_replace_a_missing_ci_run if {
	stopped(changed({"suites": [object.union(on_ci, {"hosted": [], "local": [run]})]}), {"test_unproved"})
	stopped(with_ci({"same_head": false}), {"test_unproved"})
	stopped(with_ci({"base_known": false}), {"test_unproved"})
	stopped(with_ci({"affected": true}), {"test_unproved"})
}

test_no_records_or_no_tests_are_unproved if {
	stopped(with_suite({"local": []}), {"test_unproved"})
	stopped(
		with_run({"declared": [], "selected": [], "events": []}),
		{"test_failed", "test_unproved"},
	)
	stopped(with_run({"clean": false}), {"test_unproved"})
	stopped(with_run({"affected": true}), {"test_unproved"})
}

test_lost_test_id_stops if {
	stopped(with_run({"selected": ["T.one"], "events": [["T.one", "pass"]]}), {"test_failed", "test_unproved"})
	stopped(changed({"suites": [object.union(on_ci, {"removed": ["T.old"]})]}), {"test_unproved"})
	allowed(changed({
		"suites": [object.union(on_ci, {"removed": ["T.old"]})],
		"verdicts": [object.union(passed, {"removals": ["experiments/a/test_a.py::T.old"]})],
	}))
}

test_failure_is_not_hidden_by_ci_or_order if {
	failed := object.union(run, {"exit": 1, "events": [["T.one", "fail"], ["T.two", "pass"]]})
	stopped(changed({"suites": [object.union(on_ci, {"local": [failed]})]}), {"test_failed"})
	linux := object.union(run, {"os": "Linux", "events": [["T.one", "skip"], ["T.two", "pass"]]})
	stopped(with_suite({"local": in_turn([run, linux])}), {"test_unproved"})
	stopped(with_suite({"local": in_turn([linux, run])}), {"test_unproved"})
	stopped(with_suite({"local": [failed]}), {"test_failed", "test_unproved"})
}

# The same records in both orders of delivery give the same answer.
test_time_of_issue_decides_and_not_delivery if {
	every rows in [[red_run, ran(run, 111, 120)], [ran(run, 111, 120), red_run]] {
		allowed(with_suite({"local": in_turn(rows)}))
	}

	# Earlier, overlapping, touching, without a start, without an end, and with an end before the start.
	every times in [[50, 60], [100, 110], [105, 120], [110, 120], [null, 120], [111, null], [120, 111]] {
		late := ran(run, times[0], times[1])
		every rows in [[red_run, late], [late, red_run]] {
			stopped(with_suite({"local": in_turn(rows)}), {"test_failed", "test_unproved"})
		}
	}
	reject := object.union(passed, {"result": "reject"})
	every rows in [[reject, at(passed, 200)], [at(passed, 200), reject]] {
		allowed(changed({"verdicts": rows}))
	}
	every rows in [[at(reject, 200), passed], [passed, at(reject, 200)]] {
		stopped(changed({"verdicts": rows}), {"rejected", "no_independent_pass"})
	}
	every late in [passed, at(passed, null)] {
		every rows in [[reject, late], [late, reject]] {
			stopped(changed({"verdicts": rows}), {"rejected", "order_unknown", "no_independent_pass"})
		}
	}
	red := object.union(hosted, {"run": 2, "conclusion": "failure"})
	every rows in [[hosted, red], [red, hosted]] {
		stopped(changed({"suites": [object.union(on_ci, {"hosted": rows})]}), {"test_unproved"})
	}
	split := object.union(hosted, {"conclusion": "failure"})
	stopped(changed({"suites": [object.union(on_ci, {"hosted": [hosted, split]})]}), {"test_unproved"})
}

test_skip_does_not_replace_a_failure if {
	stopped(with_suite({"local": in_turn([red_run, ran(skipping, 120, 130)])}), {"test_failed", "test_unproved"})
	allowed(with_suite({"local": in_turn([red_run, ran(skipping, 120, 130), ran(run, 140, 150)])}))
}

test_each_tested_tree_answers_for_itself if {
	alone := {"tree": "alone", "planned": false}
	stopped(
		with_suite({"local": in_turn([object.union(red_run, alone), ran(run, 200, 210)])}),
		{"test_failed", "test_unproved"},
	)
	allowed(with_suite({"local": in_turn([object.union(red_run, alone), ran(object.union(run, alone), 200, 210), run])}))
}

# After the base moved, only the present planned merge on the same system can settle an old result.
test_result_from_before_the_base_moved if {
	every old in [
		{"tree": "alone", "planned": false, "affected": true},
		{"tree": "older", "planned": false, "own_tree": false, "trial": true},
	] {
		every bad in [red_run, skipping] {
			before := object.union(bad, old)
			allowed(with_suite({"local": in_turn([before, ran(run, 200, 210)])}))
			not merge.allow with input as with_suite({"local": in_turn([before, ran(run, 105, 210)])})
			other := object.union(before, {"os": "Linux"})
			not merge.allow with input as with_suite({"local": in_turn([other, ran(run, 200, 210)])})
		}
		stopped(with_suite({"local": [object.union(run, old)]}), {"test_unproved"})
	}
	foreign := {"tree": "foreign", "planned": false, "own_tree": false}
	allowed(with_suite({"local": in_turn([object.union(red_run, foreign), run])}))
}

windows := object.union(on_ci, {"systems": ["Windows"], "local": [run]})

on_windows(value) := changed({"suites": [object.union(windows, {"hosted": [object.union(hosted, value)]})]})

test_another_system_does_not_excuse_the_hosted_check if {
	allowed(on_windows({}))
	allowed(on_windows({"skipped": 1}))
	every value in [{"affected": true}, {"base_known": false}, {"tests": 0}, {"conclusion": "failure"}] {
		stopped(on_windows(value), {"test_unproved"})
	}
	linux := object.union(skipping, {"os": "Linux"})
	stopped(changed({"suites": [object.union(windows, {"local": in_turn([run, linux])})]}), {"test_unproved"})
	allowed(changed({"suites": [object.union(windows, {"local": in_turn([run, object.union(linux, {"os": "Darwin"})])})]}))
}

test_unreadable_run_holds_what_it_can_belong_to if {
	every value in [
		{"own_tree": true}, {"trial": true}, {"commit_known": true, "commit_own_tree": true}, {"legible": false},
		{"legible": false, "names_this": true, "names_any": true}, {"other_tree": true, "names_this": true},
	] {
		stopped(with_suite({"unread": [object.union(unread, value)]}), {"run_unreadable"})
	}
	every value in [
		{}, {"commit_known": true, "legible": false}, {"legible": false, "names_any": true},
		{"other_tree": true, "legible": false},
	] {
		allowed(with_suite({"unread": [object.union(unread, value)]}))
	}
	every key in object.keys(unread) {
		not merge.allow with input as with_suite({"unread": [object.remove(unread, [key])]})
	}
}

test_unreadable_decision_holds if {
	every key in ["family", "head", "base", "source"] {
		every blank in [" ", "\u001c", "\u0085", "\u3000"] {
			"input_incomplete" in rules(changed({"verdicts": [passed, object.union(passed, {key: blank})]}))
		}
	}
}

test_review_of_an_old_version_does_not_count if {
	stopped(changed({"verdicts": [object.union(passed, {"same_head": false})]}), {"no_independent_pass"})
	stopped(changed({"verdicts": [object.union(passed, {"moved": true})]}), {"no_independent_pass"})
	stopped(changed({"verdicts": [object.union(passed, {"verified": false})]}), {"no_independent_pass"})
}

test_contributor_cannot_approve if {
	stopped(changed({"verdicts": [object.union(passed, {"family": "openai"})]}), {"no_independent_pass"})
	stopped(changed({"writers": {"complete": false, "families": ["openai"]}}), {"contributors_unknown", "no_independent_pass"})
	stopped(changed({"writers": {"complete": true, "families": []}}), {"contributors_unknown", "no_independent_pass"})
}

test_withdrawn_pass_stops_until_a_new_pass if {
	withdrawn := object.union(passed, {"result": "withdrawn"})
	stopped(changed({"verdicts": [at(withdrawn, 200), passed]}), {"no_independent_pass"})
	allowed(changed({"verdicts": [at(passed, 300), at(withdrawn, 200), passed]}))
}

test_objection_is_closed_only_by_its_own_family if {
	other := object.union(passed, {"family": "anthropic"})
	reject := object.union(passed, {"result": "reject", "same_head": false, "at": 50})
	stopped(changed({"verdicts": [reject, other]}), {"rejected"})
	allowed(changed({"verdicts": [reject, passed]}))
	finding := object.union(passed, {"findings": [{"severity": "Medium", "state": "open"}]})
	stopped(changed({"verdicts": [finding]}), {"open_finding"})
	allowed(changed({"verdicts": [object.union(passed, {"findings": [{"severity": "Low", "state": "open"}]})]}))
}

test_github_state_counts if {
	stopped(changed({"github": {"open_threads": 1}}), {"github_open_threads"})
	asked := {"author": "a", "state": "CHANGES_REQUESTED", "same_head": false, "at": 100}
	approved := {"author": "a", "state": "APPROVED", "same_head": true, "at": 200}
	stopped(changed({"github": {"reviews": [asked]}}), {"github_objection"})
	allowed(changed({"github": {"reviews": [approved, asked]}}))
	every other in [{"author": "b"}, {"same_head": false}, {"at": 50}, {"at": null}, {"state": "DISMISSED"}] {
		stopped(changed({"github": {"reviews": [asked, object.union(approved, other)]}}), {"github_objection"})
	}
	nobody := [object.union(row, {"author": null}) | some row in [asked, approved]]
	stopped(changed({"github": {"reviews": nobody}}), {"github_objection"})
	not merge.allow with input as object.union(object.remove(good, ["github"]), {"github": {"fetched": false}})
}

# Contributed, like the next two, by the review that found the defects in an earlier version.
test_number_that_is_not_an_integer_is_not_read if {
	"input_incomplete" in rules(changed({"verdicts": [passed, object.union(passed, {"integer_pr": false})]}))
	"input_incomplete" in rules(with_ci({"integers": false}))
	allowed(changed({"suites": [object.union(on_ci, {"hosted": [
		hosted,
		object.union(hosted, {"integers": false, "same_head": false, "run": "x"}),
	]})]}))
}

test_records_of_one_attempt_that_differ_elsewhere_prove_nothing if {
	other := object.union(hosted, {"record": 1})
	stopped(changed({"suites": [object.union(on_ci, {"hosted": [hosted, other]})]}), {"test_unproved"})
	allowed(changed({"suites": [object.union(on_ci, {"hosted": [hosted, hosted]})]}))
}

test_decisions_that_differ_only_in_wording_have_no_order if {
	stopped(
		changed({"verdicts": [passed, object.union(passed, {"said": "other words"})]}),
		{"order_unknown", "no_independent_pass"},
	)
	allowed(changed({"verdicts": [passed, passed]}))
}

# The workflow runs on Linux, so a record of another system is not a success, whichever system is required.
test_hosted_success_counts_only_on_linux if {
	every os in ["Windows", "linux", " Linux ", "unknown"] {
		stopped(with_ci({"os": os}), {"test_unproved"})
		stopped(on_windows({"os": os}), {"test_unproved"})
		skipped := object.union(skipping, {"os": "Linux"})
		stopped(
			changed({"suites": [object.union(on_ci, {"hosted": [object.union(hosted, {"os": os})], "local": [skipped]})]}),
			{"test_unproved"},
		)
	}
}

# null means that the record does not state a number that can be read.
test_hosted_counts_are_whole_numbers if {
	every value in [
		{"tests": null}, {"skipped": null}, {"tests": -1}, {"skipped": -1}, {"tests": 1.5}, {"tests": 1, "skipped": 0.5},
		{"tests": 0}, {"tests": null, "skipped": 1},
	] {
		stopped(with_ci(value), {"test_unproved"})
		stopped(on_windows(value), {"test_unproved"})
	}
	every value in ["1", true, [], {}] {
		"input_incomplete" in rules(with_ci({"tests": value}))
		"input_incomplete" in rules(with_ci({"skipped": value}))
	}

	# All of them skipped: not a pass, but it still leaves the result to another required system.
	stopped(with_ci({"tests": 0, "skipped": 2}), {"test_unproved"})
	allowed(on_windows({"tests": 0, "skipped": 2}))

	# The document check states no numbers, and an older attempt decides nothing.
	uncounted := object.union(hosted, {"tests": null, "skipped": null})
	allowed(changed({"suites": [object.union(on_ci, {"document": true, "hosted": [uncounted]})]}))
	allowed(changed({"suites": [object.union(on_ci, {"hosted": [
		object.union(uncounted, {"run": 0, "record": 1}),
		hosted,
	]})]}))
}

test_hosted_record_without_a_readable_version_holds if {
	other := object.union(hosted, {"record": 1, "same_head": null})
	"input_incomplete" in rules(changed({"suites": [object.union(on_ci, {"hosted": [hosted, other]})]}))
}

test_broken_github_record_holds if {
	comment := {"author": "a", "state": "COMMENTED", "same_head": false, "at": 100}
	every value in [{}, {"author": null}, {"state": "PENDING"}, {"state": "DISMISSED"}, {"at": null}] {
		allowed(changed({"github": {"reviews": [object.union(comment, value)]}}))
	}
	every key in object.keys(comment) {
		stopped(changed({"github": {"reviews": [object.remove(comment, [key])]}}), {"input_incomplete"})
	}
	every value in [
		{"author": ""}, {"author": " "}, {"author": 1}, {"state": "approved"}, {"state": ""}, {"state": null},
		{"same_head": null},
	] {
		stopped(changed({"github": {"reviews": [object.union(comment, value)]}}), {"input_incomplete"})
	}
	every value in [{"reviews": null}, {"open_threads": null}] {
		"input_incomplete" in rules(changed({"github": value}))
	}
}

test_unreadable_list_of_required_systems_holds if {
	every value in [null, "Windows", [null], [""], [["Linux"]]] {
		"input_incomplete" in rules(with_suite({"systems": value}))
	}
}

accepting(name, value) := changed({
	"suites": [object.union(suite, value)],
	"verdicts": [object.union(passed, {"removals": [name]})],
})

without_old(row, name) := accepting(name, {"removed": ["T.old"], "local": [object.union(run, row)]})

ran_old(state) := {
	"declared": ["T.old", "T.one", "T.two"], "selected": ["T.old", "T.one", "T.two"],
	"events": [["T.old", state], ["T.one", "pass"], ["T.two", "pass"]],
}

# An earlier version of the baseline ignored a removed test altogether. Now a decision excuses only that it did not run.
test_accepted_removal_excuses_only_a_test_that_did_not_run if {
	full := "experiments/a/test_a.py::T.old"
	declared := {"declared": ["T.old", "T.one", "T.two"]}
	allowed(without_old(declared, full))
	every name in ["T.old", "experiments/b/test_b.py::T.old", "experiments/a/test_a.py"] {
		stopped(without_old(declared, name), {"test_failed", "test_unproved"})
	}
	allowed(without_old(ran_old("pass"), full))
	stopped(without_old(ran_old("fail"), full), {"test_failed", "test_unproved"})
	stopped(without_old(ran_old("skip"), full), {"test_unproved"})
}

test_removed_file_is_named_by_its_path if {
	gone := {"removed": ["experiments/a/test_a.py"], "deleted": true, "local": []}
	allowed(accepting("experiments/a/test_a.py", gone))
	stopped(accepting("experiments/a/test_a.py::experiments/a/test_a.py", gone), {"test_unproved"})
}

result := {
	"record": 2, "tree": "both", "os": "Windows", "clean": true, "exit": 0, "at": 100, "ended": 110,
	"selected": ["M.one", "M.two"], "events": [["M.one", "pass"], ["M.two", "pass"]],
}

red_result := object.union(result, {"exit": 1, "events": [["M.one", "fail"], ["M.two", "pass"]]})

part_result := object.union(result, {"selected": ["M.one"], "events": [["M.one", "pass"]]})

skip_result := object.union(result, {"events": [["M.one", "skip"], ["M.two", "pass"]]})

mix := {
	"suite": "experiments/b/test_b.py", "document": false, "unreadable": false, "rebuilt": true, "reached": true,
	"last": true, "os": "Windows", "record": null, "then": ["M.one", "M.two"], "now": ["M.one", "M.two"],
	"runs": [red_result], "again": [],
}

broken_mix := object.union(mix, {
	"unreadable": true, "suite": null, "os": null, "record": 2, "then": [], "now": [], "runs": [],
})

with_mix(value) := changed({"together": [object.union(mix, value)]})

test_failure_together_holds_the_last_one_that_reaches_it if {
	stopped(with_mix({}), {"fails_together"})
	allowed(with_mix({"last": false}))
	allowed(with_mix({"last": false, "reached": false}))

	# Without the content, each of them waits, unless none can reach the test.
	stopped(with_mix({"rebuilt": false, "last": false}), {"fails_together"})
	allowed(with_mix({"rebuilt": false, "last": false, "reached": false}))
	allowed(with_mix({"runs": [result]}))
	every state in [{"events": []}, {"selected": [], "events": []}] {
		stopped(with_mix({"runs": [object.union(result, state)]}), {"fails_together"})
	}
	stopped(with_mix({"document": true, "then": [], "now": []}), {"fails_together"})
	allowed(with_mix({"document": true, "then": [], "now": [], "runs": [object.union(result, {"events": []})]}))
}

test_failure_together_ends_with_a_later_pass_of_every_test if {
	allowed(with_mix({"runs": [red_result, ran(result, 120, 130)]}))
	allowed(with_mix({"again": [ran(result, 120, 130)]}))
	every again in [
		ran(result, 105, 130), ran(result, null, 130), ran(result, 130, 120), ran(part_result, 120, 130),
		ran(skip_result, 120, 130), ran(red_result, 120, 130),
		object.union(ran(result, 120, 130), {"os": "Linux"}), object.union(ran(result, 120, 130), {"clean": false}),
	] {
		stopped(with_mix({"again": [again]}), {"fails_together"})
	}
	stopped(with_mix({"runs": [red_result, ran(part_result, 120, 130)]}), {"fails_together"})
	stopped(with_mix({"runs": [red_result, ran(skip_result, 120, 130)]}), {"fails_together"})

	# The older content declared a test that the present plan no longer has.
	allowed(with_mix({"now": ["M.one"], "again": [ran(part_result, 120, 130)]}))

	# A test that only the runner knew has to pass again.
	stopped(with_mix({"then": ["M.one"], "now": ["M.one"], "again": [ran(part_result, 120, 130)]}), {"fails_together"})
	allowed(with_mix({"then": ["M.one"], "now": ["M.one"], "again": [ran(result, 120, 130)]}))
}

test_skip_together_holds_nothing if {
	allowed(with_mix({"runs": [skip_result]}))
	allowed(with_mix({"runs": [part_result, ran(skip_result, 120, 130)]}))
	allowed(with_mix({"runs": [red_result, ran(result, 120, 130), ran(skip_result, 140, 150)]}))
}

test_unreadable_run_together_is_not_ended_by_a_pass if {
	stopped(changed({"together": [broken_mix]}), {"fails_together"})
	allowed(changed({"together": [object.union(broken_mix, {"last": false})]}))
	named := object.union(broken_mix, {"suite": "experiments/b/test_b.py", "again": [ran(result, 120, 130)]})
	stopped(changed({"together": [named]}), {"fails_together"})
	stopped(changed({"together": [object.union(named, {"runs": [ran(result, 120, 130)]})]}), {"fails_together"})
}

listed(row) := {key: row[key] | some key in object.keys(result)}

with_both(value, row) := beside_mix(
	object.union(mix, object.union(
		{"suite": suite.path, "then": run.declared, "now": run.declared, "runs": [listed(row)]},
		value,
	)),
	{"local": [run, row]},
)

# The run also names this pull request as a parent, so it is listed with its own results too.
test_result_together_does_not_count_twice if {
	mine := {"record": 2, "tree": "both", "own_tree": false, "planned": false, "trial": true, "together": 0}
	red := object.union(red_run, mine)
	allowed(with_both({"last": false}, red))
	stopped(with_both({}, red), {"fails_together"})

	# Nobody reaches the test, or the content is not known: the parents still count.
	stopped(with_both({"last": false, "reached": false}, red), {"test_failed", "test_unproved"})
	stopped(with_both({"last": false, "rebuilt": false}, red), {"fails_together", "test_failed", "test_unproved"})
	again := {"again": [listed(ran(run, 120, 130))], "reached": false, "last": false}
	allowed(with_both(again, red))
	stopped(with_both(object.union(again, {"rebuilt": false}), red), {"test_failed", "test_unproved"})
	allowed(with_both({"rebuilt": false}, object.union(skipping, mine)))

	# It lacks a test that this pull request declares, so the list has nothing against it.
	part := object.union(run, object.union(mine, {"selected": ["T.one"], "events": [["T.one", "pass"]]}))
	stopped(with_both({}, part), {"test_failed", "test_unproved"})

	torn := object.union(unread, {"record": 2, "trial": true, "together": 0})
	every rebuilt in [true, false] {
		given_torn := changed({
			"suites": [object.union(suite, {"unread": [torn]})],
			"together": [object.union(broken_mix, {"rebuilt": rebuilt, "last": false})],
		})
		rules(given_torn) == {true: set(), false: {"run_unreadable", "fails_together"}}[rebuilt]
	}
}

test_incomplete_content_of_several_is_never_allowed if {
	every key in object.keys(mix) {
		not merge.allow with input as changed({"together": [object.remove(object.union(mix, {"last": false}), [key])]})
	}
	every value in [{"record": null}, {"record": "2"}] {
		one := object.union(broken_mix, object.union({"last": false}, value))
		"input_incomplete" in rules(changed({"together": [one]}))
	}
	every key in object.keys(result) {
		not merge.allow with input as with_mix({"last": false, "runs": [object.remove(red_result, [key])]})
		not merge.allow with input as with_mix({"last": false, "again": [object.remove(result, [key])]})
	}
	every value in [{"runs": []}, {"suite": null}, {"os": null}, {"suite": " "}, {"last": "false"}] {
		not merge.allow with input as with_mix(object.union({"last": false}, value))
	}
	every at in [0, "0", false] {
		"input_incomplete" in rules(with_run({"together": at}))
		"input_incomplete" in rules(with_suite({"unread": [object.union(unread, {"together": at})]}))
	}
}

beside_mix(one, value) := changed({"suites": [object.union(suite, value)], "together": [one]})

# Contributed by the review of an earlier version: a record that is listed nowhere cannot point at content others answer for.
test_unlisted_record_cannot_point_at_other_content if {
	old := object.union(red_run, {
		"record": 1, "own_tree": false, "planned": false, "tree": "old-merge", "trial": true, "at": 200, "ended": 210,
	})
	torn := object.union(unread, {"commit_own_tree": true, "commit_known": true})
	every other in [object.union(mix, {"last": false, "suite": suite.path}), object.union(broken_mix, {"last": false})] {
		stopped(beside_mix(other, {"local": [run, old]}), {"test_failed", "test_unproved"})
		not merge.allow with input as beside_mix(other, {"local": [run, object.union(old, {"together": 0})]})
		stopped(beside_mix(other, {"unread": [torn]}), {"run_unreadable"})
		not merge.allow with input as beside_mix(other, {"unread": [object.union(torn, {"together": 0})]})
	}
}

# Each of these alone breaks the tie between a record and the list that holds it.
test_reference_has_to_name_the_list_with_this_record if {
	red := object.union(red_run, {
		"record": 2, "tree": "both", "own_tree": false, "planned": false, "trial": true, "together": 0,
	})
	one := object.union(mix, {"last": false, "suite": suite.path, "runs": [listed(red)]})
	allowed(beside_mix(one, {"local": [run, red]}))
	every value in [
		{"record": 3}, {"tree": "old"}, {"os": "Linux"}, {"clean": false}, {"exit": 2}, {"at": 101}, {"ended": 111},
		{"selected": ["T.one"]}, {"events": []}, {"own_tree": true}, {"together": 1}, {"together": -1},
	] {
		"input_incomplete" in rules(beside_mix(one, {"local": [run, object.union(red, value)]}))
	}
	third := listed(object.union(red, {"record": 3}))
	every value in [{"suite": "experiments/b/test_b.py"}, {"runs": [third]}] {
		"input_incomplete" in rules(beside_mix(object.union(one, value), {"local": [run, red]}))
	}
	allowed(beside_mix(object.union(one, {"runs": [third, listed(red)]}), {"local": [run, red]}))

	torn := object.union(unread, {"record": 2, "trial": true, "together": 0})
	named := object.union(broken_mix, {"last": false, "suite": suite.path})
	allowed(beside_mix(named, {"unread": [torn]}))
	every value in [{"record": 3}, {"own_tree": true}, {"together": 1}] {
		"input_incomplete" in rules(beside_mix(named, {"unread": [object.union(torn, value)]}))
	}
	elsewhere := object.union(named, {"suite": "experiments/b/test_b.py"})
	"input_incomplete" in rules(beside_mix(elsewhere, {"unread": [torn]}))

	# A readable record belongs to a list of readable ones, and a broken one to its own.
	"input_incomplete" in rules(beside_mix(object.union(named, {"runs": [listed(red)]}), {"local": [run, red]}))
	"input_incomplete" in rules(beside_mix(object.union(one, {"record": 2}), {"unread": [torn]}))
}

# Contributed by the review of an earlier version: one record listed twice, so that the second one takes the place of the first.
test_record_is_listed_once_for_a_test if {
	torn := object.union(unread, {"record": 2, "trial": true, "together": 0})
	own := object.union(unread, {"record": 3, "legible": false, "names_this": true})
	one := object.union(broken_mix, {"last": false})
	allowed(beside_mix(one, {"unread": [torn]}))
	stopped(beside_mix(one, {"unread": [torn, own]}), {"run_unreadable"})
	every value in [{"record": 2}, {"record": 2, "together": 0}] {
		"input_incomplete" in rules(beside_mix(one, {"unread": [torn, object.union(own, value)]}))
	}
	"input_incomplete" in rules(with_suite({"local": [run, run]}))
	"input_incomplete" in rules(beside_mix(one, {"local": [object.union(run, {"record": 2})], "unread": [torn]}))

	# A broken record without the name of its test is listed for every test.
	other := object.union(suite, {"path": "experiments/b/test_b.py", "local": [object.union(run, {"record": 1})]})
	allowed(changed({
		"suites": [object.union(suite, {"unread": [torn]}), object.union(other, {"unread": [torn]})],
		"together": [one],
	}))
}
