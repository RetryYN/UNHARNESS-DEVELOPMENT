"""Opt-in miniature receivers. Only this code chooses commands, files and inputs."""
from contextlib import closing
import json
import select
from pathlib import Path
import shutil
import sqlite3
import subprocess
import sys
from tempfile import TemporaryDirectory
import wave

from engine import decide


def _result(matched, observed, limits):
    return {"status": "matched" if matched else "mismatch", "observed": observed, "limits": limits}


def _unverified(reason):
    return {"status": "unverified", "observed": {}, "limits": reason}


def _ready(pack, target, evidence):
    return decide(pack, target, 2, evidence)["status"] == "ready"


def _fact(target, kind, key, revision=2):
    return {"target": target, "revision": revision, "kind": kind, "key": key}


def _command(args):
    return subprocess.run(args, capture_output=True, check=True, text=True, timeout=35).stdout


def _child_first():
    # The disposable parent signals that its child has exited, then waits for EOF.
    script = """
import os, signal
signal.alarm(10)
pid = os.fork()
if not pid:
    os._exit(0)
if os.waitpid(pid, 0)[1] == 0:
    os.write(1, b'X')
    os.read(0, 1)
"""
    with subprocess.Popen([sys.executable, "-I", "-B", "-c", script],
                          stdin=subprocess.PIPE, stdout=subprocess.PIPE) as parent:
        try:
            if not select.select([parent.stdout], [], [], 5)[0]:
                raise OSError("missing child exit observation")
            observed = parent.stdout.read(1) == b'X' and parent.poll() is None
        finally:
            parent.stdin.close()
            parent.wait(timeout=12)
    return observed and parent.returncode == 0


def _harness(pack):
    if sys.platform != "linux":
        return _unverified("親子の終了を個別に確認する試験には Linux が必要です。")
    folder = Path(__file__).resolve().parent
    # The Linux subreaper setting belongs only to the isolated supervisor.
    child = json.loads(_command([sys.executable, "-B", str(folder / "child_trial.py")]))
    slots = json.loads(_command([sys.executable, "-B", str(folder / "slot_trial.py")]))
    owners = [slots[k]["conditional_write"]["last_slot"] for k in ("cli_first", "mcp_first")]
    single_owner = owners == [["cli"], ["mcp"]]
    reserved = [_fact("run", "slot", "reserved")] if single_owner else []
    exits = [_fact("run", "exit", key) for key in ("parent", "child")]
    checks = [_ready(pack, "run", reserved + exits[:i]) for i in range(3)]
    observed = [child[k] for k in ("allowed_after_request", "allowed_while_child_alive",
                                   "allowed_after_both_exited")]
    no_slot = _ready(pack, "run", exits)
    child_first = _child_first()
    parent_unknown = _ready(pack, "run", reserved + exits[1:])
    ok = (single_owner and checks == observed == [0, 0, 1] and not no_slot
          and child_first and not parent_unknown)
    return _result(ok, {"observed_allow": observed, "engine_allow": checks,
                        "child_exited_before_parent": child_first, "allow_without_parent_exit": parent_unknown,
                        "allow_without_slot": no_slot, "slot_owners": owners},
                   "Linux の親子終了と SQLite の枠確保を別々に観測して照合。実ジョブの再割当・精算は未実施です。")


