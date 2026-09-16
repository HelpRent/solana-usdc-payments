"""
A USDC checkout for people, on Solana: scan a Solana Pay QR, pay from any
wallet, the page notices.

    PAY_TO=<wallet> python people/checkout.py
    open http://localhost:8403/

    POST /reserve   {"price": "0.10"}          -> {id, amount, uri, pay_to, expires_at}
    GET  /status/<id>                          -> {paid, tx}   reads Solana, grants once
    POST /confirm/<id> {"tx": "<signature>"}   -> {paid, tx}   for a payer who closed the page

No wallet connection, no processor, no key on the server.

THE AMOUNT IS THE IDENTIFIER. Each open reservation gets a price no other one
holds, one cent apart, so a transfer is matched by its exact value.

SOLANA PAY, NOT EIP-681. `solana:<wallet>?amount=<decimal>&spl-token=<mint>`:
the amount is a DECIMAL number of tokens (EIP-681 takes integer units), and
without `spl-token` a wallet asks for that many SOL. The recipient is the
WALLET; the wallet derives the token account itself.

Standard library only. `pip install segno` draws the QR.
"""
from __future__ import annotations

import json
import os
import re
import sys
import threading
import time
import uuid
from decimal import Decimal
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.parse import quote

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sol  # noqa: E402

PORT = int(os.getenv("PORT", "8403"))
PAY_TO = os.getenv("PAY_TO", "")
WINDOW_SECONDS = 15 * 60
CENT = 10_000
SLOTS = 60
POLL_SIGNATURES = 20              # a payment page is open for minutes; recent history is enough

_lock = threading.Lock()
_reservations: dict = {}
_used_tx: set = set()
_account = {"token": ""}


def token_account() -> str:
    if not _account["token"]:
        _account["token"] = sol.token_account(PAY_TO)
    return _account["token"]


def solana_pay_uri(units: int) -> str:
    amount = f"{(Decimal(units) / 10**6).normalize():f}"
    return (f"solana:{PAY_TO}?amount={amount}&spl-token={sol.USDC_MINT}"
            f"&label={quote('USDC checkout')}&message={quote('Order')}")


def reserve(price: Decimal) -> dict:
    base = int(price * 10**6)
    now = time.time()
    with _lock:
        taken = {r["units"] for r in _reservations.values() if r["expires"] > now and not r["paid_tx"]}
        for step in range(SLOTS):
            units = base + step * CENT
            if units not in taken:
                rid = uuid.uuid4().hex[:12]
                _reservations[rid] = {"units": units, "expires": now + WINDOW_SECONDS, "paid_tx": ""}
                return {"id": rid, "amount": f"{(Decimal(units) / 10**6).normalize():f}", "units": units,
                        "uri": solana_pay_uri(units), "pay_to": PAY_TO,
                        "expires_at": int(now + WINDOW_SECONDS)}
    raise RuntimeError("every amount slot is taken")


def _settle(rid: str, transfer: dict) -> bool:
    with _lock:
        r = _reservations[rid]
        if r["paid_tx"]:
            return True
        if transfer["tx_hash"] in _used_tx or transfer["units"] != r["units"]:
            return False
        r["paid_tx"] = transfer["tx_hash"]
        _used_tx.add(transfer["tx_hash"])
    print(f"  PAID {rid}: {sol.human(transfer['units'])} {sol.EXPLORER}/tx/{transfer['tx_hash']}")
    return True


def check(rid: str) -> dict:
    r = _reservations[rid]
    if not r["paid_tx"]:
        sigs = [s for s in sol.recent_signatures(token_account(), POLL_SIGNATURES) if s not in _used_tx]
        for t in sol.transfers_in(sigs, token_account()):
            if _settle(rid, t):
                break
    return {"paid": bool(r["paid_tx"]), "tx": r["paid_tx"]}


