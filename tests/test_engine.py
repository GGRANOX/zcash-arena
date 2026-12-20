"""Unit tests for the arena engine, including cheating attempts.

Run: python3 -m unittest discover -s tests -v
"""

import unittest

from arena import protocol as P
from arena.byzantine import lie_about_winner
from arena.engine import Config, Engine, Note

ALICE = "uregtest1" + "a" * 100
BOB = "uregtest1" + "b" * 100
CAROL = "uregtest1" + "c" * 100
STAKE = 1_000_000  # 0.01 TAZ

_tx = 0


def note(memo, amount=0, height=10):
    global _tx
    _tx += 1
    return Note(txid=f"{_tx:064x}", outindex=0, amount_zat=amount, memo=memo, height=height)


def player(move):
    salt = P.new_salt()
    return move, salt, P.commitment(move, salt)


def join(eng, move, addr, height=10, stake=STAKE):
    m, s, c = player(move)
    eng.process_note(note(P.encode_join(c, addr), stake, height))
    return m, s, c


def reveal(eng, c, move, salt, height):
    eng.process_note(note(P.encode_reveal(c, move, salt), 0, height))


def settle_outputs(eng):
    (mid,) = eng.matches
    return {o["address"]: o for o in eng.actions[f"settle:{mid}"]["outputs"]}


class ProtocolTests(unittest.TestCase):
    def test_commitment_round_trip(self):
        m, s, c = player("rock")
        self.assertTrue(P.verify_reveal(c, "rock", s))
        self.assertFalse(P.verify_reveal(c, "paper", s))
        self.assertFalse(P.verify_reveal(c, "rock", P.new_salt()))

    def test_memo_fits_and_parses(self):
        m, s, c = player("paper")
        memo = P.encode_join(c, ALICE)
        self.assertLessEqual(len(memo.encode()), 512)
        self.assertEqual(P.parse(memo), P.Join(c, ALICE))
        self.assertEqual(P.parse(P.encode_reveal(c, m, s)), P.Reveal(c, m, s))

    def test_rules(self):
        self.assertEqual(P.winner("rock", "scissors"), "a")
        self.assertEqual(P.winner("rock", "paper"), "b")
        self.assertEqual(P.winner("paper", "paper"), "draw")

    def test_memo_hex_decoding(self):
        text = "ZARENA1 JOIN x"
        hexmemo = text.encode().hex() + "00" * (512 - len(text))
        self.assertEqual(P.decode_memo_hex(hexmemo), text)
        self.assertIsNone(P.decode_memo_hex("f6" + "00" * 511))

    def test_garbage_is_rejected(self):
        for bad in ["", "hello", "ZARENA1 JOIN short " + ALICE, "ZARENA1 REVEAL " + "0" * 64 + " lizard " + "0" * 64]:
            with self.assertRaises(P.ProtocolError):
                P.parse(bad)


