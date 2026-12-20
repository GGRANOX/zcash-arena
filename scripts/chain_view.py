"""Show what an outside node sees of the first JOIN transaction of the demo.

Reads the txid from the arena ledger and decodes the raw transaction on the
miner node, which holds none of the game's keys.
"""
import json
import sys
from pathlib import Path

sys.path.insert(0, str(Path(__file__).resolve().parent.parent))
from arena.wallet import ZcashRPC  # noqa: E402

out = Path(sys.argv[1] if len(sys.argv) > 1 else "demo-out")
state = json.loads((out / "arena-state.json").read_text())
first = min(state["tickets"].values(), key=lambda t: t["join_height"])
txid = first["join_txid"]
miner = ZcashRPC("http://127.0.0.1:18262", "arena", "regtest-only")
tx = miner.call("getrawtransaction", txid, 1, miner.call("getblockhash", first["join_height"]))
orchard = tx.get("orchard", {})
actions = orchard.get("actions", [])
lines = [
    f"$ zcash-cli getrawtransaction {txid[:16]}… 1 <blockhash>   # node outside the game",
    f'  "txid": "{txid[:32]}…"',
    f'  "vin": {len(tx["vin"])} transparent inputs,  "vout": {len(tx["vout"])} transparent outputs',
    f'  "vShieldedSpend": {len(tx.get("vShieldedSpend", []))},  "vShieldedOutput": {len(tx.get("vShieldedOutput", []))}   (no Sapling)',
    f'  "orchard": {len(actions)} actions,  "valueBalance": {orchard.get("valueBalance")}   (only the network fee is public)',
]
if actions:
    a = actions[0]
    lines.append(f'  "nullifier": "{a["nullifier"][:40]}…"')
    lines.append(f'  "encCiphertext": "{a["encCiphertext"][:40]}…"   (stake, memo, address: encrypted)')
lines.append("")
lines.append("  Not visible: the stake (0.01), the commitment, who paid, who received.")
(out / "chain-view.txt").write_text("\n".join(lines) + "\n")
print("\n".join(lines))
