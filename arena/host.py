"""Arena host daemon.

Polls the arena wallet, feeds confirmed notes to the engine in chain order,
sends the resulting shielded payouts/notifications and serves a public
read-only dashboard (no addresses, no salts).

  python3 -m arena.host --rpc http://127.0.0.1:18232 --rpc-user arena --rpc-password ... \
      --state arena-state.json --http 127.0.0.1:8080
"""

from __future__ import annotations

import argparse
import json
import os
import threading
import time
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from pathlib import Path

from . import protocol as P
from .byzantine import lie_about_winner
from .engine import Config, Engine
from .wallet import RPCError, ZcashdWallet, ZcashRPC

WEB = Path(__file__).resolve().parent.parent / "web"


def say(text: str) -> None:
    print(f"[arena {time.strftime('%H:%M:%S')}] {text}", flush=True)


class Host:
    def __init__(self, wallet: ZcashdWallet, engine: Engine, state_path: Path, confirmations: int,
                 byzantine: bool = False):
        self.wallet = wallet
        self.engine = engine
        self.state_path = state_path
        self.confirmations = confirmations
        self.lock = threading.Lock()
        self.balance = 0
        self.printed_events = len(engine.events)
        self.last_send_height = -1
        self.byzantine = byzantine

    def step(self) -> None:
        tip = self.wallet.height()
        confirmed = tip - (self.confirmations - 1)
        with self.lock:
            for note in self.wallet.received_notes(minconf=self.confirmations):
                if note.height <= confirmed:
                    self.engine.process_note(note)
            self.engine.tick(confirmed)
            # One arena transaction per block: the next one waits until the previous
            # one is mined, so the wallet never races itself for the same notes.
            pending = self.engine.pending_actions()
            if pending and tip > self.last_send_height:
                self._execute(pending[0])
            self.balance = self.wallet.balance_zat()
            self._save()
            for ev in self.engine.events[self.printed_events:]:
                say(f"block {ev['height']:>4} {ev['kind']:>8}: {ev['text']}")
            self.printed_events = len(self.engine.events)

    def _execute(self, action: dict) -> None:
        # zcashd refuses two outputs to the same address in one tx, so group them.
        if self.byzantine:
            forged = lie_about_winner(action)
            if forged is not action:
                say(f"BYZANTINE DEMO: lying about the winner of {action['id'].split(':')[1]}")
            action = forged
        batches: list[list] = []
        for o in action["outputs"]:
            for b in batches:
                if all(x[0] != o["address"] for x in b):
                    b.append((o["address"], o["zat"], o["memo"]))
                    break
            else:
                batches.append([(o["address"], o["zat"], o["memo"])])
        try:
            txids = [self.wallet.send(b) for b in batches]
        except RPCError as exc:
            say(f"could not send {action['id']}: {exc} (will retry)")
            return
        self.last_send_height = self.wallet.height()
        self.engine.mark_sent(action["id"], ",".join(txids))

    def _save(self) -> None:
        tmp = self.state_path.with_suffix(".tmp")
        tmp.write_text(self.engine.to_json())
        os.chmod(tmp, 0o600)  # contains payout addresses
        tmp.replace(self.state_path)

    def public_state(self) -> dict:
        with self.lock:
            view = self.engine.public_view()
        view["arena_address"] = self.wallet.address()
        view["balance"] = P.zec(self.balance)
        view["stakes"] = [P.zec(s) for s in self.engine.config.stakes_zat]
        view["reveal_window"] = self.engine.config.reveal_window
        return view


def serve(host: Host, bind: str) -> None:
    addr, port = bind.rsplit(":", 1)

    class Handler(BaseHTTPRequestHandler):
        def do_GET(self):  # noqa: N802
            if self.path.startswith("/api/state"):
                body = json.dumps(host.public_state()).encode()
                ctype = "application/json"
            elif self.path in ("/", "/index.html"):
                body = (WEB / "index.html").read_bytes()
                ctype = "text/html; charset=utf-8"
            else:
                self.send_error(404)
                return
            self.send_response(200)
            self.send_header("Content-Type", ctype)
            self.send_header("Content-Length", str(len(body)))
            self.end_headers()
            self.wfile.write(body)

        def log_message(self, *args):
            pass

    srv = ThreadingHTTPServer((addr, int(port)), Handler)
    threading.Thread(target=srv.serve_forever, daemon=True).start()
    say(f"dashboard on http://{bind}")


def main() -> None:
    ap = argparse.ArgumentParser(description="Zcash Arena host")
    ap.add_argument("--rpc", default=os.environ.get("ARENA_RPC_URL", "http://127.0.0.1:18232"))
    ap.add_argument("--rpc-user", default=os.environ.get("ARENA_RPC_USER", "arena"))
    ap.add_argument("--rpc-password", default=os.environ.get("ARENA_RPC_PASSWORD", ""))
    ap.add_argument("--account", type=int, default=0)
    ap.add_argument("--state", default="arena-state.json")
    ap.add_argument("--http", default="127.0.0.1:8080")
    ap.add_argument("--confirmations", type=int, default=1)
    ap.add_argument("--reveal-window", type=int, default=10, help="blocks")
    ap.add_argument("--join-timeout", type=int, default=30, help="blocks")
    ap.add_argument("--poll", type=float, default=2.0)
    ap.add_argument("--rescan", action="store_true", help="with no state file, replay the whole wallet history")
    ap.add_argument("--byzantine-demo", action="store_true",
                    help="DEMO ONLY: lie about every winner, to show that players detect it")
    args = ap.parse_args()

    wallet = ZcashdWallet(ZcashRPC(args.rpc, args.rpc_user, args.rpc_password), args.account)
    config = Config(reveal_window=args.reveal_window, join_timeout=args.join_timeout)
    state_path = Path(args.state)
    if state_path.exists():
        engine = Engine.from_json(state_path.read_text(), config)
    else:
        # A fresh arena only plays with notes mined from now on. Without this, a lost
        # state file would replay old matches and pay them a second time.
        engine = Engine(config, start_height=wallet.height() + 1 if not args.rescan else 0)
    host = Host(wallet, engine, state_path, args.confirmations, byzantine=args.byzantine_demo)
    say(f"arena address {wallet.address()}")
    say(f"stakes {', '.join(P.zec(s) for s in config.stakes_zat)} TAZ, reveal window {config.reveal_window} blocks")
    if args.http:
        serve(host, args.http)
    while True:
        try:
            host.step()
        except (RPCError, OSError) as exc:
            say(f"wallet error: {exc}")
        time.sleep(args.poll)


if __name__ == "__main__":
    main()
