"""Wallet backend: talks to a zcashd-compatible JSON-RPC wallet.

Works with zcashd (regtest/testnet/mainnet). The arena only needs four things
from a wallet: its address, the chain height, the shielded notes it received
(with memos and block heights) and a way to send shielded outputs with memos.
"""

from __future__ import annotations

import base64
import json
import time
import urllib.request
from decimal import Decimal

from . import protocol as P
from .engine import Note


class RPCError(RuntimeError):
    pass


class ZcashRPC:
    def __init__(self, url: str, user: str, password: str, timeout: float = 60):
        self.url = url
        self.auth = base64.b64encode(f"{user}:{password}".encode()).decode()
        self.timeout = timeout
        # Local RPC must never go through an HTTP proxy.
        self.opener = urllib.request.build_opener(urllib.request.ProxyHandler({}))

    def call(self, method: str, *params, retries: int = 30):
        """JSON-RPC call; waits for the node to come back if it is restarting."""
        for attempt in range(retries):
            try:
                return self._call(method, *params)
            except (ConnectionError, urllib.error.URLError) as exc:
                if isinstance(exc, urllib.error.HTTPError) or attempt == retries - 1:
                    raise
                time.sleep(2)

    def _call(self, method: str, *params):
        body = json.dumps({"jsonrpc": "1.0", "id": "arena", "method": method, "params": list(params)}).encode()
        req = urllib.request.Request(
            self.url, data=body, headers={"Authorization": f"Basic {self.auth}", "Content-Type": "text/plain"}
        )
        try:
            with self.opener.open(req, timeout=self.timeout) as resp:
                data = json.loads(resp.read(), parse_float=Decimal)
        except urllib.error.HTTPError as exc:  # zcashd returns 500 with a JSON error body
            data = json.loads(exc.read(), parse_float=Decimal)
        if data.get("error"):
            raise RPCError(f"{method}: {data['error'].get('message')}")
        return data["result"]


class ZcashdWallet:
    """One wallet account on a zcashd node, identified by its Orchard-only unified address."""

    def __init__(self, rpc: ZcashRPC, account: int = 0):
        self.rpc = rpc
        self.account = account
        self._address = None

    # ------------------------------------------------------------- reading

    def address(self) -> str:
        if self._address is None:
            res = self.rpc.call("z_getaddressforaccount", self.account, ["orchard"], 0)
            self._address = res["address"]
        return self._address

    def height(self) -> int:
        return int(self.rpc.call("getblockcount"))

    def received_notes(self, minconf: int = 1) -> list[Note]:
        """All shielded outputs ever received by this address (spent ones included), oldest first."""
        rows = self.rpc.call("z_listreceivedbyaddress", self.address(), minconf)
        notes = []
        for r in rows:
            if r.get("change"):
                continue
            memo = P.decode_memo_hex(r.get("memo", ""))
            notes.append(
                Note(
                    txid=r["txid"],
                    outindex=int(r.get("outindex", r.get("jsindex", 0))),
                    amount_zat=int(r.get("amountZat", P.zat(r["amount"]))),
                    memo=memo,
                    height=int(r["blockheight"]),
                )
            )
        notes.sort(key=lambda n: (n.height, n.txid, n.outindex))
        return notes

    def balance_zat(self, minconf: int = 1) -> int:
        rows = self.rpc.call("z_listunspent", minconf, 9_999_999, False, [self.address()])
        return sum(P.zat(r["amount"]) for r in rows)

    # ------------------------------------------------------------- writing

    def send(self, outputs: list[tuple[str, int, str]], wait: float = 120) -> str:
        """Send shielded outputs [(address, zatoshis, memo_text)] in one transaction; returns txid."""
        amounts = [
            {"address": addr, "amount": float(Decimal(z) / Decimal(100_000_000)), "memo": memo.encode().hex()}
            for addr, z, memo in outputs
        ]
        # FullPrivacy: Orchard -> Orchard only, nothing about senders or amounts is revealed on chain.
        opid = self.rpc.call("z_sendmany", self.address(), amounts, 1, None, "FullPrivacy")
        deadline = time.time() + wait
        while time.time() < deadline:
            res = self.rpc.call("z_getoperationresult", [opid])
            if res:
                r = res[0]
                if r["status"] == "success":
                    return r["result"]["txid"]
                raise RPCError(f"z_sendmany failed: {r.get('error', {}).get('message')}")
            time.sleep(0.5)
        raise RPCError("z_sendmany timed out")
