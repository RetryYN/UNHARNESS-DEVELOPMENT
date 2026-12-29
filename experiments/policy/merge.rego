# Trial merge rules. They read facts that Git and the issuers already settled, and
# never merge, notify or approve anything. Written without the decision code of pr_check.py.
package merge

default allow := false

allow if {
	complete
	count(deny) == 0
}

# A missing field makes an expression undefined, which would silently switch off a deny rule.
complete if {
	every key in ["draft", "merged", "conflicts", "planned_conflicts", "waits_for_parent"] {
		is_boolean(input[key])
	}
	every key in ["stale_leads", "suites", "together", "verdicts"] {
		is_array(input[key])
	}
	is_boolean(input.writers.complete)
	all_written(input.writers.families)
	complete_github
	every suite in input.suites {
		complete_suite(suite)
	}
	every mix in input.together {
		complete_mix(mix)
	}
	every row in input.verdicts {
		row.integer_pr == true
		every key in ["family", "said", "head", "base", "source"] {
			written(row[key])
		}
		row.result in {"pass", "reject", "withdrawn"}
		is_array(row.findings)
		all_written(row.removals)
		every key in ["verified", "same_head", "moved"] {
			is_boolean(row[key])
		}
		dated(row)
		every finding in row.findings {
			written(finding.severity)
		}
	}
}

# Python and OPA disagree on what a blank is, so the characters are listed: those that Python strips.
written(value) if {
	is_string(value)
	regex.match(`[^\t-\r\x1c-\x1f\x{85}\p{Z}]`, value)
}

all_written(values) if {
	is_array(values)
	every value in values {
		written(value)
	}
}

complete_github if input.github.fetched == false

complete_github if {
	input.github.fetched == true
	is_number(input.github.open_threads)
	is_array(input.github.reviews)
	every review in input.github.reviews {
		review.state in {"APPROVED", "CHANGES_REQUESTED", "COMMENTED", "DISMISSED", "PENDING"}
		is_boolean(review.same_head)
		signed(review)
		dated(review)
	}
}

# A deleted account leaves no name.
signed(review) if written(review.author)

signed(review) if review.author == null

# The time given by the issuer. null means that nobody recorded it, which proves no order.
dated(row) if is_number(row.at)

dated(row) if row.at == null

complete_suite(suite) if {
	written(suite.path)
	every key in ["document", "hosted_fetched", "workflow_known", "covered", "deleted"] {
		is_boolean(suite[key])
	}
	every key in ["hosted", "local", "unread"] {
		is_array(suite[key])
	}
	every key in ["systems", "removed"] {
		all_written(suite[key])
	}
	listed_once(array.concat(suite.local, suite.unread))
	every run in suite.local {
		complete_result(run)
		placed_result(suite, run)
		all_written(run.declared)
		is_boolean(run.names_known)
		every key in ["affected", "own_tree", "planned", "trial"] {
			is_boolean(run[key])
		}
	}
	every run in suite.unread {
		is_number(run.record)
		placed_unread(suite, run)
		every key in [
			"own_tree", "trial", "commit_known", "commit_own_tree", "other_tree",
			"legible", "names_this", "names_any",
		] {
			is_boolean(run[key])
		}
	}
	every run in suite.hosted {
		written(run.os)
		is_string(run.conclusion)
		is_number(run.record)
		every key in ["same_head", "base_known", "affected"] {
			is_boolean(run[key])
		}
		every key in ["tests", "skipped"] {
			number_or_null(run[key])
		}
		numbered(run)
	}
}

# A record that is listed twice for one test hides another one. A broken record may be listed for several tests.
listed_once(runs) if count({run.record | some run in runs}) == count(runs)

# null means that the record states no number of tests that can be read.
number_or_null(null)

number_or_null(value) if is_number(value)

complete_result(run) if {
	is_number(run.record)
	written(run.tree)
	written(run.os)
	is_boolean(run.clean)
	is_number(run.exit)
	all_written(run.selected)
	is_array(run.events)
	every event in run.events {
		all_written(event)
		count(event) == 2
	}
	dated(run)
	dated({"at": run.ended})
}

