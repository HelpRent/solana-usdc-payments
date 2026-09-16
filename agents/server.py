"""
A paid HTTP endpoint that AI agents pay per request, in USDC on Solana, over x402.

    GET /quote                      -> 200 while the caller has free calls left
    GET /quote  (allowance spent)   -> 402 + PAYMENT-REQUIRED (the Solana offer)
    GET /quote  + PAYMENT-SIGNATURE -> 200 + PAYMENT-RESPONSE (transaction signature)

On Solana the agent does not sign an authorization: it builds a USDC
TransferChecked, signs it PARTIALLY, and the facilitator adds its own signature
as fee payer and submits it. The agent pays no SOL; the server holds no key.

    PAY_TO=<wallet> python agents/server.py

Facilitator: facilitator.payai.network by default, which settled Solana mainnet
without an API key when this was written. Standard library only.
"""
from __future__ import annotations

import base64
import json
import os
import sys
from collections import defaultdict
from http.server import BaseHTTPRequestHandler, ThreadingHTTPServer
from urllib.error import HTTPError

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sol  # noqa: E402

X402_VERSION = 2
HDR_REQUIRED, HDR_SIGNATURE, HDR_RESPONSE = "PAYMENT-REQUIRED", "PAYMENT-SIGNATURE", "PAYMENT-RESPONSE"

PORT = int(os.getenv("PORT", "8402"))
PAY_TO = os.getenv("PAY_TO", "")
PRICE_UNITS = int(os.getenv("PRICE_UNITS", "10000"))            # 0.01 USDC
CALLS_PER_PAYMENT = int(os.getenv("CALLS_PER_PAYMENT", "5000"))
FREE_CALLS_PER_DAY = int(os.getenv("FREE_CALLS_PER_DAY", "3"))
FACILITATOR_URL = os.getenv("FACILITATOR_URL", "https://facilitator.payai.network").rstrip("/")
TIMEOUT_SECONDS = 60

_used_today = defaultdict(int)
_credit = defaultdict(int)
_settled: set = set()                                           # one signature buys one block


class Refused(Exception):
    pass


def b64(obj) -> str:
    return base64.b64encode(json.dumps(obj, separators=(",", ":")).encode()).decode()


def unb64(value: str):
    try:
        return json.loads(base64.b64decode(value + "=" * (-len(value) % 4)))
    except Exception:
        return None


def fee_payer() -> str:
    """The facilitator's fee-payer key, from its own /supported list: it is theirs,
    they can rotate it, and a stale copy yields transactions nobody can submit.
    Only the `exact` row counts; other schemes for the same network carry other keys."""
    for row in sol.http_json(f"{FACILITATOR_URL}/supported").get("kinds", []):
        if row.get("network") == sol.NETWORK and row.get("scheme") == "exact":
            return (row.get("extra") or {}).get("feePayer", "")
    return ""


def requirements() -> dict:
    payer = fee_payer()
    if not payer:
        raise Refused("the facilitator does not list Solana mainnet right now")
    return {"scheme": "exact", "network": sol.NETWORK, "amount": str(PRICE_UNITS),
            "asset": sol.USDC_MINT,                             # the mint, never a symbol
            "payTo": PAY_TO,                                    # the WALLET; the agent derives the token account
            "maxTimeoutSeconds": TIMEOUT_SECONDS,
            "extra": {"feePayer": payer}}


def challenge(url: str, error: str = "") -> str:
    return b64({"x402Version": X402_VERSION, "error": error or f"{HDR_SIGNATURE} header is required",
                "resource": {"url": url, "description": "Median rent quote for one district.",
                             "mimeType": "application/json"},
                "accepts": [requirements()]})


def facilitator(path: str, body: dict) -> dict:
    try:
        return sol.http_json(f"{FACILITATOR_URL}{path}", body, timeout=45)
    except HTTPError as e:
        raise Refused(f"facilitator {path}: {e.code} {e.read()[:200]!r}") from e


