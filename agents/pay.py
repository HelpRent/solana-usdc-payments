"""
An agent that pays an x402 endpoint in USDC on Solana.

    PAYER_KEY=<base58 secret key> python agents/pay.py --url http://localhost:8402/quote
    PAYER_KEY=... python agents/pay.py --url https://helprentdanang.com/mcp/ --mcp

Builds a USDC TransferChecked from the payer's token account to the payee's,
signs it PARTIALLY (the facilitator is the fee payer and adds the second
signature), and repeats the request with PAYMENT-SIGNATURE. The payer needs USDC
and no SOL.

    pip install solders==0.28.0

The key is read from the environment only and never leaves this machine.
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import secrets
import sys
import urllib.error
import urllib.request

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sol  # noqa: E402

MEMO_PROGRAM = "MemoSq4gqABAXKb96qnH8TysNcWxMyWCqXgDLGmfcHr"


def b64(obj) -> str:
    return base64.b64encode(json.dumps(obj, separators=(",", ":")).encode()).decode()


def unb64(value: str):
    return json.loads(base64.b64decode(value + "=" * (-len(value) % 4)))


def call(url: str, mcp: bool, signature: str | None = None):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": "tools/list"}).encode() if mcp else None
    headers = {"User-Agent": sol.USER_AGENT, "Content-Type": "application/json"}
    if signature:
        headers["PAYMENT-SIGNATURE"] = signature
    req = urllib.request.Request(url, data=body, headers=headers, method="POST" if mcp else "GET")
    try:
        with urllib.request.urlopen(req, timeout=120) as r:
            return r.status, {k.lower(): v for k, v in r.headers.items()}, r.read()
    except urllib.error.HTTPError as e:
        return e.code, {k.lower(): v for k, v in e.headers.items()}, e.read()


def build_payment(key: str, offer: dict) -> dict:
    """The transaction shape the `exact` scheme's standard-wallet path expects.

    Measured against facilitator.payai.network on 2026-09-06:
    * compute-unit limit, compute-unit price, TransferChecked, then one memo, in
      that order. A bare transfer is classified as a smart-wallet transaction
      and refused with smart_wallet_program_not_allowed;
    * a small compute limit. 10k to 50k was accepted, 80k and above was refused
      as an invalid compute-limit instruction; 20,000 leaves room both ways;
    * a small compute-unit price (1 here), and a memo with a random nonce.
    """
    from solders.compute_budget import set_compute_unit_limit, set_compute_unit_price
    from solders.instruction import Instruction
    from solders.keypair import Keypair
    from solders.message import Message
    from solders.pubkey import Pubkey
    from solders.transaction import Transaction

    if offer["asset"] != sol.USDC_MINT:
        raise SystemExit(f"the offer names mint {offer['asset']}, not USDC")
    payer = Keypair.from_base58_string(key)
    fee_payer = Pubkey.from_string(offer["extra"]["feePayer"])
    print(f"paying as {payer.pubkey()}; fee payer is the facilitator, {fee_payer}")
    ix = [
        set_compute_unit_limit(20_000),
        set_compute_unit_price(1),
        sol.transfer_checked(str(payer.pubkey()), offer["payTo"], int(offer["amount"])),
        Instruction(Pubkey.from_string(MEMO_PROGRAM), secrets.token_hex(16).encode(), []),
    ]
    blockhash = sol.latest_blockhash()
    tx = Transaction.new_unsigned(Message.new_with_blockhash(ix, fee_payer, blockhash))
    tx.partial_sign([payer], blockhash)                          # ours is one of two signatures
    return {"x402Version": 2, "accepted": offer,
            "payload": {"transaction": base64.b64encode(bytes(tx)).decode()}}


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--url", default="http://localhost:8402/quote")
    ap.add_argument("--mcp", action="store_true", help="the URL is an MCP endpoint (JSON-RPC POST)")
    ap.add_argument("--max-free", type=int, default=10)
    args = ap.parse_args()
    key = os.getenv("PAYER_KEY", "").strip()
    if not key:
        raise SystemExit("set PAYER_KEY in the environment (a wallet holding only test money)")

    for _ in range(args.max_free):
        status, headers, _ = call(args.url, args.mcp)
        if status == 402:
            break
    else:
        raise SystemExit("still inside the free allowance")
    challenge = unb64(headers["payment-required"])
    offer = next((a for a in challenge["accepts"] if a["network"] == sol.NETWORK), None)
    if not offer:
        raise SystemExit("this endpoint does not offer Solana: "
                         + ", ".join(a["network"] for a in challenge["accepts"]))
    print(f"offer: {sol.human(int(offer['amount']))} to {offer['payTo']}")
    payment = build_payment(key, offer)
    payment["resource"] = challenge["resource"]
    status, headers, body = call(args.url, args.mcp, b64(payment))
    receipt = unb64(headers["payment-response"]) if "payment-response" in headers else {}
    print(f"paid request: HTTP {status}\nreceipt: {json.dumps(receipt)}")
    if status != 200:
        print(body.decode()[:300])
        return 1
    print(f"{sol.EXPLORER}/tx/{receipt.get('transaction')}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
