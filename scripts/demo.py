"""Run the recorded demo on the local regtest network.

Starts the miner and the arena host, then plays scripted matches between two
real wallets. Every line printed by every process is echoed and saved with
its timestamp to demo-log.jsonl, which scripts/render_video.py turns into the
demo video. Nothing is simulated: each line is real program output.

  bash scripts/regtest_up.sh
  ARENA_RPC_PASSWORD=regtest-only python3 scripts/demo.py
"""

import json
import os
import subprocess
import sys
import threading
import time
import urllib.request
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
OUT = Path(os.environ.get("DEMO_OUT", ROOT / "demo-out"))
OUT.mkdir(exist_ok=True)
ENV = {**os.environ, "ARENA_RPC_PASSWORD": "regtest-only", "ZARENA_HOME": str(OUT / "players"), "PYTHONUNBUFFERED": "1"}
RPC = {"alice": "http://127.0.0.1:18242", "bob": "http://127.0.0.1:18252"}
T0 = time.time()
log = open(OUT / "demo-log.jsonl", "w")
lock = threading.Lock()


def record(pane, text):
    with lock:
        log.write(json.dumps({"t": round(time.time() - T0, 2), "pane": pane, "text": text}) + "\n")
        log.flush()
        print(f"{pane:>6} | {text}", flush=True)


def pump(proc, pane):
    for line in proc.stdout:
        line = line.rstrip()
        if line:
            record(pane, line)


def start(args, pane):
    p = subprocess.Popen(args, cwd=ROOT, env=ENV, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    threading.Thread(target=pump, args=(p, pane), daemon=True).start()
    return p


def player(name, *args):
    return start([sys.executable, "-m", "arena.player", "--name", name, "--rpc", RPC[name], *args], name)


def run_match(title, alice_move, bob_move, alice_cheat="none", bob_cheat="none"):
    record("scene", title)
    for name, move in (("alice", alice_move), ("bob", bob_move)):
        record(name, f"$ arena-player join --stake 0.01 --move {move}")
        player(name, "join", "--arena", arena, "--stake", "0.01", "--move", move).wait()
    procs = []
    for name, cheat in (("alice", alice_cheat), ("bob", bob_cheat)):
        flag = f" --cheat {cheat}" if cheat != "none" else ""
        record(name, f"$ arena-player auto{flag}")
        procs.append(player(name, "auto", "--cheat", cheat, "--timeout", "240"))
    for p in procs:
        p.wait()
    time.sleep(4)
    for f in (OUT / "players").glob("*.json"):
        f.unlink()


for f in (OUT / "players").glob("*.json") if (OUT / "players").exists() else []:
    f.unlink()
state = OUT / "arena-state.json"
if state.exists():
    state.unlink()
miner = start([sys.executable, "scripts/miner.py", "4"], "chain")


def start_host(*extra):
    return start(
        [sys.executable, "-m", "arena.host", "--rpc", "http://127.0.0.1:18232", "--state", str(state),
         "--http", "127.0.0.1:8080", "--reveal-window", "6", "--poll", "1.5", *extra],
        "arena",
    )


host = start_host()
for _ in range(30):
    try:
        with urllib.request.build_opener(urllib.request.ProxyHandler({})).open("http://127.0.0.1:8080/api/state") as r:
            arena = json.load(r)["arena_address"]
            break
    except OSError:
        time.sleep(1)
time.sleep(2)

run_match("Match 1: honest game", "rock", "scissors")
run_match("Match 2: Bob tries to change his move after committing", "rock", "scissors", bob_cheat="wrong-move")
# Match 3: restart the same arena (same ledger) in dishonest demo mode.
host.terminate()
host.wait()
time.sleep(1)
host = start_host("--byzantine-demo")
time.sleep(4)
run_match("Match 3: a dishonest arena lies about the winner", "rock", "scissors")
record("scene", "end")
time.sleep(2)
for p in (host, miner):
    p.terminate()
