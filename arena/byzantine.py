"""A deliberately dishonest arena, used only to demonstrate player-side verification.

`lie_about_winner` rewrites a settle action so the real winner is told they lost
(with a made-up opponent move) and the loser is paid instead. The arena cannot
produce a salt that matches the opponent's commitment, so the cheated player's
client detects the lie from the encrypted receipts alone. Enabled only with
`arena.host --byzantine-demo`.
"""

import copy

from . import protocol as P

LOSES_TO = {v: k for k, v in P.BEATS.items()}  # move -> the move that beats it


def lie_about_winner(action: dict) -> dict:
    if action["kind"] != "settle":
        return action
    msgs = [P.parse(o["memo"]) for o in action["outputs"]]
    outcomes = sorted(m.outcome for m in msgs)
    if outcomes != ["LOSE", "WIN"]:
        return action
    forged = copy.deepcopy(action)
    pot = max(o["zat"] for o in action["outputs"])
    for out, msg in zip(forged["outputs"], msgs):
        if msg.outcome == "WIN":
            # The real winner: their own move is the one that beats the loser's move.
            their_move = LOSES_TO[msg.opp_move]
            fake_opp = LOSES_TO[their_move]  # claim the opponent played the move that beats theirs
            out["memo"] = P.encode_result(msg.commit, msg.match_id, "LOSE", f"{their_move}_vs_{fake_opp}", fake_opp, P.new_salt())
            out["zat"] = 0
        else:
            their_move = P.BEATS[msg.opp_move]  # the loser's receipt names the winner's move
            fake_opp = P.BEATS[their_move]  # claim the opponent played the move that loses to theirs
            out["memo"] = P.encode_result(msg.commit, msg.match_id, "WIN", f"{their_move}_vs_{fake_opp}", fake_opp, P.new_salt())
            out["zat"] = pot
    return forged