# A run on the content of several pull requests says where it is listed. null means that it is not one of those.
# The list has to hold this very record: another one can say the same, and still stops on its own.
placed_result(_, run) if run.together == null

placed_result(suite, run) if {
	run.own_tree == false
	mix := input.together[run.together]
	mix.unreadable == false
	mix.suite == suite.path
	some one in mix.runs
	every key, value in one {
		run[key] == value
	}
}

# Only the list of a broken record names one here.
placed_unread(_, run) if run.together == null

placed_unread(suite, run) if {
	run.own_tree == false
	mix := input.together[run.together]
	mix.suite in {suite.path, null}
	mix.record == run.record
}

complete_mix(mix) if {
	every key in ["document", "unreadable", "rebuilt", "reached", "last"] {
		is_boolean(mix[key])
	}
	every key in ["then", "now"] {
		all_written(mix[key])
	}
	every key in ["runs", "again"] {
		is_array(mix[key])
		every run in mix[key] {
			complete_result(run)
		}
	}
	tested(mix)
}

# Of a broken record not even the name of the test may be left.
tested(mix) if {
	mix.unreadable
	is_number(mix.record)
	mix.os == null
	named_or_null(mix.suite)
}

tested(mix) if {
	not mix.unreadable
	mix.record == null
	written(mix.os)
	written(mix.suite)
	count(mix.runs) > 0
}

named_or_null(null)

named_or_null(name) if written(name)

# 1.0 and 1 are the same number here, so the facts say whether the issuer wrote an integer.
numbered(run) if run.same_head == false

numbered(run) if {
	run.integers == true
	is_number(run.run)
	is_number(run.attempt)
}

deny contains {"rule": "input_incomplete"} if not complete

deny contains {"rule": "draft"} if {
	input.draft
	not input.merged
}

deny contains {"rule": "conflict"} if {
	input.conflicts
	not input.merged
}

deny contains {"rule": "planned_conflict"} if input.planned_conflicts

deny contains {"rule": "stale_lead", "pr": pr} if some pr in input.stale_leads

deny contains {"rule": "waits_for_parent"} if {
	input.waits_for_parent
	not input.merged
}

# --- Tests

deny contains {"rule": "test_failed", "suite": suite.path, "os": result.os} if {
	some suite in input.suites
	not dropped(suite)
	some result in results(suite)
	result.state in broken
}

deny contains {"rule": "run_unreadable", "suite": suite.path} if {
	some suite in input.suites
	not dropped(suite)
	some run in suite.unread
	not set_aside(run)
	concerns(run)
}

deny contains {"rule": "test_unproved", "suite": suite.path, "os": os} if {
	some suite in input.suites
	some os in wanted(suite)
	not proved(suite, os)
}

broken := {"failed", "incomplete"}

# The merged version no longer has this suite, and an independent reviewer accepted that.
dropped(suite) if {
	suite.deleted
	removal_accepted(suite)
}

# An empty name means that no system was named, so every recorded one counts.
wanted(suite) := {""} if count(suite.systems) == 0

wanted(suite) := {os | some os in suite.systems} if count(suite.systems) > 0

proved(suite, os) if {
	outside(suite, os)
	local_passed(suite, os)
}

proved(suite, os) if {
	hosted_here(suite, os)
	hosted_passed(suite)
	not skipped_there(suite)
	removal_settled(suite, os)
}

skipped_there(suite) if {
	not dropped(suite)
	{"os": latest_hosted(suite).os, "state": "skipped"} in results(suite)
}

outside(suite, _) if {
	suite.hosted_fetched
	suite.workflow_known
	not suite.covered
}

# The hosted system is not the required one. The hosted check still has to be current and pass.
outside(suite, os) if {
	suite.covered
	hosted_current(suite)
	readable_counts(suite, latest_hosted(suite))
	not hosted_here(suite, os)
}

