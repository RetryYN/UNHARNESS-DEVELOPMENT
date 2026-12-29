"""Oracles independent of the JSON thresholds and path definitions."""
from copy import deepcopy
from itertools import product
import json
from pathlib import Path
from tempfile import TemporaryDirectory
import unittest

from cartridge_lab import collect, html, outcome
from engine import (Trial, blockers, decide, facts, load_cartridge, model_report,
                    paths, planning, validate)


# Deliberately include a key outside each eligibility list.
ORACLES = {
    "unharness": ([("exit","parent"), ("exit","child"), ("slot","reserved"), ("exit","unknown")],
                  lambda p,c,s,x: p and c and s),
    "cms": ([("approval", x) for x in "ABCD"],
            lambda a,b,c,d: (a and b) or (a and c) or (b and c)),
    "media": ([("frame","1"), ("frame","2"), ("frame","3"), ("audio","master"), ("frame","4")],
                lambda a,b,c,m,x: a and b and c and m),
}
CUTS = {
    "unharness": [{"manager"}, {"ledger"}, {"permission"}, {"primary","standby"}],
    "cms": [{"origin"}, {"permission"}, {"version"}, {"web","timer"}],
    "media": [{"manifest"}, {"permission"}, {"local","worker"}],
}


class Transfer(unittest.TestCase):
    def test_original_128_including_wrong_object_version_and_replay(self):
        for name, (kinds, oracle) in ORACLES.items():
            p = load_cartridge(name)
            def group(target, rev):
                return [dict(target=target, revision=rev, kind=k, key=v) for k,v in kinds]
            noise = group("item",1)+group("other",2)
            checks = ready = 0
            for present in product([False, True], repeat=len(kinds)):
                subset = [f for f, on in zip(group("item",2),present) if on]
                for evidence in (subset, subset+subset+noise):
                    answer = decide(p,"item",2,evidence)
                    self.assertEqual(answer["status"], "ready" if oracle(*present) else "hold")
                    checks += 1
                    ready += int(answer["status"]=="ready")
            self.assertEqual((checks,ready), {"unharness":(32,4),"cms":(32,16),"media":(64,4)}[name])

    def test_product_of_outages_and_eligible_evidence(self):
        count = 0
        for name, expected in CUTS.items():
            pack = load_cartridge(name)
            self.assertCountEqual(list(map(set,blockers(paths(pack)))),expected)
            atoms = facts(pack, "item", 2)
            keys = list(pack["labels"])
            kinds, oracle = ORACLES[name]
            for flags in product([False,True], repeat=len(atoms)):
                subset = [f for f,on in zip(atoms,flags) if on]
                ok = oracle(*[(k,v) in [(f["kind"],f["key"]) for f in subset] for k,v in kinds])
                for bits in product([False,True], repeat=len(keys)):
                    down = {k for k,bit in zip(keys,bits) if bit}
                    usable = ok and not any(c <= down for c in expected)
                    status = decide(pack,"item",2,subset,unavailable=down)["status"]
                    self.assertEqual(status,"ready" if usable else "hold")
                    count += 1
        self.assertEqual(count,768)

    def test_restore_recheck_and_cartridge_isolation(self):
        for name in ORACLES:
            pack = load_cartridge(name)
            self.assertTrue(model_report(pack)["replay"]["match"])
            trial = Trial(pack,"item",1)
            active = facts(pack,"item",1)
            self.assertEqual(trial.attempt(pack,"item",1,active),"recorded")
            self.assertEqual(trial.attempt(pack,"item",1,active,unavailable=["permission"]),"hold")
            self.assertEqual(trial.attempt(pack,"item",1,[]),"hold")
            self.assertEqual(trial.attempt(pack,"item",1,active),"replay")
            self.assertEqual(trial.attempt({**pack,"id":"other"},"item",1,active),"stale")
            self.assertEqual(trial.attempt(pack,"other",1,active),"stale")
            pack["revision"] += 1
            self.assertEqual(trial.attempt(pack,"item",1,active),"stale")
            self.assertEqual(trial.records,[1])
            with self.assertRaises(ValueError):
                trial.revise(1)

    def test_weakened_rules_break_examples_even_with_fully_filled_design(self):
        for name in ORACLES:
            pack = load_cartridge(name)
            pack["rules"][0]["minimum"] -= 1
            result = model_report(pack)
            self.assertEqual(result["plan"]["design"]["gaps"],[])
            self.assertTrue(any(not c["match"] for c in result["checks"]))
            self.assertEqual(outcome({"items":[result],"errors":{}}, False),1)

    def test_new_pack_without_registry_and_one_bad_neighbor(self):
        with TemporaryDirectory() as tmp:
            folder=Path(tmp)
            pack=load_cartridge("cms")
            pack.update(id="dispatch",title="Dispatch",action="出庫候補",rules=[
                dict(kind="dock",keys=["west","east"],minimum=1,label="空き"),
                dict(kind="scan",keys=["parcel"],minimum=1,label="照合")],
                cases=[dict(label="両方",facts=[["dock","east"],["scan","parcel"]],expect="ready"),
                       dict(label="荷物なし",facts=[["dock","west"]],expect="hold")])
            (folder/"dispatch.json").write_text(json.dumps(pack))
            (folder/"broken.json").write_text('{"id":"x","id":"x"}')
            subset=collect(["dispatch"],directory=folder)
            self.assertEqual(outcome(subset,False),0)
            all_packs=collect(directory=folder,probes=True)
            self.assertEqual(list(all_packs["errors"]),["broken"])
            self.assertEqual(subset["items"],[{**all_packs["items"][0],"probe":subset["items"][0]["probe"]}])
            self.assertEqual(all_packs["items"][0]["probe"]["status"],"unverified")
            self.assertEqual(outcome(all_packs,True),2)
            with self.assertRaises(ValueError):
                load_cartridge("../cms",folder)

    def test_invalid_contracts_do_not_pass(self):
        pack=load_cartridge("cms")
        for edit in [dict(minimum=0), dict(minimum=True),dict(keys=["A","A"]),dict(minimum=4)]:
            p=deepcopy(pack)
            p["rules"][0].update(edit)
            with self.assertRaises(ValueError):
                validate(p)
        self.assertEqual(decide(pack,"item",True,[])["status"],"deny")
        self.assertEqual(decide(pack,"item",1,[{}])["status"],"deny")
        with self.assertRaises(ValueError):
            decide(pack,"item",1,[],unavailable=["typo"])
        with self.assertRaises(ValueError):
            validate({**pack,"script":"not a command"})

    def test_flows_and_fair_comparison(self):
        for name, loss in [("unharness",[0,40,87]),("cms",[0,0,4]),("media",[6,4,12,0])]:
            rows=model_report(load_cartridge(name))["flows"]
            self.assertEqual([r["dropped"] for r in rows],loss)
            self.assertEqual(len({r["total"] for r in rows}),1)
            for r in rows:
                self.assertEqual(r["total"], r["delivered"]+r["pending"]+r["dropped"])
        for profile in [[0],[15,0,0,0,0,0,0,0]]:
            p=load_cartridge("media")
            p["paced"]["a"]=profile
            with self.assertRaisesRegex(ValueError,"alternative"):
                model_report(p)

    def test_design_is_scoped_and_release_adds_a_gap(self):
        for name in ORACLES:
            p=load_cartridge(name)
            plan=planning(p)
            self.assertEqual(len(plan["design"]["filled"]),10)
            self.assertEqual(plan["design"]["gaps"],[])
            self.assertEqual(planning(p,["release"])["design"]["gaps"],["operations"])
            self.assertNotIn("release",plan["steps"])
            self.assertEqual(len({s["area"] for s in plan["steps"].values()}),4)
            scopes = {key: item["scope"] for key, item in plan["features"].items()}
            expected = {"F-025": "requested", "F-026": "requested", "F-009": "dependency"}
            self.assertEqual(scopes, expected if name == "unharness" else {})
            if name == "unharness":
                self.assertEqual(plan["features"]["F-025"]["depends_on"], ["F-009"])
                self.assertEqual(plan["features"]["F-026"]["depends_on"], ["F-009"])
                self.assertEqual(set(plan["features"]["F-009"]["acceptance"]), {"AT-11", "AT-12"})
            self.assertEqual(outcome(collect([name],risks=["release"]),False),2)

    def test_html_never_interprets_data_as_code(self):
        page=html({"items":[],"errors":{"x":"</script><h1>boom"}})
        self.assertNotIn("</script><h1>",page)
        self.assertNotIn("/*CARTRIDGE_DATA*/",page)

    def test_preview_cannot_coerce_invalid_risk_input_or_lose_an_active_release(self):
        pack = load_cartridge("cms")
        pack["plan"]["risks"] = {"permissions": 0}
        with self.assertRaisesRegex(ValueError, "risks"):
            model_report(pack, risks=["release"])
        for override in ({"profile": "Full"}, {"add": ["release"]}):
            pack = load_cartridge("cms")
            pack["plan"].update(override)
            current = model_report(pack)["plan"]
            self.assertNotIn("release", current["risks"])
            self.assertIn("release", current["steps"])
            self.assertEqual(current["design"]["gaps"], ["operations"])
