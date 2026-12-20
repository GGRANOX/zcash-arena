"""Local block producer for the regtest demo.

Mines one block every N seconds on a dedicated miner node. zcashd v6.20 can
abort when a block arrives while its wallet is building an Orchard
transaction (wallet anchor race), so before each block the miner waits until
no node has a z_sendmany operation running. Testnet and mainnet do not need this
file at all.
"""
import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from arena.wallet import ZcashRPC  # noqa: E402
from chainsync import relay_mempools, sync_all  # noqa: E402

interval = float(sys.argv[1]) if len(sys.argv) > 1 else 5
miner = ZcashRPC("http://127.0.0.1:18262", "arena", "regtest-only")
wallets = [ZcashRPC(f"http://127.0.0.1:{p}", "arena", "regtest-only") for p in (18232, 18242, 18252)]


def busy():
    for w in wallets:
        try:
            if any(op["status"] in ("queued", "executing") for op in w.call("z_getoperationstatus")):
                return True
        except Exception:
            return True  # node restarting: wait for it
    return False


while True:
    time.sleep(interval)
    quiet = 0
    while quiet < 3:  # three quiet checks in a row
        quiet = 0 if busy() else quiet + 1
        time.sleep(0.15)
    relay_mempools(miner, wallets)
    miner.call("generate", 1)
    sync_all(miner, wallets)
    print(f"[miner {time.strftime('%H:%M:%S')}] block {miner.call('getblockcount')}", flush=True)