def confirm(rid: str, signature: str) -> dict:
    """A signature is user input: the transaction is read, nothing in the request is trusted."""
    if re.fullmatch(r"[1-9A-HJ-NP-Za-km-z]{80,90}", signature or ""):
        for t in sol.transfers_in([signature], token_account()):
            if _settle(rid, t):
                break
    r = _reservations[rid]
    return {"paid": bool(r["paid_tx"]), "tx": r["paid_tx"]}


PAGE = """<!doctype html><meta charset=utf-8><title>Pay in USDC on Solana</title>
<body style="font-family:system-ui;max-width:32rem;margin:2rem auto;padding:0 1rem">
<h1>Pay in USDC on Solana</h1><button id=b>Show code for $0.10</button>
<div id=o hidden><div id=qr></div>
<p>Send exactly <b id=amt></b> USDC on Solana to <code id=to></code></p>
<p><a id=link>open in wallet</a></p><p id=st>waiting for the transfer…</p></div>
<script>
b.onclick=async()=>{
  const r=await(await fetch('/reserve',{method:'POST',body:'{"price":"0.10"}'})).json();
  // The QR is an SVG drawn by this server from its own payment link, the only markup inserted.
  qr.innerHTML=r.qr||'';
  amt.textContent=r.amount; to.textContent=r.pay_to; link.href=r.uri; o.hidden=false;
  const t=setInterval(async()=>{
    const s=await(await fetch('/status/'+r.id)).json();
    if(s.paid){clearInterval(t); st.textContent='paid: '+s.tx;}
  },5000);
};
</script>"""


def qr_svg(uri: str) -> str:
    try:
        import io

        import segno
    except ImportError:
        return ""
    buf = io.BytesIO()
    segno.make(uri, error="m").save(buf, kind="svg", scale=5, border=3, xmldecl=False,
                                    dark="#000000", light="#ffffff")
    return buf.getvalue().decode()


class Handler(BaseHTTPRequestHandler):
    def _json(self, code: int, body: dict):
        raw = json.dumps(body).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.end_headers()
        self.wfile.write(raw)

    def _body(self) -> dict:
        try:
            return json.loads(self.rfile.read(int(self.headers.get("Content-Length") or 0)) or b"{}")
        except ValueError:
            return {}

    def do_GET(self):
        if self.path == "/":
            raw = PAGE.encode()
            self.send_response(200)
            self.send_header("Content-Type", "text/html; charset=utf-8")
            self.send_header("Content-Length", str(len(raw)))
            self.end_headers()
            return self.wfile.write(raw)
        m = re.fullmatch(r"/status/([0-9a-f]{12})", self.path)
        if m and m.group(1) in _reservations:
            try:
                return self._json(200, check(m.group(1)))
            except Exception as e:  # a flaky node must not break the page
                return self._json(200, {"paid": False, "tx": "", "note": f"chain unreadable: {e}"})
        self._json(404, {"error": "not found"})

    def do_POST(self):
        if self.path == "/reserve":
            try:
                price = Decimal(str(self._body().get("price", "0.10")))
                if not Decimal("0.01") <= price <= Decimal("1000"):
                    raise ValueError
            except (ValueError, ArithmeticError):
                return self._json(400, {"error": "price must be between 0.01 and 1000"})
            r = reserve(price)
            return self._json(200, {**r, "qr": qr_svg(r["uri"])})
        m = re.fullmatch(r"/confirm/([0-9a-f]{12})", self.path)
        if m and m.group(1) in _reservations:
            return self._json(200, confirm(m.group(1), str(self._body().get("tx", ""))))
        self._json(404, {"error": "not found"})


if __name__ == "__main__":
    if not PAY_TO:
        raise SystemExit("set PAY_TO to the Solana wallet that receives payments")
    if not token_account():
        raise SystemExit(f"{PAY_TO} has no USDC token account yet: send it any amount of USDC once")
    print(f"USDC checkout on Solana: http://localhost:{PORT}/  wallet {PAY_TO}, "
          f"token account {token_account()}")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