hosted_here(suite, "") if {
	suite.covered
	latest_hosted(suite)
}

# The workflow is compared as a whole, and it runs on Linux.
hosted_here(suite, "Linux") if {
	suite.covered
	latest_hosted(suite)
}

# Undefined when two records of the same attempt disagree, even about another step: `record` tells them apart.
latest_hosted(suite) := run if {
	last := max({[one.run, one.attempt] | some one in suite.hosted; one.same_head})
	rows := {one | some one in suite.hosted; one.same_head; [one.run, one.attempt] == last}
	count(rows) == 1
	some run in rows
}

hosted_succeeded(suite) if {
	suite.hosted_fetched
	suite.workflow_known
	latest_hosted(suite).conclusion == "success"
	latest_hosted(suite).os == "Linux"
}

hosted_current(suite) if {
	hosted_succeeded(suite)
	run := latest_hosted(suite)
	run.base_known
	not run.affected
}

hosted_passed(suite) if {
	hosted_current(suite)
	readable_counts(suite, latest_hosted(suite))
	none_skipped(suite, latest_hosted(suite))
}

none_skipped(suite, _) if suite.document

none_skipped(_, run) if run.skipped == 0

# The document check states no numbers.
readable_counts(suite, _) if suite.document

readable_counts(_, run) if {
	every key in ["tests", "skipped"] {
		run[key] >= 0
		floor(run[key]) == run[key]
	}
	run.tests + run.skipped > 0
}

removal_settled(suite, _) if removal_accepted(suite)

removal_settled(suite, os) if local_passed(suite, os)

removal_accepted(suite) if count({id | some id in suite.removed} - accepted(suite)) == 0

# A decision names the file as well, because another file can have a test with the same ID.
accepted(suite) := {id | some id in suite.removed; removal_name(suite, id) in accepted_removals}

removal_name(suite, id) := id if {
	id == suite.path
} else := concat("::", [suite.path, id])

local_passed(suite, _) if dropped(suite)

local_passed(suite, os) if {
	states := {result.state | some result in results(suite); heard(suite, os, result)}
	"passed" in states
	count(states & {"failed", "incomplete", "skipped"}) == 0
}

# What counts for a required system: its own results, and every failure anywhere.
heard(_, "", _)

heard(_, os, result) if result.os == os

heard(_, _, result) if result.state in broken

# The hosted check says that it ran everything there, and this record shows that something was skipped.
heard(suite, _, result) if {
	result.state == "skipped"
	suite.covered
	result.os == latest_hosted(suite).os
	hosted_passed(suite)
}

# The version alone, every planned merge and every system are separate subjects. None repairs another,
# except that the present planned merge can show that a result from before the base moved is over.
results(suite) := {{"os": os, "state": settled.state} |
	some [tree, os] in {[run.tree, run.os] | some run in suite.local}
	rows := {run | some run in clean_runs(suite, os); run.tree == tree; ours(run)}
	count(rows) > 0
	settled := settle(suite, rows)
	stands(suite, os, rows, settled)
}

# A changed worktree says nothing about this version.
clean_runs(suite, os) := {run | some run in suite.local; run.os == os; run.clean; not set_aside(run)}

ours(run) if run.own_tree

ours(run) if run.trial

stands(_, _, rows, _) if present(rows)

stands(suite, os, rows, settled) if {
	not present(rows)
	settled.state != "passed"
	not over(suite, os, settled)
}

present(rows) if {
	some run in rows
	run.own_tree
	not run.affected
}

over(suite, os, settled) if {
	again := last({run | some run in clean_runs(suite, os); run.planned})
	worst(suite, again) == "passed"
	started := max({run.at | some run in again; settled_at(run)})
	every run in settled.rows {
		harmless(suite, run, started)
	}
}

harmless(suite, run, _) if judged(suite, run) == "passed"

harmless(_, run, started) if settled_at(run) < started