class EngineTests(unittest.TestCase):
    def setUp(self):
        self.e = Engine(Config(reveal_window=10, join_timeout=30))

    def test_honest_match_winner_paid(self):
        am, as_, ac = join(self.e, "rock", ALICE, 10)
        bm, bs, bc = join(self.e, "scissors", BOB, 11)
        self.assertEqual(len(self.e.matches), 1)
        self.assertIn(f"notify:{next(iter(self.e.matches))}", self.e.actions)
        reveal(self.e, ac, am, as_, 12)
        reveal(self.e, bc, bm, bs, 13)
        out = settle_outputs(self.e)
        self.assertEqual(out[ALICE]["zat"], 2 * STAKE - 30_000)
        self.assertIn("WIN", out[ALICE]["memo"])
        self.assertEqual(out[BOB]["zat"], 0)
        self.assertIn("LOSE", out[BOB]["memo"])

    def test_draw_splits(self):
        am, as_, ac = join(self.e, "paper", ALICE, 10)
        bm, bs, bc = join(self.e, "paper", BOB, 10)
        reveal(self.e, ac, am, as_, 11)
        reveal(self.e, bc, bm, bs, 11)
        out = settle_outputs(self.e)
        self.assertEqual(out[ALICE]["zat"], STAKE - 15_000)
        self.assertEqual(out[BOB]["zat"], STAKE - 15_000)

    def test_wrong_reveal_is_rejected_and_honest_player_wins_by_forfeit(self):
        am, as_, ac = join(self.e, "rock", ALICE, 10)
        bm, bs, bc = join(self.e, "scissors", BOB, 10)
        reveal(self.e, ac, am, as_, 11)
        # Bob sees he would lose and tries to claim "paper" instead.
        reveal(self.e, bc, "paper", bs, 12)
        self.assertEqual(self.e.tickets[bc]["bad_reveals"], 1)
        self.assertIsNone(self.e.tickets[bc]["reveal"])
        self.e.tick(21)  # deadline is 20
        out = settle_outputs(self.e)
        self.assertIn("FORFEIT_WIN", out[ALICE]["memo"])
        self.assertEqual(out[ALICE]["zat"], 2 * STAKE - 30_000)

    def test_late_reveal_does_not_count(self):
        am, as_, ac = join(self.e, "rock", ALICE, 10)
        bm, bs, bc = join(self.e, "paper", BOB, 10)
        reveal(self.e, ac, am, as_, 11)
        reveal(self.e, bc, bm, bs, 21)  # one block after the deadline
        self.assertIsNone(self.e.tickets[bc]["reveal"])
        self.e.tick(21)
        out = settle_outputs(self.e)
        self.assertIn("FORFEIT_WIN", out[ALICE]["memo"])

    def test_reveal_on_deadline_block_counts(self):
        am, as_, ac = join(self.e, "rock", ALICE, 10)
        bm, bs, bc = join(self.e, "paper", BOB, 10)
        reveal(self.e, ac, am, as_, 20)
        reveal(self.e, bc, bm, bs, 20)
        out = settle_outputs(self.e)
        self.assertIn("WIN", out[BOB]["memo"])

    def test_timeout_without_any_reveal_refunds_both(self):
        join(self.e, "rock", ALICE, 10)
        join(self.e, "paper", BOB, 10)
        self.e.tick(20)
        self.assertEqual(next(iter(self.e.matches.values()))["status"], "open")
        self.e.tick(21)
        out = settle_outputs(self.e)
        self.assertIn("REFUND", out[ALICE]["memo"])
        self.assertEqual(out[BOB]["zat"], STAKE - 15_000)

    def test_replayed_note_is_processed_once(self):
        am, as_, ac = join(self.e, "rock", ALICE, 10)
        bm, bs, bc = join(self.e, "scissors", BOB, 10)
        n = note(P.encode_reveal(ac, am, as_), 0, 11)
        self.e.process_note(n)
        self.e.process_note(n)
        self.assertEqual(sum(1 for ev in self.e.events if ev["kind"] == "reveal"), 1)

    def test_replayed_reveal_in_new_tx_is_ignored(self):
        am, as_, ac = join(self.e, "rock", ALICE, 10)
        bm, bs, bc = join(self.e, "scissors", BOB, 10)
        reveal(self.e, ac, am, as_, 11)
        reveal(self.e, ac, am, as_, 12)
        self.assertTrue(any("second reveal" in ev["text"] for ev in self.e.events))
        reveal(self.e, bc, bm, bs, 12)
        self.assertEqual(len([a for a in self.e.actions if a.startswith("settle")]), 1)

    def test_reused_commitment_is_refunded_not_matched(self):
        am, as_, ac = join(self.e, "rock", ALICE, 10)
        self.e.process_note(note(P.encode_join(ac, CAROL), STAKE, 11))
        self.assertEqual(len(self.e.matches), 0)
        refunds = [a for a in self.e.actions.values() if a["kind"] == "refund"]
        self.assertEqual(len(refunds), 1)
        self.assertEqual(refunds[0]["outputs"][0]["address"], CAROL)

    def test_early_reveal_before_match_is_rejected(self):
        am, as_, ac = join(self.e, "rock", ALICE, 10)
        reveal(self.e, ac, am, as_, 11)
        self.assertIsNone(self.e.tickets[ac]["reveal"])

    def test_wrong_stake_refunded(self):
        m, s, c = player("rock")
        self.e.process_note(note(P.encode_join(c, ALICE), 123_456, 10))
        self.assertNotIn(c, self.e.tickets)
        (refund,) = self.e.pending_actions()
        self.assertEqual(refund["outputs"][0]["zat"], 123_456 - 15_000)

    def test_lonely_join_refunded_after_timeout(self):
        join(self.e, "rock", ALICE, 10)
        self.e.tick(40)
        self.assertEqual(len(self.e.pending_actions()), 0)
        self.e.tick(41)
        (refund,) = self.e.pending_actions()
        self.assertEqual(refund["outputs"][0]["address"], ALICE)

    def test_different_stakes_do_not_match(self):
        join(self.e, "rock", ALICE, 10, stake=1_000_000)
        join(self.e, "rock", BOB, 10, stake=100_000)
        self.assertEqual(len(self.e.matches), 0)

    def test_state_survives_restart_without_double_payout(self):
        am, as_, ac = join(self.e, "rock", ALICE, 10)
        bm, bs, bc = join(self.e, "scissors", BOB, 10)
        reveal(self.e, ac, am, as_, 11)
        reveal(self.e, bc, bm, bs, 11)
        for a in self.e.pending_actions():
            self.e.mark_sent(a["id"], "f" * 64)
        restored = Engine.from_json(self.e.to_json(), self.e.config)
        self.assertEqual(restored.pending_actions(), [])
        restored.tick(100)
        self.assertEqual(restored.pending_actions(), [])

    def test_public_view_hides_addresses_and_salts(self):
        am, as_, ac = join(self.e, "rock", ALICE, 10)
        bm, bs, bc = join(self.e, "scissors", BOB, 10)
        reveal(self.e, ac, am, as_, 11)
        text = str(self.e.public_view())
        self.assertNotIn(ALICE, text)
        self.assertNotIn(as_, text)

    def test_notes_from_before_the_arena_started_are_skipped(self):
        e = Engine(Config(), start_height=50)
        join(e, "rock", ALICE, 49)
        self.assertEqual(e.tickets, {})
        join(e, "rock", ALICE, 50)
        self.assertEqual(len(e.tickets), 1)

    def test_unrelated_payment_is_ignored(self):
        self.e.process_note(note("thanks for the coffee", 50_000, 10))
        self.assertEqual(self.e.pending_actions(), [])
        self.assertEqual(self.e.tickets, {})


