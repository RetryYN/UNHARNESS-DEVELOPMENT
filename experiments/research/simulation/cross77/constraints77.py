"""Three ways to recover exactly those orderings in which a retry can start."""
from itertools import permutations
import json
import sys

EVENTS = "FPCR"


def positions(live, slot, mutant):
    import z3 as z
    x = {a:z.Int(a) for a in EVENTS}
    s = z.Solver()
    s.add(z.Distinct(*x.values()), slot, x["F"] < x["R"], x["P"] < x["R"])
    for v in x.values():
        s.add(0 <= v, v < 4)
    if not mutant:
        s.add(live, x["C"] < x["R"])
    while True:
        status = s.check()
        if status == z.unsat:
            return
        if status != z.sat:
            raise ValueError(status)
        model = s.model()
        yield "".join(sorted(EVENTS, key=lambda a:model[x[a]].as_long()))
        s.add(z.Or(*[v != model[v] for v in x.values()]))


def precedences(live, slot, mutant):
    import cvc5
    from cvc5 import Kind as K
    tm = cvc5.TermManager()
    s = cvc5.Solver(tm)
    s.setLogic("QF_UF")
    s.setOption("produce-models", "true")
    s.setOption("incremental", "true")
    before = {(a,b):tm.mkConst(tm.getBooleanSort(), a+b) for a,b in permutations(EVENTS, 2)}
    for (a,b), value in before.items():
        s.assertFormula(tm.mkTerm(K.XOR, value, before[b,a]))
    for a,b,c in permutations(EVENTS, 3):
        s.assertFormula(tm.mkTerm(K.IMPLIES, tm.mkTerm(K.AND, before[a,b], before[b,c]), before[a,c]))
    s.assertFormula(tm.mkBoolean(slot))
    for a in "FP":
        s.assertFormula(before[a,"R"])
    if not mutant:
        s.assertFormula(tm.mkBoolean(live))
        s.assertFormula(before["C","R"])
    while True:
        status = s.checkSat()
        if status.isUnsat():
            return
        if not status.isSat():
            raise ValueError(status)
        truths = {pair for pair,v in before.items() if s.getValue(v).getBooleanValue()}
        yield "".join(sorted(EVENTS, key=lambda a:sum((b,a) in truths for b in EVENTS)))
        s.assertFormula(tm.mkTerm(K.AND, *[before[pair] for pair in truths]).notTerm())


def assignment(live, slot, mutant):
    from ortools.sat.python import cp_model
    m = cp_model.CpModel()
    x = {(e,t):m.new_bool_var(e+str(t)) for e in EVENTS for t in range(4)}
    for e in EVENTS:
        m.add_exactly_one(x[e,t] for t in range(4))
    for t in range(4):
        m.add_exactly_one(x[e,t] for e in EVENTS)
        for e in ("FP" if mutant else "FPC"):
            m.add(sum(x[e,i] for i in range(t)) >= x["R",t])
        if not slot or (not mutant and not live):
            m.add(x["R",t] == 0)

    orders = []
    class Record(cp_model.CpSolverSolutionCallback):
        def on_solution_callback(self):
            orders.append("".join(e for t in range(4) for e in EVENTS if self.value(x[e,t])))

    solver = cp_model.CpSolver()
    solver.parameters.enumerate_all_solutions = True
    solver.parameters.num_workers = 1
    status = solver.solve(m, Record())
    if status != (cp_model.OPTIMAL if orders else cp_model.INFEASIBLE):
        raise ValueError(status)
    return orders


def run(name):
    solve = {"z3":positions, "cvc5":precedences, "ortools":assignment}[name]
    return {age+"_"+space:{key:sorted(solve(age=="live", space=="slot", key=="mutant"))
                            for key in ("starts", "mutant")}
            for age in ("live","stale") for space in ("full","slot")}


if __name__ == "__main__":
    print(json.dumps(run(sys.argv[1]), sort_keys=True))
