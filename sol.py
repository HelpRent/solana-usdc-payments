"""What both flows need to know about Solana. Standard library only.

USDC on Solana is an SPL token with 6 decimals. It never lands on a wallet: it
lands in a token account derived from (wallet, mint). A payer scans the WALLET;
a watcher reads the TOKEN ACCOUNT. Mixing the two gives a QR nobody can pay or a
watcher that sees nothing, so they have separate names everywhere below.
"""
from __future__ import annotations

import json
import os
import urllib.request
from decimal import Decimal

NETWORK = "solana:5eykt4UsFv8P8NJdTREpY1vzqKqZKvdp"            # CAIP-2: mainnet genesis hash
RPC_URL = os.getenv("SOLANA_RPC_URL", "https://api.mainnet-beta.solana.com")
# THE MINT, never a symbol: anyone can create an SPL token called USDC.
USDC_MINT = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
EXPLORER = "https://solscan.io"
USER_AGENT = "solana-usdc-payments/1.0"                       # urllib's default is refused by many filters


def http_json(url: str, body: dict | None = None, timeout: int = 30) -> dict:
    data = json.dumps(body).encode() if body is not None else None
    req = urllib.request.Request(url, data=data, method="POST" if data else "GET",
                                 headers={"Content-Type": "application/json",
                                          "User-Agent": USER_AGENT})
    with urllib.request.urlopen(req, timeout=timeout) as r:
        return json.loads(r.read())


def rpc(method: str, params: list):
    out = http_json(RPC_URL, {"jsonrpc": "2.0", "id": 1, "method": method, "params": params})
    if "error" in out:
        raise RuntimeError(f"solana {method}: {out['error'].get('message', out['error'])}")
    return out["result"]


def human(units: int) -> str:
    return f"{Decimal(units) / 10**6:f} USDC"


def token_account(wallet: str) -> str:
    """The wallet's USDC token account, asked of the chain rather than derived:
    deriving needs the SPL program's PDA rules (a Solana library), asking needs
    one JSON-RPC call and also says whether the account exists at all. A missing
    one must stop the checkout: paying into it would fail or charge the payer rent."""
    value = (rpc("getTokenAccountsByOwner", [wallet, {"mint": USDC_MINT},
                                             {"encoding": "jsonParsed"}]) or {}).get("value") or []
    return value[0]["pubkey"] if value else ""


def transfers_in(signatures: list, account: str) -> list:
    """[{tx_hash, units, from}] for USDC that arrived in `account`.

    Read from token-balance deltas, not by decoding instructions: `transfer` and
    `transferChecked` differ and a wallet may send either, and a payment can sit
    inside a larger transaction. The delta is the same number in every case.
    """
    out = []
    for sig in signatures:
        tx = rpc("getTransaction", [sig, {"encoding": "jsonParsed",
                                          "maxSupportedTransactionVersion": 0}])
        out.extend(transfers_from_transaction(tx, sig, account))
    return out


def transfers_from_transaction(tx: dict | None, sig: str, account: str) -> list:
    meta = (tx or {}).get("meta") or {}
    if not tx or meta.get("err"):
        return []                                               # a failed transaction moved nothing
    keys = [k.get("pubkey") if isinstance(k, dict) else k
            for k in ((tx.get("transaction") or {}).get("message") or {}).get("accountKeys", [])]
    pre = {b["accountIndex"]: b for b in meta.get("preTokenBalances") or []}
    gained, sender = 0, ""
    for b in meta.get("postTokenBalances") or []:
        if b.get("mint") != USDC_MINT:
            continue
        idx = b["accountIndex"]
        before = int((pre.get(idx) or {}).get("uiTokenAmount", {}).get("amount", 0) or 0)
        delta = int(b.get("uiTokenAmount", {}).get("amount", 0) or 0) - before
        if delta > 0 and idx < len(keys) and keys[idx] == account:
            gained = delta
        elif delta < 0:
            sender = b.get("owner", "")
    return [{"tx_hash": sig, "units": gained, "from": sender}] if gained else []


# --- building a USDC transfer (payer scripts; needs `pip install solders==0.28.0`) ---

TOKEN_PROGRAM = "TokenkegQfeZyiNwAJbNbGKPFXCWuBvf9Ss623VQ5DA"
ATA_PROGRAM = "ATokenGPvbdGVxr1b2hvZbsiqW5xWH25efTNsLJA8knL"


def associated_token_address(wallet: str) -> str:
    """The USDC token account a wallet owns by convention: a PDA of
    (wallet, token program, mint) under the associated-token program."""
    from solders.pubkey import Pubkey

    addr, _ = Pubkey.find_program_address(
        [bytes(Pubkey.from_string(wallet)), bytes(Pubkey.from_string(TOKEN_PROGRAM)),
         bytes(Pubkey.from_string(USDC_MINT))], Pubkey.from_string(ATA_PROGRAM))
    return str(addr)


def transfer_checked(owner: str, to_wallet: str, units: int):
    """SPL TransferChecked (instruction 12): amount as u64, then decimals, so a
    transfer of the wrong mint or precision fails instead of moving the wrong thing."""
    from solders.instruction import AccountMeta, Instruction
    from solders.pubkey import Pubkey

    accounts = [AccountMeta(Pubkey.from_string(associated_token_address(owner)), False, True),
                AccountMeta(Pubkey.from_string(USDC_MINT), False, False),
                AccountMeta(Pubkey.from_string(associated_token_address(to_wallet)), False, True),
                AccountMeta(Pubkey.from_string(owner), True, False)]
    data = bytes([12]) + units.to_bytes(8, "little") + bytes([6])
    return Instruction(Pubkey.from_string(TOKEN_PROGRAM), data, accounts)


def latest_blockhash():
    from solders.hash import Hash

    return Hash.from_string(rpc("getLatestBlockhash", [{"commitment": "finalized"}])["value"]["blockhash"])


def recent_signatures(account: str, limit: int = 20) -> list:
    return [r["signature"] for r in rpc("getSignaturesForAddress", [account, {"limit": limit}]) or []
            if not r.get("err")]
