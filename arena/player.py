"""Player client.

  python3 -m arena.player --name alice --rpc http://127.0.0.1:18242 join --arena <UA> --stake 0.01 --move rock
  python3 -m arena.player --name alice --rpc http://127.0.0.1:18242 auto

The secret salt never leaves this machine until the reveal. It is stored in
~/.zarena/<name>.json with file mode 0600.

--cheat exists only to demonstrate that the arena rejects cheating:
  wrong-move  reveal a different move than the one committed
  no-reveal   never reveal
  late        reveal only after the deadline has passed
"""

from __future__ import annotations

import argparse
import json
import os
import secrets
import time
from pathlib import Path

from . import protocol as P
from .wallet import ZcashdWallet, ZcashRPC

STATE_DIR = Path(os.environ.get("ZARENA_HOME", Path.home() / ".zarena"))


class Player:
    def __init__(self, name: str, wallet: ZcashdWallet):
        self.name = name
        self.wallet = wallet
        self.path = STATE_DIR / f"{name}.json"
        self.state = json.loads(self.path.read_text()) if self.path.exists() else {"tickets": {}, "seen": []}

    def say(self, text: str) -> None:
        print(f"[{self.name} {time.strftime('%H:%M:%S')}] {text}", flush=True)

    def save(self) -> None:
        STATE_DIR.mkdir(parents=True, exist_ok=True)
        tmp = self.path.with_suffix(".tmp")
        tmp.write_text(json.dumps(self.state, indent=1))
        os.chmod(tmp, 0o600)
        tmp.replace(self.path)

    # ---------------------------------------------------------------- join

    def join(self, arena: str, stake_zec: str, move: str) -> str:
        if move == "random":
            move = secrets.choice(P.MOVES)
        salt = P.new_salt()
        commit = P.commitment(move, salt)
        stake = P.zat(stake_zec)
        # Store the secret before anything leaves the machine.
        self.state["tickets"][commit] = {
            "move": move, "salt": salt, "stake": stake, "arena": arena, "status": "joining",
            "match_id": None, "deadline": None, "result": None,
        }
        self.save()
        self.say(f"my move: {move.upper()} (kept secret)")
        self.say(f"commitment = sha256(move|salt) = {commit[:16]}…")
        memo = P.encode_join(commit, self.wallet.address())
        txid = self.wallet.send([(arena, stake, memo)])
        self.state["tickets"][commit].update(status="joined", join_txid=txid)
        self.save()
        self.say(f"JOIN sent: {P.zec(stake)} TAZ + commitment in a shielded memo, tx {txid[:12]}…")
        return commit

    # ---------------------------------------------------------------- auto

    def auto(self, cheat: str = "none", poll: float = 2.0, timeout: float = 900) -> None:
        end = time.time() + timeout
        while time.time() < end:
            height = self.wallet.height()
            for note in self.wallet.received_notes(minconf=1):
                if note.id in self.state["seen"]:
                    continue
                self.state["seen"].append(note.id)
                try:
                    msg = P.parse(note.memo)
                except P.ProtocolError:
                    continue
                t = self.state["tickets"].get(msg.commit)
                if t is None:
                    continue
                if isinstance(msg, P.Matched) and t["status"] == "joined":
                    t.update(status="matched", match_id=msg.match_id, deadline=msg.deadline,
                             matched_memo=note.memo, matched_txid=note.txid)
                    self.say(f"MATCHED in match {msg.match_id} vs commitment {msg.opponent[:10]}…: "
                             f"my reveal must be mined by block {msg.deadline}")
                elif isinstance(msg, P.Result):
                    t.update(status="done", result=msg.outcome, result_memo=note.memo, result_txid=note.txid)
                    paid = f" and received {P.zec(note.amount_zat)} TAZ" if note.amount_zat else ""
                    self.say(f"RESULT: {msg.outcome} ({msg.detail.replace('_', ' ')}){paid}, tx {note.txid[:12]}…")
                    self._verify(t, msg, note.amount_zat)
                self.save()
            for commit, t in self.state["tickets"].items():
                if t["status"] == "matched":
                    self._maybe_reveal(commit, t, height, cheat)
            if self.state["tickets"] and all(t["status"] == "done" for t in self.state["tickets"].values()):
                return
            time.sleep(poll)
        self.say("stopped waiting (timeout)")

    def _reveal_height(self, txid: str | None) -> int | None:
        if not txid:
            return None
        try:
            tx = self.wallet.rpc.call("gettransaction", txid)
            if tx.get("blockhash"):
                return int(self.wallet.rpc.call("getblock", tx["blockhash"], 1)["height"])
        except Exception:  # noqa: BLE001 - verification is best effort about my own tx
            return None
        return None

    def _verify(self, t: dict, result: P.Result, received: int) -> None:
        """Check the arena's receipts myself: no trust in the arena's word."""
        if not t.get("matched_memo"):
            self.say("cannot verify: no MATCHED receipt stored")
            return
        matched = P.parse(t["matched_memo"])
        h = self._reveal_height(t.get("reveal_txid"))
        on_time = None if t.get("reveal_txid") and h is None else (h is not None and h <= t["deadline"] and t.get("reveal_honest", True))
        problems = P.verify_result(t["move"], t["stake"], matched, result, received, on_time)
        t["verified"] = not problems
        if problems:
            for p in problems:
                self.say(f"ARENA CHEATED: {p}")
            self.say(f"evidence kept: MATCHED tx {t['matched_txid'][:12]}…, RESULT tx {t['result_txid'][:12]}… "
                     "(disclose with this wallet's viewing key)")
        elif result.opp_move != "-":
            self.say(f"VERIFIED: opponent revealed {result.opp_move}, sha256 matches their commitment, "
                     f"{t['move']} vs {result.opp_move} is {result.outcome}, payout {P.zec(received)} is correct")
        else:
            self.say(f"VERIFIED: {result.outcome} is consistent with my reveal and the payout {P.zec(received)} is correct")
        self.save()

    def _maybe_reveal(self, commit: str, t: dict, height: int, cheat: str) -> None:
        if cheat == "no-reveal":
            if not t.get("announced"):
                self.say("CHEAT: I will not reveal (hoping to stall the match)")
                t["announced"] = True
                self.save()
            return
        if cheat == "late" and height <= t["deadline"] + 1:
            if not t.get("announced"):
                self.say(f"CHEAT: waiting until after block {t['deadline']} to reveal")
                t["announced"] = True
                self.save()
            return
        move = t["move"]
        if cheat == "wrong-move":
            move = next(m for m in P.MOVES if P.BEATS[m] != t["move"] and m != t["move"])
            self.say(f"CHEAT: I committed {t['move'].upper()} but now claim {move.upper()}")
        txid = self.wallet.send([(t["arena"], 0, P.encode_reveal(commit, move, t["salt"]))])
        t["status"] = "revealed"
        t["reveal_txid"] = txid
        t["reveal_honest"] = cheat == "none"
        self.save()
        self.say(f"REVEAL sent: {move.upper()} + salt, tx {txid[:12]}…")


