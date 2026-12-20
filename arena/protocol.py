"""Zcash Arena wire protocol.

Every message travels as the memo of a shielded (Orchard) Zcash transaction.
Memos are UTF-8 text, at most 512 bytes, space separated, prefixed with the
protocol tag so the arena ignores unrelated payments.

Player -> arena
  ZARENA1 JOIN <commitment> <payout_address>        (amount = stake)
  ZARENA1 REVEAL <commitment> <move> <salt>         (amount = 0)

Arena -> player (encrypted receipts the player can check on their own)
  ZARENA1 MATCHED <commitment> <match_id> <deadline_height> <opponent_commitment>
  ZARENA1 RESULT <commitment> <match_id> <outcome> <opponent_move|-> <opponent_salt|-> <detail>
  outcome: WIN | LOSE | DRAW | FORFEIT_WIN | FORFEIT_LOSE | REFUND

The RESULT memo carries the opponent's revealed move and salt, so every
player can recompute sha256 against the opponent commitment received in
MATCHED, recompute the winner and check the payout amount (verify_result).
An arena that lies about the opponent's move would have to break SHA-256.

commitment = sha256("ZARENA1|" + move + "|" + salt_hex)   (hex, 64 chars)
salt       = 32 random bytes, hex encoded (64 chars)
"""

from __future__ import annotations

import hashlib
import hmac
import re
import secrets
from dataclasses import dataclass

TAG = "ZARENA1"
MOVES = ("rock", "paper", "scissors")
BEATS = {"rock": "scissors", "paper": "rock", "scissors": "paper"}
MEMO_MAX_BYTES = 512
MATCH_FEE_ZAT = 30_000  # covers the arena's two transactions per match (ZIP-317)
REFUND_FEE_ZAT = 15_000  # covers one refund transaction

_HEX64 = re.compile(r"^[0-9a-f]{64}$")
# Unified / Sapling / transparent address prefixes for mainnet, testnet and regtest.
_ADDR = re.compile(r"^(u1|utest1|uregtest1|zs1|ztestsapling1|zregtestsapling1)[0-9a-z]{20,500}$")


class ProtocolError(ValueError):
    """Raised when a memo is not a valid arena message."""


def new_salt() -> str:
    return secrets.token_hex(32)


def commitment(move: str, salt_hex: str) -> str:
    if move not in MOVES:
        raise ProtocolError(f"unknown move {move!r}")
    if not _HEX64.match(salt_hex):
        raise ProtocolError("salt must be 64 lowercase hex chars")
    return hashlib.sha256(f"{TAG}|{move}|{salt_hex}".encode()).hexdigest()


def verify_reveal(commit_hex: str, move: str, salt_hex: str) -> bool:
    try:
        expected = commitment(move, salt_hex)
    except ProtocolError:
        return False
    return hmac.compare_digest(expected, commit_hex)


def winner(move_a: str, move_b: str) -> str:
    """Return 'a', 'b' or 'draw'."""
    if move_a == move_b:
        return "draw"
    return "a" if BEATS[move_a] == move_b else "b"


@dataclass(frozen=True)
class Join:
    commit: str
    payout_address: str


@dataclass(frozen=True)
class Reveal:
    commit: str
    move: str
    salt: str


@dataclass(frozen=True)
class Matched:
    commit: str
    match_id: str
    deadline: int
    opponent: str


@dataclass(frozen=True)
class Result:
    commit: str
    match_id: str
    outcome: str
    opp_move: str
    opp_salt: str
    detail: str


def encode_join(commit_hex: str, payout_address: str) -> str:
    return _check_len(f"{TAG} JOIN {commit_hex} {payout_address}")


def encode_reveal(commit_hex: str, move: str, salt_hex: str) -> str:
    return _check_len(f"{TAG} REVEAL {commit_hex} {move} {salt_hex}")


def encode_matched(commit_hex: str, match_id: str, deadline: int, opponent: str) -> str:
    return _check_len(f"{TAG} MATCHED {commit_hex} {match_id} {deadline} {opponent}")


def encode_result(commit_hex: str, match_id: str, outcome: str, detail: str,
                  opp_move: str = "-", opp_salt: str = "-") -> str:
    detail = re.sub(r"\s+", "_", detail)[:120]
    return _check_len(f"{TAG} RESULT {commit_hex} {match_id} {outcome} {opp_move} {opp_salt} {detail}")


def _check_len(memo: str) -> str:
    if len(memo.encode()) > MEMO_MAX_BYTES:
        raise ProtocolError("memo longer than 512 bytes")
    return memo


