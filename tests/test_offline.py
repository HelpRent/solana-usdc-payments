"""Offline checks of the parts that decide money. No network.

    python -m unittest discover -s tests
"""
import os
import sys
import unittest
from decimal import Decimal
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path[:0] = [ROOT, os.path.join(ROOT, "agents"), os.path.join(ROOT, "people")]
os.environ.setdefault("PAY_TO", "6J7dpvZu4f3vYcRd3TY7dpjXZSYCRdLVfXkxtv3Ycz3j")

import checkout  # noqa: E402
import server  # noqa: E402
import sol  # noqa: E402

WALLET = os.environ["PAY_TO"]
OURS = "Dr3sWaraTokenAccount1111111111111111111111"
SIG = "5" * 88


def tx(ours_before, ours_after, *, mint=sol.USDC_MINT, err=None):
    return {"meta": {"err": err,
                     "preTokenBalances": [{"accountIndex": 1, "mint": mint, "owner": WALLET,
                                           "uiTokenAmount": {"amount": str(ours_before)}},
                                          {"accountIndex": 2, "mint": mint, "owner": "Payer111",
                                           "uiTokenAmount": {"amount": "500000"}}],
                     "postTokenBalances": [{"accountIndex": 1, "mint": mint, "owner": WALLET,
                                            "uiTokenAmount": {"amount": str(ours_after)}},
                                           {"accountIndex": 2, "mint": mint, "owner": "Payer111",
                                            "uiTokenAmount": {"amount": "400000"}}]},
            "transaction": {"message": {"accountKeys": [{"pubkey": "Fee111"}, {"pubkey": OURS},
                                                        {"pubkey": "PayerToken111"}]}}}


class Reading(unittest.TestCase):
    def test_a_usdc_arrival_is_read_from_the_balance_delta(self):
        t = sol.transfers_from_transaction(tx(0, 100_000), SIG, OURS)
        self.assertEqual(t, [{"tx_hash": SIG, "units": 100_000, "from": "Payer111"}])

    def test_another_token_called_usdc_is_not_usdc(self):
        self.assertEqual(sol.transfers_from_transaction(tx(0, 100_000, mint="Fake1111"), SIG, OURS), [])

    def test_a_failed_transaction_moved_nothing(self):
        self.assertEqual(sol.transfers_from_transaction(tx(0, 100_000, err={"x": 1}), SIG, OURS), [])

    def test_money_into_another_account_is_not_ours(self):
        self.assertEqual(sol.transfers_from_transaction(tx(0, 100_000), SIG, "Other111"), [])


class Checkout(unittest.TestCase):
    def setUp(self):
        checkout._reservations.clear()
        checkout._used_tx.clear()
        checkout.PAY_TO = WALLET

    def test_solana_pay_asks_for_a_decimal_amount_of_the_usdc_mint_to_the_wallet(self):
        r = checkout.reserve(Decimal("0.10"))
        self.assertTrue(r["uri"].startswith(f"solana:{WALLET}?amount=0.1&spl-token={sol.USDC_MINT}"))

    def test_two_open_reservations_never_share_an_amount(self):
        self.assertNotEqual(checkout.reserve(Decimal("0.10"))["units"],
                            checkout.reserve(Decimal("0.10"))["units"])

    def test_one_transfer_pays_one_reservation(self):
        a = checkout.reserve(Decimal("0.10"))
        t = {"tx_hash": SIG, "units": a["units"], "from": "Payer111"}
        self.assertTrue(checkout._settle(a["id"], t))
        b = checkout.reserve(Decimal("0.10"))
        checkout._reservations[b["id"]]["units"] = a["units"]
        self.assertFalse(checkout._settle(b["id"], t))


class AgentOffer(unittest.TestCase):
    def test_the_offer_names_the_mint_the_wallet_and_the_facilitators_fee_payer(self):
        server.PAY_TO = WALLET
        with mock.patch.object(server, "fee_payer", return_value="CjNFTjvBhbJJd2B5ePPMHRLx1ELZpa8dwQgGL727eKww"):
            e = server.requirements()
        self.assertEqual((e["network"], e["asset"], e["payTo"], e["amount"]),
                         (sol.NETWORK, sol.USDC_MINT, WALLET, "10000"))
        self.assertEqual(e["extra"], {"feePayer": "CjNFTjvBhbJJd2B5ePPMHRLx1ELZpa8dwQgGL727eKww"})

    def test_no_offer_without_a_fee_payer(self):
        with mock.patch.object(server, "fee_payer", return_value=""):
            with self.assertRaises(server.Refused):
                server.requirements()


if __name__ == "__main__":
    unittest.main()