# The state after the last attempts. A skip settles nothing, so a failure before it still counts.
settle(suite, rows) := {"state": before, "rows": (newest | ran)} if {
	newest := last(rows)
	worst(suite, newest) == "skipped"
	ran := last({run | some run in rows; judged(suite, run) != "skipped"})
	before := worst(suite, ran)
	before in broken
} else := {"state": worst(suite, newest), "rows": newest} if {
	newest := last(rows)
}

# Every row that may be the newest one. The order in which rows arrived proves nothing.
last(rows) := {row | some row in rows; not replaced(row, rows)}

# Only a row that began after this one had ended replaces it.
replaced(row, rows) if settled_at(row) < max({other.at | some other in rows; settled_at(other)})

# Undefined when the record cannot show it. A decision has one moment, a run has a start and an end.
settled_at(row) := row.at if {
	not "ended" in object.keys(row)
	is_number(row.at)
}

settled_at(row) := row.ended if {
	is_number(row.at)
	is_number(row.ended)
	row.at <= row.ended
}

# Any of these may be the last attempt, so the worst one counts.
worst(suite, rows) := [state |
	some state in ["failed", "incomplete", "skipped", "passed"]
	state in {judged(suite, run) | some run in rows}
][0]

judged(suite, run) := "failed" if {
	run.exit != 0
} else := "passed" if {
	suite.document
} else := "failed" if {
	some event in run.events
	event[1] == "fail"
} else := "incomplete" if {
	not all_ran(suite, run)
} else := "skipped" if {
	some event in run.events
	event[1] != "pass"
} else := "passed"

# A record that cannot be read holds the versions it can belong to, and no others.
concerns(run) if run.own_tree

concerns(run) if run.trial

concerns(run) if run.commit_own_tree

concerns(run) if {
	not run.commit_known
	run.other_tree
	run.names_this
}

concerns(run) if {
	not run.commit_known
	not run.other_tree
	not run.legible
	may_name_this(run)
}

may_name_this(run) if run.names_this

may_name_this(run) if not run.names_any

# An accepted removal excuses only that the test did not run, not the result of one that did.
all_ran(suite, run) if {
	required := expected(run) - (accepted(suite) - {id | some id in run.selected})
	count(required) > 0
	sort(run.selected) == sort(required)
	sort([event[0] | some event in run.events]) == sort(required)
}

expected(run) := {id | some id in run.declared} if run.names_known

expected(run) := {id | some id in array.concat(run.declared, run.selected)} if not run.names_known

# --- Content of several pull requests

# Pull requests that pass alone can fail together. The last one that can affect the test waits. Without
# the content nothing shows which one that is, so then each of them does.
deny contains {"rule": "fails_together", "suite": mix.suite} if {
	some mix in input.together
	waits(mix)
	not over_together(mix)
}

waits(mix) if mix.last

waits(mix) if {
	mix.reached
	not mix.rebuilt
}

over_together(mix) if harmless_together(mix)

over_together(mix) if repaired_together(mix)

# A skip or a missing record holds nothing here. Only what a run showed to be wrong does.
harmless_together(mix) if {
	not mix.unreadable
	every run in mix.runs {
		alone(mix, run) in {"passed", "skipped"}
	}
}

harmless_together(mix) if ended(mix).state in {"passed", "skipped"}

# The present plan passed every test, on the same system, in a run that began after what failed had ended.
# It may lack a declared test of the older content, but not one that only the runner knew.
repaired_together(mix) if {
	unlisted := {id | some run in mix.runs; some id in run.selected} - {id | some id in mix.then}
	again := last({asked(mix, run, {id | some id in mix.now} | unlisted) |
		some run in mix.again
		run.os == mix.os
		run.clean
	})
	worst(content(mix), again) == "passed"
	started := max({run.at | some run in again; settled_at(run)})
	every run in ended(mix).rows {
		harmless(content(mix), run, started)
	}
}

