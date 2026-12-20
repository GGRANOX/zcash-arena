# Zcash Arena: shielded rock-paper-scissors

A two-player rock-paper-scissors arena where the whole game runs through **shielded Zcash (Orchard) transactions**. Stakes, moves, salts and payout addresses travel in encrypted memos, a commit-reveal scheme stops either player from changing a move after seeing the other's, and the winner is paid automatically in a shielded transaction.

Test funds only: TAZ / regtest coins. No real money.

| | |
|---|---|
| Category | V. Games & Entertainment (starter idea: Verifiable Rock-Paper-Scissors) |
| Challenge | None |
| Team | Artyom (GitHub `GGRANOX`), solo: idea, product decisions, review, demo |
| License | MIT |
| Network | Local Zcash **regtest** chain (real `zcashd` v6.20.0 nodes, NU6.1 rules, Orchard). Testnet: same RPC interface, see [Running on testnet](#running-on-testnet) |
| Demo video | Posted in the Submissions topic of the Zcash Build Weekend Telegram chat |
| Submitted version | The full commit hash given in the buildz.cash submission form |

## Problem and solution

Online PvP games for money usually need a server that sees everyone's moves and a public ledger that shows who paid whom. On a transparent chain, every bet, payout and wallet link is public forever.

Zcash Arena shows a small game where:

- **nobody can see a move before both players are locked in** (commit-reveal, SHA-256),
- **nobody outside the two players and the arena sees stakes, moves or addresses** (Orchard shielded transfers with encrypted memos),
- **cheating is detected by math, not by trust**: a reveal that doesn't match the commitment, a reveal mined after the deadline, a replayed message or a reused commitment is rejected, and the honest player is paid.
- **players don't have to trust the arena either**: every result arrives as an encrypted receipt that the player's own client checks (see below). An arena that lies about who won is caught on the spot.

### The standout feature: verifiable receipts inside shielded memos

The arena's MATCHED memo tells each player the opponent's commitment. The RESULT memo carries the opponent's revealed move and salt. The player's client then checks, with no help from the arena:

1. `sha256(opponent_move | opponent_salt)` equals the opponent commitment from MATCHED,
2. the claimed outcome follows from the rules (`rock` vs `scissors` is a WIN, not a LOSE),
3. the payout amount in the same shielded note matches the rules (`2 × stake − 0.0003` for a win),
4. a "you forfeited" claim is false if the player's own reveal was mined by the deadline block.

To lie about the winner, the arena would have to find a salt that makes another move hash to the opponent's commitment, which means breaking SHA-256. The receipts never appear in public: they live only in the players' encrypted memos. If a player wants to prove the arena cheated, they can disclose those two transactions with their wallet's viewing key, which is Zcash's selective disclosure.

`python3 -m arena.host --byzantine-demo` runs a deliberately dishonest arena that tells the real winner they lost and pays the loser. On chain, both players' clients print `ARENA CHEATED: opponent move 'paper' does not match the opponent commitment from MATCHED` and keep the transaction ids as evidence.

Audience: Zcash users who want private peer-to-peer games, and developers who want a minimal example of building an app protocol on top of shielded memos.

## How a match works

```
 Alice wallet                      Arena wallet                        Bob wallet
     | JOIN: stake + commit(rock)     |                                    |
     |------------------------------->|     JOIN: stake + commit(scissors) |
     |                                |<-----------------------------------|
     |   MATCHED: match id, deadline  |   MATCHED: match id, deadline      |
     |<-------------------------------|----------------------------------->|
     | REVEAL: rock + salt            |              REVEAL: scissors+salt |
     |------------------------------->|<-----------------------------------|
     |                 verify sha256(move|salt) == commit for both         |
     |   RESULT WIN + 0.0197 TAZ      |   RESULT LOSE                      |
     |<-------------------------------|----------------------------------->|
```

Every arrow is an Orchard-to-Orchard Zcash transaction with a text memo (`arena/protocol.py`):

| Message | Direction | Amount | Memo |
|---|---|---|---|
| JOIN | player → arena | stake | `ZARENA1 JOIN <commitment> <payout_address>` |
| MATCHED | arena → player | 0 | `ZARENA1 MATCHED <commitment> <match_id> <deadline_height> <opponent_commitment>` |
| REVEAL | player → arena | 0 | `ZARENA1 REVEAL <commitment> <move> <salt>` |
| RESULT | arena → player | payout or 0 | `ZARENA1 RESULT <commitment> <match_id> <outcome> <opponent_move> <opponent_salt> <detail>` |

`commitment = sha256("ZARENA1|" + move + "|" + salt)`, where `salt` is 32 random bytes chosen and kept by the player.

Rules (`arena/engine.py`):

- Allowed stakes: 0.001 and 0.01 TAZ. Joins are matched first-come-first-served per stake.
- After MATCHED, reveals count only if mined by `deadline_height` (match height + reveal window, 10 blocks by default).
- Both valid reveals: winner gets `2 × stake − 0.0003` (the arena's two transaction fees); draw splits the pot.
- Only one valid reveal by the deadline: that player wins by forfeit.
- No valid reveals: both refunded minus fees.
- A JOIN with a wrong stake or a reused commitment is refunded. A JOIN with no opponent for 30 blocks is refunded.

## What works now

- Four real `zcashd` nodes on a private regtest network (miner, arena, Alice, Bob), each with its own wallet.
- Arena host daemon: reads its wallet's shielded notes, runs the state machine, sends shielded payouts and notifications, persists its ledger, serves a read-only dashboard at `http://127.0.0.1:8080`.
- Player CLI: join with a secret move, auto-reveal after MATCHED, read results and **verify every result receipt** (opponent hash, rules, payout, deadline). `--cheat` flags exist to demonstrate the arena's defenses.
- `--byzantine-demo` arena mode that lies about winners, to show that players catch it.
- Verified on chain (see the demo video and `demo-out/demo-log.jsonl` after running the demo): honest win, wrong reveal, late reveal, nobody reveals (refund), wrong stake (refund), receipts verified by both players, lying arena detected by both players. Draws are covered by unit tests.

## Zcash integration

- **Why Zcash**: the game needs private messages and private value transfer between parties who don't trust each other. Shielded Orchard transactions give both in one primitive: the memo carries the game message, the value carries the stake or payout.
- **Tools**: `zcashd` v6.20.0 JSON-RPC (`z_sendmany` with `FullPrivacy`, `z_listreceivedbyaddress`, `z_getaddressforaccount`, `z_listunspent`), Orchard-only unified addresses, encrypted 512-byte memos, block height as the game clock.
- **Network**: local regtest with all upgrades through NU6.1 active from block 1. Testnet faucets and lightwalletd servers were not reachable from the build environment, so the recorded demo runs on regtest. Regtest runs the same consensus code and Orchard circuits as testnet and mainnet.
- **Guarantees from Zcash**: confidentiality of amounts, memos and addresses on chain (Orchard); integrity and ordering of messages (consensus, block heights); no double spends of stakes or payouts.
- **Guarantees from this app**: commitment binding and hiding (SHA-256 with a 256-bit salt), deadline enforcement, replay protection (each note processed once, each commitment usable once), refund rules.
- **What stays private**: an outside observer of the chain sees only that some Orchard transactions happened. Moves, stakes, results and who played whom are not visible. The public dashboard shows commitments, revealed moves and outcomes, but no addresses or salts.

## Security and privacy model

| Threat | Defense |
|---|---|
| Opponent changes move after seeing yours | Moves are committed before matching; a reveal must hash to the commitment (test: `test_wrong_reveal_...`, on-chain demo match 2) |
| Opponent stalls to avoid a loss | Reveal deadline in blocks; the honest revealer wins by forfeit (`test_late_reveal_...`, demo match 3) |
| Replayed memo or note | Notes are keyed by `txid:outindex` and processed once; second reveals are ignored (`test_replayed_...`) |
| Reused commitment | Rejected and refunded (`test_reused_commitment_...`) |
| Host restart or crash | Ledger saved atomically after each step; sent payouts are recorded and never repeated (`test_state_survives_restart...`). A fresh host ignores notes mined before it started, so a lost ledger cannot replay old payouts |
| Arena lies about the opponent's move or the winner | Player clients verify the opponent's reveal against the commitment from MATCHED, the rules and the payout (`test_lying_arena_is_caught_by_the_real_winner`, `--byzantine-demo`) |
| Arena claims an on-time player forfeited, or underpays | Client checks its own reveal's block height and the received amount (`test_forfeit_claim_against_on_time_reveal_is_caught`, `test_short_payout_is_caught`) |
| Chain observer | All transfers are Orchard-to-Orchard with `FullPrivacy` |

**Trust assumption, stated plainly**: the arena is custodial. Verifiable receipts mean the arena cannot lie about a result without the player knowing and holding evidence, but it could still refuse to pay at all, or enter the queue itself as a player. Commit-reveal and receipts make cheating detectable; they do not make a custodial operator unable to keep the money. Ideas to reduce trust are in [Limitations](#limitations).

## Installation and running

Prerequisites: Linux or macOS, Docker, Python 3.10+. No Python packages needed (standard library only).

```bash
git clone https://github.com/GGRANOX/zcash-arena && cd zcash-arena

# 1. Start four zcashd regtest nodes and fund the wallets (about 30 s)
bash scripts/regtest_up.sh

# 2. Produce a block every 4 seconds (separate terminal)
python3 scripts/miner.py 4

# 3. Run the arena host (separate terminal); dashboard at http://127.0.0.1:8080
export ARENA_RPC_PASSWORD=regtest-only      # regtest placeholder, not a secret
python3 -m arena.host --rpc http://127.0.0.1:18232 --reveal-window 6

# 4. Play: Alice and Bob each join and then wait for the result
ARENA=$(curl -s 127.0.0.1:8080/api/state | python3 -c 'import json,sys;print(json.load(sys.stdin)["arena_address"])')
python3 -m arena.player --name alice --rpc http://127.0.0.1:18242 join --arena $ARENA --move rock
python3 -m arena.player --name bob   --rpc http://127.0.0.1:18252 join --arena $ARENA --move scissors
python3 -m arena.player --name alice --rpc http://127.0.0.1:18242 auto &
python3 -m arena.player --name bob   --rpc http://127.0.0.1:18252 auto
```

To see a lying arena get caught, restart the host with `--byzantine-demo` and play another match: both clients print `ARENA CHEATED: ...`.

Or run the whole recorded demo (three matches, honest + two cheating attempts) in one command after step 1:

```bash
python3 scripts/demo.py           # writes demo-out/demo-log.jsonl
python3 scripts/chain_view.py     # what an outside node sees of a JOIN transaction
python3 scripts/render_video.py   # renders demo-out/zcash-arena-demo.mp4 from the real log (needs ffmpeg + Pillow)
```

Configuration: RPC URL, user and password come from flags or `ARENA_RPC_URL`, `ARENA_RPC_USER`, `ARENA_RPC_PASSWORD`. Player secrets are stored in `~/.zarena/<name>.json` (mode 0600). Never commit real RPC passwords, seeds or spending keys.

### Running on testnet

The host and player only need a zcashd-compatible JSON-RPC wallet. To run on testnet, point `--rpc` at a testnet `zcashd` (`testnet=1`) with an Orchard account funded from a TAZ faucet, and use a longer reveal window (testnet blocks are 75 s; `--reveal-window 20 --confirmations 2`). This path uses the same code but was **not exercised** in the submitted demo because a fully synced testnet node was not available in the build environment.

## Testing

```bash
python3 -m unittest discover -s tests -t . -v
```

27 unit tests cover the protocol, every rule above, the cheating cases and player-side receipt verification against a lying arena. Expected result: `Ran 27 tests ... OK`.

End-to-end on chain: `scripts/demo.py` plays three matches between two separate wallets (this is the run shown in the video). Expected outcomes:

1. Honest game, rock vs scissors: Alice wins and receives 0.0197 TAZ; both clients print `VERIFIED`.
2. Bob commits scissors, then reveals paper: the arena logs `does not match the commitment`, Alice wins by forfeit.
3. The same arena restarted with `--byzantine-demo` tells Alice she lost: both clients print `ARENA CHEATED` and keep the transaction ids.

Late reveals (`--cheat late`), no reveals (`--cheat no-reveal`) and wrong stakes were also run on chain during development; they are covered by unit tests too.

`scripts/miner.py` produces a block every few seconds and relays blocks and mempool transactions between the four local nodes (`scripts/chainsync.py`), because zcashd regtest nodes started together sometimes do not sync with each other on their own.

## Limitations

- Demonstrated on regtest, not on public testnet (see above).
- Custodial arena. Possible next steps: publish the arena's viewing key so anyone can audit that each opponent's JOIN was mined before the MATCHED message; time-locked refunds; a non-custodial variant where players pay each other directly and the arena only referees.
- Players cannot cryptographically verify that a MATCHED or RESULT memo came from the arena (shielded transfers hide the sender). The client only acts on memos that reference its own secret commitment, and its reveal goes only to the arena address it chose.
- The opponent commitment in MATCHED is not proven to come from a real, separate player: a dishonest operator could play as the opponent. Receipts prove the result is consistent, not who the opponent is.
- Host and players use `zcashd`, which is being replaced by Zebra + Zallet. The wallet layer is one small file (`arena/wallet.py`) to port.
- Fees are fixed at 0.0003 TAZ per match (ZIP-317 cost of the arena's two transactions).
- CLI only for players; the dashboard is read-only.

## Existing work and AI assistance

- **Before Build Weekend**: idea, game rules and architecture plan (Thursday 17 December 2026, in notes). No code existed before the event.
- **During Build Weekend**: all code, tests, scripts, README and video (19–20 December 2026).
- **Reused components**: `zcashd` (MIT) via the official Docker image `electriccoinco/zcashd`. No other third-party code.
- **AI assistance (significant)**: most of the code, tests, this README and the demo video renderer were written with Claude (Anthropic) under Artyom's direction. Artyom chose the game, the rules, the scope and which features to add, and narrates the demo video. The video itself is rendered by `scripts/render_video.py` from real program output, with no generated imagery.

## Submitted version and demo

- Repository: https://github.com/GGRANOX/zcash-arena
- Submitted commit: the full hash given in the submission form
- Demo video: the Submissions topic of the Zcash Build Weekend Telegram chat
- Application URL: not applicable, runs locally.
