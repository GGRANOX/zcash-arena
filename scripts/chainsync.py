"""Push the miner's blocks to the other regtest nodes with submitblock.

zcashd regtest nodes started together sometimes never start header sync with
each other (all peers report synced_headers -1). Relaying blocks explicitly
keeps the four local nodes on the same chain. Regtest demo helper only.
"""


def sync_all(miner, nodes):
    tip = int(miner.call("getblockcount"))
    for node in nodes:
        h = int(node.call("getblockcount"))
        while h < tip:
            h += 1
            raw = miner.call("getblock", miner.call("getblockhash", h), 0)
            res = node.call("submitblock", raw)
            if res not in (None, "duplicate", "inconclusive"):
                raise RuntimeError(f"submitblock at height {h}: {res}")


def relay_mempools(miner, nodes):
    """Copy wallet transactions waiting in the other nodes' mempools to the miner."""
    have = set(miner.call("getrawmempool"))
    for node in nodes:
        for txid in node.call("getrawmempool"):
            if txid not in have:
                try:
                    miner.call("sendrawtransaction", node.call("getrawtransaction", txid))
                except Exception as exc:  # noqa: BLE001 - already known / conflicting
                    if "already" not in str(exc):
                        print(f"relay {txid[:12]}: {exc}", flush=True)
                have.add(txid)