def settle(payment: dict) -> dict:
    """Verify, then settle. /verify simulates the transaction; /settle submits it.
    Submitting a transaction that was never going to land costs the facilitator a fee."""
    entry = requirements()
    got = payment.get("accepted") or {}
    if any(str(got.get(k, "")) != str(entry[k]) for k in ("scheme", "network", "asset", "payTo")):
        raise Refused("the accepted block does not match this endpoint's offer")
    tx = (payment.get("payload") or {}).get("transaction", "")
    if tx in _settled:
        raise Refused("this payment was already used")
    body = {"x402Version": X402_VERSION, "paymentPayload": payment, "paymentRequirements": entry}
    check = facilitator("/verify", body)
    if not check.get("isValid"):
        raise Refused(check.get("invalidReason") or "payment did not verify")
    done = facilitator("/settle", body)
    if not done.get("success"):
        raise Refused(done.get("errorReason") or "settlement failed")
    _settled.add(tx)
    return done


QUOTE = {"district": "Son Tra", "median_rent_vnd": 9_500_000, "sample": 214,
         "note": "Illustrative figures. This repository is about the payment, not the data."}


class Handler(BaseHTTPRequestHandler):
    protocol_version = "HTTP/1.1"

    def _send(self, code: int, body: dict, headers: dict | None = None):
        raw = json.dumps(body, indent=2).encode()
        self.send_response(code)
        self.send_header("Content-Type", "application/json")
        self.send_header("Content-Length", str(len(raw)))
        self.send_header("Cache-Control", "no-store")
        for k, v in (headers or {}).items():
            self.send_header(k, v)
        self.end_headers()
        self.wfile.write(raw)

    def do_GET(self):
        if not self.path.startswith("/quote"):
            return self._send(404, {"error": "try /quote"})
        caller, url = self.client_address[0], f"http://localhost:{PORT}/quote"
        if _used_today[caller] < FREE_CALLS_PER_DAY:
            _used_today[caller] += 1
            return self._send(200, QUOTE, {"X-RateLimit-Remaining":
                                           str(FREE_CALLS_PER_DAY - _used_today[caller])})
        if _credit[caller] > 0:
            _credit[caller] -= 1
            return self._send(200, QUOTE, {"X-Paid-Calls-Remaining": str(_credit[caller])})
        try:
            raw = self.headers.get(HDR_SIGNATURE)
            if not raw:
                return self._send(402, {"error": "payment required"}, {HDR_REQUIRED: challenge(url)})
            payment = unb64(raw)
            if payment is None:
                raise Refused(f"{HDR_SIGNATURE} is not base64 JSON")
            settlement = settle(payment)
        except Refused as e:
            receipt = b64({"success": False, "errorReason": str(e), "transaction": "",
                           "network": sol.NETWORK})
            return self._send(402, {"error": str(e)},
                              {HDR_REQUIRED: challenge(url, str(e)), HDR_RESPONSE: receipt})
        _credit[caller] += CALLS_PER_PAYMENT - 1
        return self._send(200, QUOTE, {HDR_RESPONSE: b64(settlement),
                                       "X-Paid-Calls-Remaining": str(_credit[caller])})


if __name__ == "__main__":
    if not PAY_TO:
        raise SystemExit("set PAY_TO to the Solana wallet that receives payments")
    if not sol.token_account(PAY_TO):
        raise SystemExit(f"{PAY_TO} has no USDC token account yet: send it any amount of USDC once")
    entry = requirements()
    print(f"x402 on Solana: http://localhost:{PORT}/quote")
    print(f"  price {sol.human(PRICE_UNITS)} for {CALLS_PER_PAYMENT} calls, to {PAY_TO}")
    print(f"  facilitator {FACILITATOR_URL}, fee payer {entry['extra']['feePayer']}\n")
    ThreadingHTTPServer(("127.0.0.1", PORT), Handler).serve_forever()
