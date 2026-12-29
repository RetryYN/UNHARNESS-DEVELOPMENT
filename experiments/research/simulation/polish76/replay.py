"""Post-hoc section-counter challenge. Keep the 48-case holdout separate."""
import json
from cases import u, FIELDS
import wire74
import measured75


def trials():
    pack = u.design()
    event = {"fail":["standby"]}
    results = []
    for rate in (6,7,8,9):
        catalogue, reads = [], []
        for i in range(4):
            m=u.model(pack,"split-8-10" if i & 1 else "split-10-10")
            m["service"]=7 if i & 2 else 16
            m["sources"]["relay"]=[rate]
            forecast=u.predict(m,event)
            received=wire74.observe(m,event)
            if not measured75.clean_ids(received):
                raise ValueError("invalid UDP/ledger observation")
            if any(forecast[k]!=received[k] for k in u.FLOW):
                raise ValueError("unexpected model difference")
            catalogue.append([forecast[k] for k in FIELDS])
            reads.append([received[k] for k in FIELDS])
        for i,row in enumerate(reads):
            if row[1]<1:
                raise ValueError("no loss for section mismatch")
            # The third row still has nonnegative counts and sink loss <= total.
            changed=row[3]-1 if row[3] else 1
            for sink in (row[3],None,changed):
                results.append(dict(catalogue=catalogue,row=row[:3]+[sink],
                                    link=reads[i&2],receiver=reads[i&1],budget=1))
    return results


if __name__=="__main__":
    print(json.dumps(trials(),separators=(",",":")))