def main() -> None:
    ap = argparse.ArgumentParser(description="Zcash Arena player")
    ap.add_argument("--name", required=True)
    ap.add_argument("--rpc", required=True)
    ap.add_argument("--rpc-user", default=os.environ.get("ARENA_RPC_USER", "arena"))
    ap.add_argument("--rpc-password", default=os.environ.get("ARENA_RPC_PASSWORD", ""))
    ap.add_argument("--account", type=int, default=0)
    sub = ap.add_subparsers(dest="cmd", required=True)
    j = sub.add_parser("join")
    j.add_argument("--arena", required=True, help="arena unified address")
    j.add_argument("--stake", default="0.01")
    j.add_argument("--move", default="random", choices=[*P.MOVES, "random"])
    a = sub.add_parser("auto")
    a.add_argument("--cheat", default="none", choices=["none", "wrong-move", "no-reveal", "late"])
    a.add_argument("--timeout", type=float, default=900)
    sub.add_parser("status")
    args = ap.parse_args()

    wallet = ZcashdWallet(ZcashRPC(args.rpc, args.rpc_user, args.rpc_password), args.account)
    p = Player(args.name, wallet)
    if args.cmd == "join":
        p.join(args.arena, args.stake, args.move)
    elif args.cmd == "auto":
        p.auto(args.cheat, timeout=args.timeout)
    else:
        for c, t in p.state["tickets"].items():
            print(c[:16], t["status"], t.get("result"))


if __name__ == "__main__":
    main()
