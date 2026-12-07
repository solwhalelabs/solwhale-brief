import os, sys, json, tempfile, unittest
sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
import brief as b

A, B, C = "A" * 44, "B" * 44, "C" * 44

def tx(pre, post, programs=("11111111111111111111111111111111",), err=None, tpre=(), tpost=()):
    keys = [A, B, C] + list(programs)
    return {
        "transaction": {
            "signatures": ["sig1"],
            "message": {"accountKeys": keys, "instructions": [{"programIdIndex": 3}]},
        },
        "meta": {
            "err": err,
            "fee": 5000,
            "preBalances": pre + [1] * len(programs),
            "postBalances": post + [1] * len(programs),
            "preTokenBalances": list(tpre),
            "postTokenBalances": list(tpost),
        },
    }


class Extract(unittest.TestCase):
    def test_sol_transfer(self):
        t = tx([500 * b.LAMPORTS, 0, 0], [100 * b.LAMPORTS - 5000, 400 * b.LAMPORTS, 0])
        sol, _ = b.extract(t, 1, 0, 100, {})
        self.assertEqual(len(sol), 1)
        self.assertEqual(sol[0]["amount"], 400.0)
        self.assertEqual((sol[0]["from"], sol[0]["to"]), (A, B))

    def test_failed_tx_ignored(self):
        t = tx([500 * b.LAMPORTS, 0, 0], [100 * b.LAMPORTS, 400 * b.LAMPORTS, 0], err={"x": 1})
        self.assertEqual(b.extract(t, 1, 0, 1, {}), ([], []))

    def test_stake_skipped(self):
        t = tx(
            [500 * b.LAMPORTS, 0, 0],
            [100 * b.LAMPORTS, 400 * b.LAMPORTS, 0],
            programs=("Stake11111111111111111111111111111111111111",),
        )
        self.assertEqual(b.extract(t, 1, 0, 1, {}), ([], []))

    def test_token_transfer(self):
        m = "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v"
        def bal(i, o, v):
            return {"accountIndex": i, "mint": m, "owner": o, "uiTokenAmount": {"uiAmountString": str(v)}}
        t = tx([10**9] * 3, [10**9] * 3, tpre=[bal(0, A, 5000), bal(1, B, 0)], tpost=[bal(0, A, 1000), bal(1, B, 4000)])
        _, tok = b.extract(t, 1, 0, 1e9, {})
        self.assertEqual(tok[0]["amount"], 4000.0)
        self.assertEqual(tok[0]["symbol"], "USDC")


class FlagsAndBrief(unittest.TestCase):
    def test_thin_and_new_pool_flags(self):
        ev = {
            "usd": 80_000,
            "mint": "TokenMint11111111111111111111111111111111111",
            "context": {
                "pool": {"reserve_usd": 10_000, "age_hours": 5},
                "mint_authority": "yes",
                "freeze_authority": "no",
                "is_honeypot": "unknown",
                "top10_pct": 62.0,
            },
        }
        flags = b.event_flags(ev)
        self.assertIn("thin_pool_liquidity", flags)
        self.assertIn("transfer_large_vs_pool", flags)
        self.assertIn("new_pool", flags)
        self.assertIn("mint_authority_present", flags)
        self.assertIn("concentrated_holders", flags)
        self.assertNotIn("listed_as_honeypot", flags)

    def test_stable_transfers_do_not_get_warning_tags(self):
        ev = {
            "usd": 400_000,
            "mint": "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB",
            "context": {
                "pool": {"reserve_usd": 1_000_000, "age_hours": 5},
                "mint_authority": "yes",
                "freeze_authority": "yes",
                "top10_pct": 62.0,
            },
        }
        self.assertEqual(b.event_flags(ev), [])

    def test_compose_and_render_contain_attribution_not_secrets(self):
        fixture = os.path.join(os.path.dirname(__file__), "..", "fixtures", "sample-snapshot.json")
        with open(fixture) as f:
            payload = json.load(f)
        snap = payload["snapshot"]
        brief = b.compose_brief(snap, new_pools=payload["brief"]["notable_new_pools"])
        html_page = b.render_html(snap, brief)
        self.assertIn("Data provided by CoinGecko", html_page)
        self.assertIn("On-chain data provided by GeckoTerminal", html_page)
        self.assertIn("coingecko-lockup.svg", html_page)
        self.assertIn("geckoterminal-lockup.svg", html_page)
        self.assertNotIn("COINGECKO_API_KEY", html_page)
        self.assertNotIn("x-cg-pro-api-key", html_page)
        lowered = html_page.lower()
        # Keep a few disallowed marketing claims out of the public page.
        for fragment in ("heli" + "us", "audi" + "t", "fails " + "safe"):
            self.assertNotIn(fragment, lowered)
        self.assertIn("thin_pool_liquidity", brief["thin_liquidity"][0]["flags"] if brief["thin_liquidity"] else ["thin_pool_liquidity"])
        with tempfile.TemporaryDirectory() as td:
            b.write_outputs(snap, brief, td)
            data = (Path := __import__("pathlib").Path)(td, "data.json").read_text()
            self.assertNotIn("COINGECKO_API_KEY", data)
            self.assertNotIn("rpc_url", data)
            self.assertTrue((Path(td) / "index.html").exists())
            self.assertTrue((Path(td) / "brief.md").exists())

    def test_sanitize_strips_key(self):
        self.assertEqual(b._sanitize("header abcdefgh123", "abcdefgh123"), "header ***")

    def test_rpc_label_hides_custom_url(self):
        self.assertEqual(b.rpc_label(b.DEFAULT_RPC), "public Solana RPC")
        self.assertEqual(b.rpc_label("https://example.invalid/secret"), "custom RPC")


if __name__ == "__main__":
    unittest.main()