class PlayerVerificationTests(unittest.TestCase):
    """Players check the arena's encrypted receipts themselves."""

    def play(self, a_move, b_move, reveal_a=True, reveal_b=True):
        e = Engine(Config(reveal_window=10))
        am, as_, ac = join(e, a_move, ALICE, 10)
        bm, bs, bc = join(e, b_move, BOB, 10)
        if reveal_a:
            reveal(e, ac, am, as_, 11)
        if reveal_b:
            reveal(e, bc, bm, bs, 11)
        e.tick(30)
        (mid,) = e.matches
        matched = {P.parse(o["memo"]).commit: P.parse(o["memo"]) for o in e.actions[f"notify:{mid}"]["outputs"]}
        return e, mid, matched, {ALICE: (am, ac), BOB: (bm, bc)}

    def check(self, settle, matched, players, on_time=True):
        problems = {}
        for o in settle["outputs"]:
            move, commit = players[o["address"]]
            res = P.parse(o["memo"])
            problems[o["address"]] = P.verify_result(move, STAKE, matched[commit], res, o["zat"], on_time)
        return problems

    def test_honest_receipts_verify(self):
        for a, b in [("rock", "scissors"), ("paper", "paper"), ("scissors", "rock")]:
            e, mid, matched, players = self.play(a, b)
            probs = self.check(e.actions[f"settle:{mid}"], matched, players)
            self.assertEqual(probs, {ALICE: [], BOB: []}, (a, b))

    def test_forfeit_receipts_verify(self):
        e, mid, matched, players = self.play("rock", "paper", reveal_b=False)
        settle = e.actions[f"settle:{mid}"]
        alice = next(o for o in settle["outputs"] if o["address"] == ALICE)
        bob = next(o for o in settle["outputs"] if o["address"] == BOB)
        self.assertEqual(P.verify_result("rock", STAKE, matched[players[ALICE][1]], P.parse(alice["memo"]), alice["zat"], True), [])
        self.assertEqual(P.verify_result("paper", STAKE, matched[players[BOB][1]], P.parse(bob["memo"]), bob["zat"], False), [])

    def test_lying_arena_is_caught_by_the_real_winner(self):
        e, mid, matched, players = self.play("rock", "scissors")
        forged = lie_about_winner(e.actions[f"settle:{mid}"])
        probs = self.check(forged, matched, players)
        self.assertTrue(any("does not match the opponent commitment" in p for p in probs[ALICE]))

    def test_forfeit_claim_against_on_time_reveal_is_caught(self):
        e, mid, matched, players = self.play("rock", "scissors", reveal_a=False)
        bob_commit = players[BOB][1]
        fake = P.Result(players[ALICE][1], mid, "FORFEIT_LOSE", "scissors", "0" * 64, "x")
        probs = P.verify_result("rock", STAKE, matched[players[ALICE][1]], fake, 0, revealed_on_time=True)
        self.assertTrue(any("mined before the deadline" in p for p in probs))
        self.assertNotEqual(bob_commit, players[ALICE][1])

    def test_short_payout_is_caught(self):
        e, mid, matched, players = self.play("rock", "scissors")
        alice = next(o for o in e.actions[f"settle:{mid}"]["outputs"] if o["address"] == ALICE)
        probs = P.verify_result("rock", STAKE, matched[players[ALICE][1]], P.parse(alice["memo"]), alice["zat"] - 1, True)
        self.assertTrue(any("rules say" in p for p in probs))


if __name__ == "__main__":
    unittest.main()
