"""Create one Orchard account per wallet and fund the arena and both players with regtest coins."""

import sys
import time
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))

from arena.wallet import ZcashdWallet, ZcashRPC  # noqa: E402
from chainsync import sync_all  # noqa: E402

NODES = {"miner": 18262, "arena": 18232, "alice": 18242, "bob": 18252}
rpc = {n: ZcashRPC(f"http://127.0.0.1:{p}", "arena", "regtest-only") for n, p in NODES.items()}

for n, r in rpc.items():
    if not r.call("z_listaccounts"):
        r.call("z_getnewaccount")
wallets = {n: ZcashdWallet(r, 0) for n, r in rpc.items()}
for n, w in wallets.items():
    print(f"{n:6} {w.address()[:28]}…")

# Wait for peers to connect so blocks propagate.
for _ in range(60):
    if all(len(r.call("getpeerinfo")) >= 3 for r in rpc.values()):
        break
    time.sleep(1)

miner = rpc["miner"]
miner.call("generate", 110)
others = [r for n, r in rpc.items() if n != "miner"]
sync_all(miner, others)
op = miner.call("z_shieldcoinbase", "*", wallets["miner"].address(), None, 100, None, "AllowLinkingAccountAddresses")
while True:
    res = miner.call("z_getoperationresult", [op["opid"]])
    if res:
        assert res[0]["status"] == "success", res
        break
    time.sleep(0.5)
miner.call("generate", 1)
sync_all(miner, others)
time.sleep(2)
# Give the arena a float of 1 TAZ and each player 1 TAZ, shielded Orchard to Orchard.
wallets["miner"].send([(wallets["arena"].address(), 100_000_000, "faucet: arena float"),
                       (wallets["alice"].address(), 100_000_000, "faucet: welcome alice"),
                       (wallets["bob"].address(), 100_000_000, "faucet: welcome bob")])
miner.call("generate", 1)
sync_all(miner, others)
time.sleep(3)
for n, w in wallets.items():
    print(f"{n:6} balance {w.balance_zat() / 1e8:.8f} TAZ, height {w.height()}")
