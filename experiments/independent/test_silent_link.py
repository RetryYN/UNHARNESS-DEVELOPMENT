"""AT-33: silence is neither a refusal nor an exit. Needs unprivileged namespaces, iproute2 and netem."""
import shutil
import subprocess
import sys
import unittest

import silent_link


def available():
    if sys.platform != "linux" or not hasattr(sys, "monitoring") or not shutil.which("unshare"):
        return False
    probe = "ip link add uh-probe type veth peer name uh-peer && tc qdisc add dev uh-probe root netem loss 100%"
    return subprocess.run(["unshare", "-Urnpf", "--kill-child", "--mount-proc", "sh", "-c", probe],
                          capture_output=True).returncode == 0


@unittest.skipUnless(available(), "Linux, CPython 3.12+, unprivileged namespaces, iproute2 and netem")
class Silence(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.rows = {row["case"]: row for row in silent_link.every()}

    def check(self, case, **expected):
        row = self.rows[case]
        self.assertEqual({k: row[k] for k in expected}, expected)
        self.assertEqual(row["recovery"], 1)

    def test_connection_stays_open_with_lost_packets(self):
        for case in set(silent_link.CASES) - {"power", "monitor"}:
            tcp = self.rows[case]["tcp"]
            self.assertTrue(tcp["established"] and tcp["unacked"] and tcp["retransmits"], case)

    def test_withdrawal_alone_does_not_stop_a_retransmitted_command(self):
        # Negative control. The slot is still not reassigned before both exits.
        self.check("unguarded", late="started", started_after_revoke=True, starts=[1, 1], settled=[1, 1])

    def test_second_check_stops_the_late_command(self):
        self.check("cancel-first", late="fenced", returned=1, starts=[0, 1], settled=[0, 1])
        self.check("expired", late="clock", returned=1, starts=[0, 1], settled=[0, 1])

    def test_unused_slot_stays_closed_if_the_request_wins(self):
        self.check("request-first", late="refused", returned=0, starts=[0, 0], settled=[0, 0])

    def test_stopped_authority_proves_no_permission_ever_left(self):
        self.check("request-proved", late="refused", returned=1, starts=[0, 1], settled=[0, 1])

    def test_lost_reply_is_not_a_second_start(self):
        self.check("reply", late="started", starts=[1, 1], settled=[1, 1])

    def test_dead_machine_looks_like_an_idle_connection(self):
        self.check("power", tcp=dict(established=True, unacked=0, retransmits=0), work_alive=False,
                   local_state="running", saved=0, starts=[1, 0], settled=[0, 0])

    def test_work_outlives_its_monitor(self):
        self.check("monitor", work_alive=True, local_state="finished", saved=0, starts=[1, 0], settled=[0, 0])


if __name__ == "__main__":
    unittest.main()