def _cms(pack):
    # Independent receiver criterion. Duplicate rows are deliberately retained.
    sql = """SELECT count(DISTINCT reviewer) FROM votes
             WHERE article='article' AND revision=2 AND reviewer IN ('A','B','C')"""
    counts, checks = [], []
    with TemporaryDirectory() as tmp:
        path = Path(tmp) / "cms.db"
        with closing(sqlite3.connect(path, isolation_level=None)) as db:
            db.execute("CREATE TABLE votes(article TEXT,revision INTEGER,reviewer TEXT)")
            db.execute("CREATE TABLE publications(article TEXT,revision INTEGER,PRIMARY KEY(article,revision))")
            for row in (("article", 1, "B"), ("other", 2, "C"), ("article", 2, "A"),
                        ("article", 2, "A"), ("article", 2, "B"), ("article", 2, "B")):
                db.execute("INSERT INTO votes VALUES(?,?,?)", row)
                facts = [_fact(target, "approval", key, rev)
                         for target, rev, key in db.execute("SELECT * FROM votes")]
                counts.append(db.execute(sql).fetchone()[0])
                checks.append(_ready(pack, "article", facts))
                if checks[-1] and counts[-1] >= 2:
                    db.execute("INSERT OR IGNORE INTO publications VALUES('article',2)")
            # Keep the planned row but do not treat it as permission to publish.
            db.execute("DELETE FROM votes WHERE article='article' AND revision=2 AND reviewer='B'")
            stale = _ready(pack, "article", facts)
        with closing(sqlite3.connect(path)) as reader:
            persisted = reader.execute("SELECT * FROM publications").fetchall()
            current = [_fact(t, "approval", k, r) for t, r, k in reader.execute("SELECT * FROM votes")]
            remaining = reader.execute(sql).fetchone()[0]
            fresh = _ready(pack, "article", current)
    ok = (counts == [0, 0, 1, 1, 2, 2] and checks == [n >= 2 for n in counts]
          and persisted == [("article", 2)] and stale and remaining == 1 and not fresh)
    return _result(ok, {"sqlite": sqlite3.sqlite_version, "distinct_reviewers": counts,
                        "approved_from_cache": stale, "approved_after_recheck": fresh,
                        "distinct_after_withdrawal": remaining,
                        "engine_allow": checks, "publication_rows": len(persisted)},
                   "SQLiteで撤回前の情報と再読込後の差を照合。本人確認、同時更新、外部公開は未実施です。")


def _movie(pack):
    ffmpeg, ffprobe = shutil.which("ffmpeg"), shutil.which("ffprobe")
    if not ffmpeg or not ffprobe:
        return _unverified("FFmpeg と ffprobe の両方が必要です。")
    checks = []
    with TemporaryDirectory() as tmp:
        root = Path(tmp)
        audio = root / "master.wav"
        output = root / "sample.mkv"

        def can_export():
            facts = [_fact("film", "frame", str(i)) for i in range(1, 4) if (root / f"{i}.ppm").is_file()]
            if audio.is_file():
                facts.append(_fact("film", "audio", "master"))
            return _ready(pack, "film", facts)

        for i in range(1, 4):
            pixel = bytes(255 if i == c else 0 for c in range(1, 4))
            (root / f"{i}.ppm").write_bytes(b"P6\n16 16\n255\n" + pixel * 256)
        checks.append(can_export())  # no audio
        with wave.open(str(audio), "wb") as wav:
            wav.setparams((1, 2, 8000, 0, "NONE", ""))
            wav.writeframes(bytes(16000))
        (root / "2.ppm").rename(root / "missing")
        checks.append(can_export())  # middle frame unavailable
        (root / "missing").rename(root / "2.ppm")
        checks.append(can_export())
        limit = "仮の3フレームと無音の結合。実素材の品質、同期精度、GPU負荷は未評価です。"
        if checks != [False, False, True]:
            return _result(False, {"engine_allow": checks}, limit)
        _command([ffmpeg, "-nostdin", "-v", "error", "-framerate", "3", "-start_number", "1",
                  "-i", str(root / "%d.ppm"), "-i", str(audio), "-c:v", "ffv1", "-threads", "1",
                  "-c:a", "pcm_s16le", str(output)])
        result = json.loads(_command([ffprobe, "-v", "error", "-count_frames", "-show_entries",
                                     "program_version=version:stream=codec_type,nb_read_frames",
                                     "-of", "json", str(output)]))
    streams = result["streams"]
    video = [s.get("nb_read_frames") for s in streams if s["codec_type"] == "video"]
    audio_frames = [s.get("nb_read_frames") for s in streams if s["codec_type"] == "audio"]
    ok = (len(streams) == 2 and video == ["3"] and len(audio_frames) == 1
          and str(audio_frames[0]).isdigit() and int(audio_frames[0]) > 0)
    return _result(ok, {"engine_allow": checks, "streams": streams,
                        "ffprobe": result["program_version"]["version"]}, limit)


def probe(cartridge):
    receiver = {"unharness": _harness, "cms": _cms, "media": _movie}.get(cartridge["id"])
    if receiver is None:
        return _unverified("この案件に対応する隔離試験はありません。")
    try:
        return receiver(cartridge)
    except (OSError, sqlite3.Error, subprocess.SubprocessError, ValueError, KeyError, wave.Error) as exc:
        return _unverified(f"隔離試験を完了できませんでした（{type(exc).__name__}）。")
