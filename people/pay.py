"""
Pay the checkout from a script, the way a person's wallet would: one ordinary
USDC TransferChecked on Solana. The payer signs and pays the fee in SOL.

    PAYER_KEY=<base58 secret key> python people/pay.py --checkout http://localhost:8403 --price 0.10

    pip install solders==0.28.0
"""
from __future__ import annotations

import argparse
import base64
import json
import os
import sys
import time
import urllib.request
from decimal import Decimal

sys.path.insert(0, os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
import sol  # noqa: E402


def main() -> int:
    ap = argparse.ArgumentParser()
    ap.add_argument("--checkout", default="http://localhost:8403")
    ap.add_argument("--price", default="0.10")
    ap.add_argument("--max", default="1.00", help="refuse to send more than this many USDC")
    args = ap.parse_args()
    key = os.getenv("PAYER_KEY", "").strip()
    if not key:
        raise SystemExit("set PAYER_KEY in the environment")

    from solders.keypair import Keypair
    from solders.message import Message
    from solders.transaction import Transaction

    r = sol.http_json(f"{args.checkout}/reserve", {"price": args.price})
    units = int(r["units"])
    print(f"checkout asks {r['amount']} USDC to {r['pay_to']}\n  {r['uri']}")
    if Decimal(r["amount"]) > Decimal(args.max):
        raise SystemExit(f"refusing: more than --max {args.max}")

    payer = Keypair.from_base58_string(key)
    dst = sol.associated_token_address(r["pay_to"])
    if not (sol.rpc("getAccountInfo", [dst, {"encoding": "base64"}]) or {}).get("value"):
        raise SystemExit(f"the payee has no USDC token account {dst}; nothing sent")
    ix = sol.transfer_checked(str(payer.pubkey()), r["pay_to"], units)
    blockhash = sol.latest_blockhash()
    tx = Transaction.new_unsigned(Message.new_with_blockhash([ix], payer.pubkey(), blockhash))
    tx.sign([payer], blockhash)
    sig = sol.rpc("sendTransaction", [base64.b64encode(bytes(tx)).decode(), {"encoding": "base64"}])
    print(f"sent  {sol.EXPLORER}/tx/{sig}")
    for _ in range(24):
        req = urllib.request.Request(f"{args.checkout}/status/{r['id']}",
                                     headers={"User-Agent": sol.USER_AGENT})
        with urllib.request.urlopen(req, timeout=60) as resp:
            status = json.loads(resp.read())
        if status.get("paid"):
            print(f"checkout: paid, tx {status['tx']}")
            return 0
        time.sleep(5)
    print("checkout has not seen it yet; POST the signature to /confirm/<id>")
    return 1


if __name__ == "__main__":
    sys.exit(main())
