# SolWhale Brief

A SolWhale Labs project.

A public, read-only brief of large Solana transfers. It reads finalized blocks, prices each move with the [CoinGecko API](https://www.coingecko.com/en/api), and adds GeckoTerminal on-chain context: pool liquidity, pool age, token flags and holder concentration. There is no wallet connect, no signing, and no payments.

**Data provided by CoinGecko.** On-chain data provided by GeckoTerminal.

The committed snapshot in [`docs/`](docs/) is the live demo: [https://solwhalelabs.com/solwhale-brief/](https://solwhalelabs.com/solwhale-brief/) (or open [`docs/index.html`](docs/index.html) in a browser). Re-running the scanner is optional.

## Screenshots

The screenshots below are from the committed snapshot taken on 7 Dec 2026 at 21:23 Asia/Nicosia (19:23 UTC): 600 finalized blocks (head slot 478702975), 13 transfers at or above $50,000, $31.35 million priced volume, SOL at $59.59 (CoinGecko).

![Header, window notes and largest priced moves](docs/screenshots/01-brief-header.png)

![Transfers table with CoinGecko pool, flag and holder columns](docs/screenshots/02-transfers.png)

![Newly seen Solana pools from the CoinGecko on-chain megafilter](docs/screenshots/03-new-pools.png)

![Required CoinGecko and GeckoTerminal attribution](docs/screenshots/04-attribution.png)

## Quick start

Python 3.9+, standard library only. No extra packages.

```bash
python3 -m unittest discover -s tests
```

Open the committed demo without an API key:

```bash
python3 brief.py render --snapshot docs/data.json --out docs
# then open docs/index.html in a browser
```

To take a new snapshot you need a CoinGecko API key (Analyst or another paid plan with on-chain endpoints). Copy [`.env.example`](.env.example) to `.env` and set `COINGECKO_API_KEY`. Never commit `.env` or the key.

```bash
set -a && . ./.env && set +a
python3 brief.py run --slots 600 --min-usd 50000 --out docs
```

Optional: set `SOLANA_RPC_URL` (or `--rpc`) to a keyed RPC if the public Solana RPC is too slow. The URL may contain a secret; the tool never writes it into `docs/` and labels it only as "custom RPC".

## How Coingecko API is used

CoinGecko data is the core of the brief. Every USD figure on the public demo comes from CoinGecko, not from another price API. Calls use the `x-cg-pro-api-key` header (the key never goes in the query string, the repo, or the HTML).

| Endpoint | Role in the brief |
|---|---|
| `GET /simple/price?ids=solana&vs_currencies=usd` | SOL price |
| `GET /simple/token_price/solana?contract_addresses=…&vs_currencies=usd` | SPL token prices, including stables |
| `GET /onchain/networks/solana/tokens/{address}?include=top_pools` | Token market data and the deepest listed pool (reserve, 24-hour volume, created-at) |
| `GET /onchain/networks/solana/tokens/{address}/info` | Token Info flags: mint/freeze authority, honeypot field, GT rating, holder count, top-10 share |
| `GET /onchain/networks/solana/tokens/{address}/top_holders` | Top holder list (used as supporting context) |
| `GET /onchain/pools/megafilter?networks=solana` | Newly seen Solana pools for the "notable new pools" section |

The on-chain network id is `solana`. After prices are fetched, only mints in transfers that meet the USD floor are sent to the Token Info / pool / holder endpoints.

A transfer is left unvalued when CoinGecko returns no price. Unvalued candidates are counted in the notes and are not added to USD totals. The attached "deepest listed pool" is the deepest top pool CoinGecko returned for that mint; it is not necessarily the venue of that transfer. Notes such as "thin pool liquidity" or "transfer is large vs pool reserve" are comparisons against that listed pool.

Attribution follows the [CoinGecko attribution guide](https://brand.coingecko.com/resources/attribution-guide). Official lockups from the [brand kit](https://brand.coingecko.com/resources/brand-kit) sit in a light bar at the foot of the page, next to the data, and link to CoinGecko and GeckoTerminal. Logos in `docs/assets/` are unaltered official files.

## How Solana is used

Solana is used through **read-only on-chain data**. The scanner calls `getSlot` and `getBlock` with `commitment: "finalized"` on a Solana JSON-RPC endpoint. It never asks a user to connect a wallet, never signs, never sends a transaction, and never holds keys.

The transfer heuristic is reused from [solwhale-watch](https://github.com/solwhalelabs/solwhale-watch) (MIT License): in each successful non-vote, non-stake transaction it pairs the largest net outflow with the largest net inflow. Swaps or moves between accounts that belong to the same entity can appear as transfers. The brief states that limitation on the page.

## Built from 1 Dec 2026

This repository is new work, written on 7 Dec 2026 for the CoinGecko / Superteam Long Tail Analytics, Data & Media track.

What is new here, and not a reskin of an earlier repo:

- Pricing every public USD figure with the CoinGecko API (solwhale-watch prices operator-only local reports with a different source and must not republish those prices).
- CoinGecko / GeckoTerminal on-chain context (pool liquidity and age, Token Info flags, holder concentration).
- The window brief (largest moves, thin-liquidity notes, notable new pools).
- A static, attributed demo in `docs/` that can be opened without a key.

What is reused: the read-only finalized-block scan and the transfer heuristic from solwhale-watch, under MIT, with program labels kept as plain names.

## Project layout

```
brief.py              # scan, CoinGecko enrich, HTML/Markdown render
tests/                # unit tests (no network, no key)
fixtures/             # synthetic snapshot for tests
docs/index.html       # static demo
docs/data.json        # committed snapshot (no keys)
docs/brief.md         # text brief of the same snapshot
docs/assets/          # official CoinGecko / GeckoTerminal logos
docs/screenshots/     # page captures of the committed snapshot
.env.example          # key names only
```

## Honest limits

- The window is a sample of recent finalized blocks, not a complete chain index.
- USD totals only include transfers CoinGecko priced at or above the floor (default $50,000).
- Pool context is the deepest listed pool for the mint, not a reconstruction of the trade path.
- Megafilter volume on very new, very thin pools is quoted as CoinGecko published it.
- This is not financial advice and not a recommendation to buy, sell or hold any asset.

## Licence

MIT License, Copyright (c) 2026 SolWhale Labs. See [LICENSE](LICENSE). Official CoinGecko and GeckoTerminal logos remain CoinGecko's trademarks and are used only for attribution.
