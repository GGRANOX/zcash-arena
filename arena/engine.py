"""Arena state machine.

The engine is deterministic: feed it the arena wallet's received notes in chain
order plus the confirmed chain height, and it produces the same matches and
payout actions every time. It never talks to the network itself; the host
loop (host.py) executes the actions it emits and reports the txids back.
"""

from __future__ import annotations

import hashlib
import json
from dataclasses import dataclass, field

from . import protocol as P


@dataclass(frozen=True)
class Note:
    """One shielded output received by the arena wallet."""

    txid: str
    outindex: int
    amount_zat: int
    memo: str | None
    height: int

    @property
    def id(self) -> str:
        return f"{self.txid}:{self.outindex}"


@dataclass
class Config:
    stakes_zat: tuple[int, ...] = (100_000, 1_000_000)  # 0.001 and 0.01 TAZ
    reveal_window: int = 10  # blocks after MATCHED during which reveals count
    join_timeout: int = 30  # blocks a lone JOIN waits before it is refunded
    match_fee_zat: int = P.MATCH_FEE_ZAT  # covers the arena's two transactions per match
    refund_fee_zat: int = P.REFUND_FEE_ZAT  # covers one refund transaction


@dataclass
class Engine:
    config: Config = field(default_factory=Config)
    seen: set = field(default_factory=set)
    tickets: dict = field(default_factory=dict)  # commit -> ticket dict
    matches: dict = field(default_factory=dict)  # match_id -> match dict
    queue: dict = field(default_factory=dict)  # stake -> [commit, ...]
    actions: dict = field(default_factory=dict)  # action_id -> action dict
    events: list = field(default_factory=list)
    height: int = 0
    start_height: int = 0  # notes mined below this height belong to an earlier arena and are skipped

    # ------------------------------------------------------------------ input

    def process_note(self, note: Note) -> None:
        """Handle one received note. Notes already seen are ignored (replay-safe)."""
        if note.id in self.seen:
            return
        self.seen.add(note.id)
        if note.height < self.start_height:
            return
        try:
            msg = P.parse(note.memo)
        except P.ProtocolError as exc:
            if note.memo and note.memo.startswith(P.TAG):
                self._log(note.height, "ignored", f"note {note.id[:12]} rejected: {exc}")
            return
        if isinstance(msg, P.Join):
            self._on_join(note, msg)
        elif isinstance(msg, P.Reveal):
            self._on_reveal(note, msg)
        else:
            self._log(note.height, "ignored", f"{type(msg).__name__} is not accepted from players")

    def tick(self, confirmed_height: int) -> None:
        """Advance time: settle expired matches and refund stale joins."""
        self.height = max(self.height, confirmed_height)
        for match_id, m in sorted(self.matches.items(), key=lambda kv: kv[1]["height"]):
            if m["status"] == "open" and confirmed_height > m["deadline"]:
                self._settle(match_id, reason="deadline", height=confirmed_height)
        for stake, waiting in self.queue.items():
            for commit in list(waiting):
                t = self.tickets[commit]
                if confirmed_height - t["join_height"] > self.config.join_timeout:
                    waiting.remove(commit)
                    t["status"] = "refunded"
                    self._refund(commit, t["payout"], t["stake"], "no_opponent_in_time", confirmed_height)

    # ---------------------------------------------------------------- joins

    def _on_join(self, note: Note, msg: P.Join) -> None:
        c = msg.commit
        if c in self.tickets:
            self._log(note.height, "rejected", f"duplicate commitment {c[:10]}… refunded (replay protection)")
            self._refund(f"dup:{note.id}", msg.payout_address, note.amount_zat, "duplicate_commitment", note.height, commit=c)
            return
        if note.amount_zat not in self.config.stakes_zat:
            self._log(note.height, "rejected", f"stake {P.zec(note.amount_zat)} not allowed, refunded")
            self._refund(f"stake:{note.id}", msg.payout_address, note.amount_zat, "stake_not_allowed", note.height, commit=c)
            return
        self.tickets[c] = {
            "commit": c,
            "stake": note.amount_zat,
            "payout": msg.payout_address,
            "join_txid": note.txid,
            "join_height": note.height,
            "status": "waiting",
            "match_id": None,
            "reveal": None,
            "bad_reveals": 0,
        }
        self._log(note.height, "join", f"commitment {c[:10]}… joined with {P.zec(note.amount_zat)} TAZ")
        waiting = self.queue.setdefault(note.amount_zat, [])
        if waiting:
            other = waiting.pop(0)
            self._create_match(other, c, note.height)
        else:
            waiting.append(c)

    def _create_match(self, a: str, b: str, height: int) -> None:
        match_id = hashlib.sha256(f"{a}{b}".encode()).hexdigest()[:16]
        deadline = height + self.config.reveal_window
        stake = self.tickets[a]["stake"]
        self.matches[match_id] = {
            "id": match_id,
            "a": a,
            "b": b,
            "stake": stake,
            "height": height,
            "deadline": deadline,
            "status": "open",
            "outcome": None,
            "moves": {},
        }
        for c in (a, b):
            t = self.tickets[c]
            t["status"] = "matched"
            t["match_id"] = match_id
        self._action(
            f"notify:{match_id}",
            "notify",
            [
                (self.tickets[a]["payout"], 0, P.encode_matched(a, match_id, deadline, b)),
                (self.tickets[b]["payout"], 0, P.encode_matched(b, match_id, deadline, a)),
            ],
        )
        self._log(height, "match", f"match {match_id} created, reveals accepted until block {deadline}")

    # -------------------------------------------------------------- reveals

    def _on_reveal(self, note: Note, msg: P.Reveal) -> None:
        t = self.tickets.get(msg.commit)
        if t is None:
            self._log(note.height, "rejected", f"reveal for unknown commitment {msg.commit[:10]}…")
            return
        if t["match_id"] is None:
            self._log(note.height, "rejected", f"reveal for {msg.commit[:10]}… before it was matched")
            return
        m = self.matches[t["match_id"]]
        if note.height < m["height"]:
            self._log(note.height, "rejected", "reveal mined before the match existed")
            return
        if note.height > m["deadline"]:
            self._log(note.height, "rejected", f"late reveal for {msg.commit[:10]}… at block {note.height}, deadline was {m['deadline']}")
            return
        if m["status"] != "open":
            self._log(note.height, "rejected", f"reveal after match {m['id']} was settled")
            return
        if t["reveal"] is not None:
            self._log(note.height, "rejected", f"second reveal for {msg.commit[:10]}… ignored")
            return
        if not P.verify_reveal(msg.commit, msg.move, msg.salt):
            t["bad_reveals"] += 1
            self._log(note.height, "cheat", f"reveal for {msg.commit[:10]}… does not match the commitment")
            return
        t["reveal"] = {"move": msg.move, "salt": msg.salt, "txid": note.txid, "height": note.height}
        m["moves"][msg.commit] = msg.move
        self._log(note.height, "reveal", f"{msg.commit[:10]}… revealed {msg.move}, hash verified")
        if all(self.tickets[c]["reveal"] for c in (m["a"], m["b"])):
            self._settle(m["id"], reason="both_revealed", height=note.height)

    # ------------------------------------------------------------- settling

    def _settle(self, match_id: str, reason: str, height: int) -> None:
        m = self.matches[match_id]
        a, b = m["a"], m["b"]
        ta, tb = self.tickets[a], self.tickets[b]
        pot = 2 * m["stake"] - self.config.match_fee_zat
        half = m["stake"] - self.config.match_fee_zat // 2
        ra, rb = ta["reveal"], tb["reveal"]
        # Each RESULT receipt carries the opponent's reveal so the player can verify it.
        opp_of = {a: (rb["move"], rb["salt"]) if rb else ("-", "-"), b: (ra["move"], ra["salt"]) if ra else ("-", "-")}

        own = {a: ra["move"] if ra else None, b: rb["move"] if rb else None}

        def result(c, outcome, detail):
            if own[c] and opp_of[c][0] != "-":
                detail = f"{own[c]}_vs_{opp_of[c][0]}"  # from the recipient's point of view
            return P.encode_result(c, match_id, outcome, detail, *opp_of[c])

        outputs = []
        if ra and rb:
            w = P.winner(ra["move"], rb["move"])
            detail = f"{ra['move']}_vs_{rb['move']}"
            if w == "draw":
                m["outcome"] = "draw"
                outputs += [
                    (ta["payout"], half, result(a, "DRAW", detail)),
                    (tb["payout"], half, result(b, "DRAW", detail)),
                ]
            else:
                win, lose = (a, b) if w == "a" else (b, a)
                m["outcome"] = f"{'A' if w == 'a' else 'B'} wins"
                outputs += [
                    (self.tickets[win]["payout"], pot, result(win, "WIN", detail)),
                    (self.tickets[lose]["payout"], 0, result(lose, "LOSE", detail)),
                ]
        elif ra or rb:
            win, lose = (a, b) if ra else (b, a)
            m["outcome"] = f"{'A' if ra else 'B'} wins by forfeit"
            outputs += [
                (self.tickets[win]["payout"], pot, result(win, "FORFEIT_WIN", "opponent_had_no_valid_reveal_in_time")),
                (self.tickets[lose]["payout"], 0, result(lose, "FORFEIT_LOSE", "no_valid_reveal_before_deadline")),
            ]
        else:
            m["outcome"] = "no reveals, both refunded"
            outputs += [
                (ta["payout"], half, result(a, "REFUND", "nobody_revealed")),
                (tb["payout"], half, result(b, "REFUND", "nobody_revealed")),
            ]
        m["status"] = "settled"
        m["settle_reason"] = reason
        for t in (ta, tb):
            t["status"] = "settled"
        self._action(f"settle:{match_id}", "settle", outputs)
        m["settled_height"] = height
        self._log(height, "settle", f"match {match_id}: {m['outcome']} ({reason.replace('_', ' ')})")

    def _refund(self, key: str, address: str, amount: int, why: str, height: int, commit: str = "-") -> None:
        value = amount - self.config.refund_fee_zat
        if value <= 0:
            self._log(height, "ignored", f"refund for {key[:16]} skipped: amount below fee")
            return
        self._action(f"refund:{key}", "refund", [(address, value, P.encode_result(commit, "-", "REFUND", why))])

    # -------------------------------------------------------------- actions

    def _action(self, action_id: str, kind: str, outputs: list) -> None:
        if action_id in self.actions:
            return
        self.actions[action_id] = {
            "id": action_id,
            "kind": kind,
            "outputs": [{"address": a, "zat": z, "memo": memo} for a, z, memo in outputs],
            "status": "pending",
            "txid": None,
        }

    def pending_actions(self) -> list:
        return [a for a in self.actions.values() if a["status"] == "pending"]

    def mark_sent(self, action_id: str, txid: str) -> None:
        a = self.actions[action_id]
        a["status"] = "sent"
        a["txid"] = txid
        self._log(self.height, "payout", f"{a['kind']} {action_id.split(':')[1][:16]} sent in tx {txid[:12]}…")

    # ----------------------------------------------------------- utilities

    def _log(self, height: int, kind: str, text: str) -> None:
        self.events.append({"height": height, "kind": kind, "text": text})

    def to_json(self) -> str:
        return json.dumps(
            {
                "seen": sorted(self.seen),
                "tickets": self.tickets,
                "matches": self.matches,
                "queue": {str(k): v for k, v in self.queue.items()},
                "actions": self.actions,
                "events": self.events,
                "height": self.height,
                "start_height": self.start_height,
            },
            indent=1,
        )

    @classmethod
    def from_json(cls, text: str, config: Config | None = None) -> "Engine":
        d = json.loads(text)
        e = cls(config or Config())
        e.seen = set(d["seen"])
        e.tickets = d["tickets"]
        e.matches = d["matches"]
        e.queue = {int(k): v for k, v in d["queue"].items()}
        e.actions = d["actions"]
        e.events = d["events"]
        e.height = d["height"]
        e.start_height = d.get("start_height", 0)
        return e

    def public_view(self) -> dict:
        """State safe to show publicly: no payout addresses, no salts."""
        matches = []
        for m in sorted(self.matches.values(), key=lambda m: m["height"], reverse=True):
            row = {k: m[k] for k in ("id", "stake", "height", "deadline", "status", "outcome")}
            row["players"] = []
            for side in ("a", "b"):
                t = self.tickets[m[side]]
                row["players"].append(
                    {
                        "commit": m[side],
                        "revealed": t["reveal"]["move"] if t["reveal"] else None,
                        "bad_reveals": t["bad_reveals"],
                    }
                )
            act = self.actions.get(f"settle:{m['id']}")
            row["settle_txid"] = act["txid"] if act else None
            notify = self.actions.get(f"notify:{m['id']}")
            row["notify_txid"] = notify["txid"] if notify else None
            matches.append(row)
        waiting = [{"commit": c, "stake": s} for s, cs in self.queue.items() for c in cs]
        return {"height": self.height, "matches": matches, "waiting": waiting, "events": self.events[-60:]}
