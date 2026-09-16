# USDC payments on Solana, for AI agents and for people

Two ways to get paid in USDC on Solana mainnet, extracted from a product that
runs them in production:

1. **Agents pay per request over x402.** An API answers `402 Payment Required`
   with a Solana offer; the agent builds a USDC transfer, signs it partially and
   repeats the request. A facilitator adds its signature as fee payer and
   submits it, so the agent needs USDC and no SOL.
2. **People pay from their own wallet.** A checkout shows a Solana Pay QR; any
   wallet sends an ordinary USDC transfer; the checkout reads the chain and
   notices. No wallet connection, no processor.

Neither server holds a private key.

## Live in production

[HelpRent Da Nang](https://helprentdanang.com) is a long-term rental search for
Da Nang, Vietnam. It runs both flows on Solana mainnet, next to the same flows on
Base and Arc:

- **Agents:** a REST API and an MCP server ([docs](https://helprentdanang.com/for-agents/)).
  600 free calls a day, then 402 with offers on Base, Solana and Arc.
- **People:** renters buy a Search Pass, hosts top up their balance, by scanning
  a QR in USDC on Base, Solana or Arc.

Paid on Solana mainnet on 2026-09-06, from a test wallet, through the production site:

| Flow | What | Transaction |
| --- | --- | --- |
| Person | renter buys a Search Pass, 0.12 USDC | [HshFgu…UbM](https://solscan.io/tx/HshFguczMEx6PHbhmYCX98JzBDuAyyPhDDZidFLz2g5ZUTStWtqubMvZoMXKBMCEc7Ddw8YyodQvc6wkKWRYUbM) |
| Person | host tops up a balance, 0.12 USDC | [2D96x8…mAF](https://solscan.io/tx/2D96x8RGArbi53LVDE8ZcDcLYg6wEkLKUV9WaYM3ZatiSp8Vse8ncPzZEqfJStpuyLcyM7NpWp6hMjpoGcVbmmAF) |
| Agent | x402 payment for 5,000 API calls, 0.01 USDC, fee paid by the facilitator | [5LKsq2…4vr](https://solscan.io/tx/5LKsq2TwFqy4KjW9jbNakfX1wKSqPEUwGTPeF6jwjovMUUFxfgW24JHVPcU6UX25m6r6aeDyPTR6ASW8ZbQyn4vr) |

The production code is a private Django service. This repository is its payment
layer, reduced to standard-library Python plus `solders` for the payer scripts.

## Layout

```
sol.py               what both flows need: RPC, token accounts, reading transfers, building one
agents/server.py     x402 paid endpoint, verifies and settles through a facilitator
agents/pay.py        an agent: builds a partially signed USDC transfer and pays
people/checkout.py   Solana Pay checkout: unique amount, QR link, reads the chain for the transfer
people/pay.py        pays the checkout from a script, the way a wallet would
tests/               offline checks of balance deltas, mints, amounts and the offer
```

```bash
pip install -r requirements.txt
python -m unittest discover -s tests

# agents
PAY_TO=<wallet> python agents/server.py
PAYER_KEY=<base58 secret key> python agents/pay.py --url http://localhost:8402/quote

# people
PAY_TO=<wallet> python people/checkout.py                 # open http://localhost:8403/
PAYER_KEY=<base58 secret key> python people/pay.py --price 0.10
```

Keys are read from the environment only. Use a wallet that holds test money.

## Flow 1: agents, x402 with a facilitator as fee payer

```mermaid
sequenceDiagram
    participant A as Agent
    participant S as agents/server.py
    participant F as Facilitator
    participant C as Solana
    A->>S: GET /quote
    S-->>A: 402 + PAYMENT-REQUIRED (mint, wallet, amount, facilitator's feePayer)
    Note over A: builds TransferChecked,<br/>signs as owner only
    A->>S: GET /quote + PAYMENT-SIGNATURE (partially signed transaction)
    S->>F: /verify (simulates)
    S->>F: /settle
    F->>C: adds fee-payer signature, submits
    F-->>S: transaction signature
    S-->>A: 200 + PAYMENT-RESPONSE + data
```

What x402 on Solana needs, measured against `facilitator.payai.network`, which
settled Solana mainnet without an API key:

- **No authorization to sign, a transaction instead.** Solana has no EIP-3009.
  The agent builds the transfer with the facilitator as fee payer and adds only
  its own signature; the facilitator completes and submits it.
- **The fee payer comes from the facilitator's `/supported` list**, row
  `scheme: exact` for this network. It is theirs and can rotate; other schemes
  on the same network carry other keys.
- **The instruction set is fixed.** Compute-unit limit, compute-unit price,
  `TransferChecked`, one memo with a random nonce, in that order. A bare
  transfer is classified as a smart-wallet transaction and refused with
  `smart_wallet_program_not_allowed`.
- **The compute limit must be small.** 10k to 50k was accepted, 80k and above
  was refused as an invalid compute-limit instruction, although the
  specification allows up to 400k. `agents/pay.py` uses 20,000.
- A transaction from a wallet with no USDC gets
  `invalid_exact_svm_transaction_simulation_failed`: the shape passed, the
  simulation did not.

## Flow 2: people, Solana Pay and an ordinary transfer

```mermaid
sequenceDiagram
    participant P as Person's wallet
    participant K as people/checkout.py
    participant C as Solana
    K-->>P: QR: solana:<wallet>?amount=0.1&spl-token=EPjF…Dt1v
    P->>C: USDC transfer (fee in SOL)
    loop every 5 s while the page is open
        K->>C: signatures on our token account, balance deltas
    end
    K-->>P: paid (one transfer grants one reservation)
```

- **The amount is the identifier.** Each open reservation gets a price no other
  one holds, one cent apart. No memo to forget, no address per payment.
- **The wallet and the token account are different addresses.** USDC lands in
  the token account derived from (wallet, token program, mint). The QR names the
  WALLET and lets the payer's wallet derive the account; the checkout watches the
  TOKEN ACCOUNT. The receiving wallet must hold that account before the first
  payment, or paying into it fails or charges the payer rent.
- **Solana Pay takes a decimal amount.** `amount=0.1`, not `100000`: the
  opposite convention from EIP-681. Without `spl-token` a wallet asks for SOL.
- **The mint, never a symbol.** Anyone can create a token called USDC; only
  `EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v` is.
- **Read balance deltas, not instructions.** `transfer` and `transferChecked`
  differ and a payment can sit inside a larger transaction; the delta on our
  token account is the same number in every case.
- A payer who closed the page posts the signature to `/confirm/<id>`; the
  transaction is read, the request is trusted for nothing.

## Things that cost time

- `solana` (solana-py) 0.40 no longer ships the synchronous `solana.rpc.api`
  client. This repository needs only `solders`, and talks JSON-RPC directly.
- SQLite does not enforce `varchar` length and Postgres does: a Solana signature
  is 87 or 88 characters, and a column sized for EVM hashes failed the first
  production Solana settlement after the money had already moved.
- Many bot filters refuse urllib's default User-Agent; every request here names its own.

## Not here

- Persistence. Reservations, allowances and credits live in memory; production
  keeps them in a database with a unique index on the signature.
- Base and Arc. The same two flows on those chains run at
  [helprentdanang.com](https://helprentdanang.com/for-agents/):
  [arc-usdc-payments](https://github.com/PaulBurgEth/arc-usdc-payments) for Arc,
  [x402-paid-endpoint](https://github.com/PaulBurgEth/x402-paid-endpoint) for Base.

## Licence

MIT.