# A pass of some of the tests says nothing about the others, so each run has to show all of them.
ended(mix) := settle(content(mix), {asked(mix, run, ids) | some run in mix.runs}) if {
	not mix.unreadable
	ids := {id | some id in mix.then} | {id | some run in mix.runs; some id in run.selected}
}

# Nobody's removals are accepted for content that belongs to several pull requests.
content(mix) := {"path": mix.suite, "document": mix.document, "removed": []}

alone(mix, run) := judged(content(mix), object.union(run, {"declared": [], "names_known": false}))

asked(mix, run, ids) := object.union(run, {"declared": [], "names_known": false}) if {
	alone(mix, run) == "skipped"
} else := object.union(run, {"declared": sort(ids), "names_known": false})

# Such a run does not count again as a result of one pull request, once the rules above have dealt with it.
set_aside(run) if {
	mix := input.together[run.together]
	troubled(mix)
	dealt_with(mix)
}

troubled(mix) if mix.unreadable

troubled(mix) if {
	some run in mix.runs
	alone(mix, run) != "passed"
}

dealt_with(mix) if harmless_together(mix)

dealt_with(mix) if {
	mix.rebuilt
	repaired_together(mix)
}

dealt_with(mix) if {
	mix.rebuilt
	mix.reached
}

# --- Independent decisions

contributors := {family | some family in input.writers.families}

contributors_known if {
	input.writers.complete
	count(contributors) > 0
}

# What each family said last. An unverified report never replaces a verified one.
newest_words[family] := last({row | some row in input.verdicts; row.family == family; row.verified}) if {
	some one in input.verdicts
	family := one.family
}

said(row) := object.remove(row, ["at", "family", "source"])

# The passes by which a family currently stands. More than one only if the same words came twice.
standing[family] := rows if {
	some family, rows in newest_words
	count({said(row) | some row in rows}) == 1
	every row in rows {
		row.result == "pass"
		row.same_head
		not row.moved
	}
}

deny contains {"rule": "order_unknown", "by": family} if {
	some family, rows in newest_words
	count({said(row) | some row in rows}) > 1
}

independent[family] := rows if {
	contributors_known
	some family, rows in standing
	not family in contributors
}

accepted_removals := {id | some rows in independent; some row in rows; some id in row.removals}

deny contains {"rule": "contributors_unknown"} if not contributors_known

deny contains {"rule": "no_independent_pass"} if count(independent) == 0

# An objection is closed only by a pass of the same family on the current version, given afterwards.
open_rows contains at if {
	some at, row in input.verdicts
	not closed(row)
}

closed(row) if {
	some pass in standing[row.family]
	before(row, pass)
}

before(one, two) if {
	is_number(one.at)
	is_number(two.at)
	one.at < two.at
}

deny contains {"rule": "rejected", "by": input.verdicts[at].family} if {
	some at in open_rows
	input.verdicts[at].result == "reject"
}

deny contains {"rule": "open_finding", "by": input.verdicts[at].family} if {
	some at in open_rows
	some finding in input.verdicts[at].findings
	not minor(finding)
	not resolved(finding)
}

minor(finding) if regex.match(`^[\t-\r\x1c-\x1f\x{85}\p{Z}]*(?i:low)[\t-\r\x1c-\x1f\x{85}\p{Z}]*$`, finding.severity)

resolved(finding) if finding.state == "resolved"

deny contains {"rule": "github_unavailable"} if not input.github.fetched

deny contains {"rule": "github_objection"} if {
	some request in input.github.reviews
	request.state == "CHANGES_REQUESTED"
	not withdrawn(request)
}

# GitHub changes the state of a dismissed request itself, so only an approval has to be matched here.
withdrawn(request) if {
	is_string(request.author)
	some review in input.github.reviews
	review.author == request.author
	review.state == "APPROVED"
	review.same_head
	before(request, review)
}

deny contains {"rule": "github_open_threads"} if {
	input.github.fetched
	not no_open_threads
}

no_open_threads if input.github.open_threads == 0