def decode_memo_hex(memo_hex: str) -> str | None:
    """Decode a zcashd memo field (hex, zero padded) into text.

    Returns None for empty memos (0xF6...) and non-text memos (first byte > 0xF4).
    """
    try:
        raw = bytes.fromhex(memo_hex)
    except ValueError:
        return None
    if not raw or raw[0] > 0xF4:
        return None
    raw = raw.rstrip(b"\x00")
    try:
        return raw.decode("utf-8")
    except UnicodeDecodeError:
        return None


def parse(memo_text: str | None):
    """Parse a memo into one of Join / Reveal / Matched / Result, or raise ProtocolError."""
    if not memo_text:
        raise ProtocolError("empty memo")
    parts = memo_text.strip().split(" ")
    if len(parts) < 2 or parts[0] != TAG:
        raise ProtocolError("not an arena memo")
    kind, args = parts[1], parts[2:]
    if kind == "JOIN" and len(args) == 2:
        commit_hex, addr = args
        if not _HEX64.match(commit_hex):
            raise ProtocolError("bad commitment")
        if not _ADDR.match(addr):
            raise ProtocolError("bad payout address")
        return Join(commit_hex, addr)
    if kind == "REVEAL" and len(args) == 3:
        commit_hex, move, salt_hex = args
        if not _HEX64.match(commit_hex):
            raise ProtocolError("bad commitment")
        if move not in MOVES:
            raise ProtocolError("bad move")
        if not _HEX64.match(salt_hex):
            raise ProtocolError("bad salt")
        return Reveal(commit_hex, move, salt_hex)
    if kind == "MATCHED" and len(args) == 4:
        return Matched(args[0], args[1], int(args[2]), args[3])
    if kind == "RESULT" and len(args) == 6:
        return Result(*args)
    raise ProtocolError(f"unknown or malformed message {kind!r}")


def expected_payout(outcome: str, stake: int) -> int:
    return {
        "WIN": 2 * stake - MATCH_FEE_ZAT,
        "FORFEIT_WIN": 2 * stake - MATCH_FEE_ZAT,
        "DRAW": stake - MATCH_FEE_ZAT // 2,
        "REFUND": stake - MATCH_FEE_ZAT // 2,
        "LOSE": 0,
        "FORFEIT_LOSE": 0,
    }[outcome]


def verify_result(my_move: str, stake: int, matched: Matched, result: Result, received_zat: int,
                  revealed_on_time: bool | None) -> list[str]:
    """Check an arena RESULT receipt on the player's side. Returns a list of problems (empty = honest).

    revealed_on_time: True if my own reveal was mined by the deadline, False if not, None if unknown.
    """
    problems = []
    if result.match_id != matched.match_id or result.commit != matched.commit:
        problems.append("RESULT does not belong to the MATCHED receipt")
    if matched.opponent == matched.commit:
        problems.append("arena matched me against myself")
    opp_revealed = result.opp_move != "-"
    if opp_revealed and not verify_reveal(matched.opponent, result.opp_move, result.opp_salt):
        problems.append(f"opponent move '{result.opp_move}' does not match the opponent commitment from MATCHED")
    outcome = result.outcome
    if outcome in ("WIN", "LOSE", "DRAW"):
        if not opp_revealed:
            problems.append(f"{outcome} claimed without the opponent's reveal")
        elif result.opp_move in MOVES:
            w = winner(my_move, result.opp_move)
            expect = {"a": "WIN", "b": "LOSE", "draw": "DRAW"}[w]
            if expect != outcome:
                problems.append(f"{my_move} vs {result.opp_move} is {expect}, arena says {outcome}")
    elif outcome == "FORFEIT_LOSE":
        if revealed_on_time:
            problems.append("my reveal was mined before the deadline, arena says I did not reveal")
        if not opp_revealed:
            problems.append("arena gives no proof that the opponent revealed")
    elif outcome == "REFUND":
        if revealed_on_time:
            problems.append("my reveal was mined before the deadline, I should have won by forfeit")
        if opp_revealed:
            problems.append("opponent revealed, so this match should not be a refund")
    elif outcome != "FORFEIT_WIN":
        problems.append(f"unknown outcome {outcome}")
    if outcome in ("WIN", "LOSE", "DRAW", "FORFEIT_WIN", "FORFEIT_LOSE", "REFUND"):
        expected = expected_payout(outcome, stake)
        if received_zat != expected:
            problems.append(f"received {zec(received_zat)} TAZ, rules say {zec(expected)}")
    return problems


def zat(amount_zec) -> int:
    """Convert a ZEC amount (str/float/Decimal) to zatoshis without float drift."""
    from decimal import Decimal

    return int((Decimal(str(amount_zec)) * 100_000_000).to_integral_value())


def zec(zats: int) -> str:
    sign = "-" if zats < 0 else ""
    zats = abs(zats)
    return f"{sign}{zats // 100_000_000}.{zats % 100_000_000:08d}"
