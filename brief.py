#!/usr/bin/env python3
"""SolWhale Brief — read-only Solana whale-transfer brief with CoinGecko context.

Scans finalized Solana blocks for large SOL and SPL-token transfers, prices
each move with the CoinGecko API, and attaches GeckoTerminal on-chain context
(pool liquidity, pool age, token flags, holder concentration). Writes a static
HTML brief plus a JSON snapshot.

Python 3.9+, standard library only. No wallet, no signing, no approvals.
Keys stay in the environment; they are never written into output files.
"""
from __future__ import annotations

import argparse
import datetime as _dt
import html
import json
import os
import sys
import time
import urllib.error
import urllib.parse
import urllib.request
from typing import Any, Dict, List, Optional

DEFAULT_RPC = "https://api.mainnet-beta.solana.com"
PRO_API = "https://pro-api.coingecko.com/api/v3"
DEMO_API = "https://api.coingecko.com/api/v3"
WSOL = "So11111111111111111111111111111111111111112"
LAMPORTS = 1_000_000_000
# Known Solana stables; priced with CoinGecko, never assumed.
STABLE_MINTS = {
    "EPjFWdd5AufqSSqeM2qN1xzybapC8G4wEGGkZwyTDt1v": "USDC",
    "Es9vMFrzaCERmJfrF4H2FYD4KCoNkY11McCe8BenwNYB": "USDT",
    "2b1kV6DkPAnxd5ixfnxCpjxmKwqjjaYmCZfHsFu24GXo": "PYUSD",
}
# Program ids used only to label or skip transactions (labels are best-effort).
# The transfer heuristic is reused from solwhale-watch (MIT).
PROGRAMS = {
    "11111111111111111111111111111111": "System",
    "Stake11111111111111111111111111111111111111": "Stake",
    "Vote111111111111111111111111111111111111111": "Vote",
    "JUP6LkbZbjS1jKKwapdHNy74zcZ3tLUZoi5QNyVTaV4": "Jupiter",
    "675kPX9MHTjS2zt1qfr1NYHuzeLXfQM9H24wFSUt1Mp8": "Raydium AMM",
    "whirLbMiicVdio4qvUfM5KAg6Ct8VwpYzGff3uctyCc": "Orca Whirlpool",
    "LBUZKhRxPF3XUpBCjp4YzTKgLccjZhTSDM9YuVaPwxo": "Meteora DLMM",
}
SKIP_PROGRAMS = {"Vote", "Stake"}
CG_HOME = "https://www.coingecko.com?utm_source=solwhale-brief&utm_medium=referral"
CG_API = "https://www.coingecko.com/en/api?utm_source=solwhale-brief&utm_medium=referral"
GT_HOME = "https://www.geckoterminal.com?utm_source=solwhale-brief&utm_medium=referral"
THIN_RESERVE_USD = 25_000.0
TRANSFER_SHARE_WARN = 0.05
NEW_POOL_HOURS = 48.0


# --- Solana reads (heuristic from solwhale-watch, MIT; no Jupiter prices) ---

def rpc(url: str, method: str, params, retries: int = 4):
    body = json.dumps({"jsonrpc": "2.0", "id": 1, "method": method, "params": params}).encode()
    last = None
    for i in range(retries):
        try:
            req = urllib.request.Request(
                url, body,
                {"content-type": "application/json", "user-agent": "solwhale-brief/0.1"},
            )
            with urllib.request.urlopen(req, timeout=60) as r:
                d = json.load(r)
            if "error" in d:
                if d["error"].get("code") in (-32009, -32007, -32004):
                    return None
                raise RuntimeError("rpc error")
            return d["result"]
        except (urllib.error.URLError, RuntimeError, TimeoutError, json.JSONDecodeError) as e:
            time.sleep(1.5 * (i + 1))
            last = e
    print(f"[warn] {method} failed: {type(last).__name__}", file=sys.stderr)
    return None


def account_keys(tx):
    msg = tx["transaction"]["message"]
    keys = list(msg["accountKeys"])
    la = tx["meta"].get("loadedAddresses") or {}
    return keys + la.get("writable", []) + la.get("readonly", [])


def tx_programs(tx, keys):
    out = set()
    for ix in tx["transaction"]["message"]["instructions"]:
        pid = keys[ix["programIdIndex"]]
        out.add(PROGRAMS.get(pid, pid[:6] + ".."))
    return sorted(out)


def extract(tx, slot, block_time, min_sol, token_floor):
    """Return (sol_events, token_candidates) for one transaction."""
    meta = tx["meta"]
    if meta.get("err") is not None:
        return [], []
    keys = account_keys(tx)
    progs = tx_programs(tx, keys)
    if SKIP_PROGRAMS & set(progs):
        return [], []
    sig = tx["transaction"]["signatures"][0]
    base = {"slot": slot, "time": block_time, "signature": sig, "programs": progs}
    pre, post = meta["preBalances"], meta["postBalances"]
    deltas = [post[i] - pre[i] for i in range(len(keys))]
    deltas[0] += meta.get("fee", 0)
    sol = []
    out_i = min(range(len(deltas)), key=lambda i: deltas[i])
    in_i = max(range(len(deltas)), key=lambda i: deltas[i])
    amt = min(-deltas[out_i], deltas[in_i]) / LAMPORTS
    if amt >= min_sol:
        sol.append({
            **base, "kind": "SOL", "mint": WSOL, "symbol": "SOL",
            "amount": round(amt, 4), "from": keys[out_i], "to": keys[in_i],
        })
    agg = {}
    for side, lst in (("pre", meta.get("preTokenBalances") or []),
                      ("post", meta.get("postTokenBalances") or [])):
        for b in lst:
            owner = b.get("owner") or keys[b["accountIndex"]]
            v = float(b["uiTokenAmount"].get("uiAmountString") or 0)
            k = (owner, b["mint"])
            agg[k] = agg.get(k, 0.0) + (v if side == "post" else -v)
    by_mint = {}
    for (owner, mint), d in agg.items():
        by_mint.setdefault(mint, []).append((d, owner))
    toks = []
    for mint, lst in by_mint.items():
        neg = min(lst)
        pos = max(lst)
        amt = min(-neg[0], pos[0])
        if amt >= token_floor.get(mint, 1000.0) and mint != WSOL:
            toks.append({
                **base, "kind": "TOKEN", "mint": mint,
                "symbol": STABLE_MINTS.get(mint, mint[:6] + ".."),
                "amount": round(amt, 4), "from": neg[1], "to": pos[1],
            })
    return sol, toks


def scan_blocks(url: str, slots: int, min_sol_floor: float, sleep: float, start_slot=None):
    head = start_slot or rpc(url, "getSlot", [{"commitment": "finalized"}])
    if head is None:
        raise SystemExit("could not reach Solana RPC")
    sol_ev, tok_ev, scanned = [], [], 0
    for slot in range(head, head - slots, -1):
        blk = rpc(url, "getBlock", [slot, {
            "encoding": "json",
            "maxSupportedTransactionVersion": 1,
            "transactionDetails": "full",
            "rewards": False,
        }])
        time.sleep(sleep)
        if not blk:
            continue
        scanned += 1
        for tx in blk["transactions"]:
            s, t = extract(tx, slot, blk.get("blockTime"), min_sol_floor, {})
            sol_ev += s
            tok_ev += t
    return {
        "head_slot": head,
        "slots_requested": slots,
        "blocks_scanned": scanned,
        "sol_events": sol_ev,
        "token_events": tok_ev,
    }


def resolve_rpc(cli_rpc: Optional[str]) -> str:
    """Return the RPC URL. Never print it: it may contain an API key."""
    return cli_rpc or os.environ.get("SOLANA_RPC_URL") or DEFAULT_RPC


def rpc_label(url: str) -> str:
    return "public Solana RPC" if url == DEFAULT_RPC else "custom RPC"


# --- CoinGecko API (key in header only; never logged or written to files) ---

def _api_key() -> str:
    key = (os.environ.get("COINGECKO_API_KEY") or "").strip()
    if not key:
        raise SystemExit("set COINGECKO_API_KEY in the environment (see .env.example). Do not commit it.")
    return key


def _sanitize(text: str, secret: str) -> str:
    if not secret:
        return text
    return text.replace(secret, "***")


class CoinGecko:
    def __init__(self, key: str, pause: float = 0.15):
        self.key = key
        self.pause = pause
        self.base = PRO_API
        self.header_name = "x-cg-pro-api-key"
        self._switched = False

    def get(self, path: str, params: Optional[dict] = None) -> Any:
        q = urllib.parse.urlencode({k: v for k, v in (params or {}).items() if v is not None})
        url = self.base + path + (("?" + q) if q else "")
        req = urllib.request.Request(url, headers={
            self.header_name: self.key,
            "accept": "application/json",
            "user-agent": "solwhale-brief/0.1",
        })
        try:
            with urllib.request.urlopen(req, timeout=45) as r:
                data = json.load(r)
            if self.pause:
                time.sleep(self.pause)
            return data
        except urllib.error.HTTPError as e:
            body = e.read()[:400].decode("utf-8", "replace")
            if e.code in (401, 403) and not self._switched:
                # Complimentary Analyst keys usually use the Pro host; fall back once.
                self._switched = True
                self.base = DEMO_API
                self.header_name = "x-cg-demo-api-key"
                return self.get(path, params)
            raise RuntimeError(_sanitize(f"CoinGecko HTTP {e.code}: {body}", self.key)) from None
        except urllib.error.URLError as e:
            raise RuntimeError(f"CoinGecko network error: {type(e.reason).__name__}") from None

    def simple_prices(self, mints: List[str]) -> Dict[str, float]:
        out: Dict[str, float] = {}
        # SOL via coin id
        sol = self.get("/simple/price", {"ids": "solana", "vs_currencies": "usd"})
        if isinstance(sol, dict) and sol.get("solana", {}).get("usd") is not None:
            out[WSOL] = float(sol["solana"]["usd"])
        uniq = []
        seen = set()
        for m in mints:
            if m and m != WSOL and m not in seen:
                seen.add(m)
                uniq.append(m)
        for i in range(0, len(uniq), 30):
            chunk = uniq[i:i + 30]
            d = self.get("/simple/token_price/solana", {
                "contract_addresses": ",".join(chunk),
                "vs_currencies": "usd",
            })
            if not isinstance(d, dict):
                continue
            # Response keys may vary in case
            lower = {k.lower(): v for k, v in d.items()}
            for m in chunk:
                rec = lower.get(m.lower())
                if rec and rec.get("usd") is not None:
                    out[m] = float(rec["usd"])
        return out

    def token_market(self, mint: str) -> dict:
        return self.get(f"/onchain/networks/solana/tokens/{mint}", {
            "include": "top_pools",
            "include_composition": "true",
        }) or {}

    def token_info(self, mint: str) -> dict:
        return self.get(f"/onchain/networks/solana/tokens/{mint}/info") or {}

    def top_holders(self, mint: str, holders: int = 10) -> dict:
        return self.get(f"/onchain/networks/solana/tokens/{mint}/top_holders", {
            "holders": str(holders),
        }) or {}

    def megafilter(self, **params) -> dict:
        params.setdefault("networks", "solana")
        return self.get("/onchain/pools/megafilter", params) or {}


def _attr(obj: dict, *keys, default=None):
    cur = obj or {}
    if "data" in cur and isinstance(cur["data"], dict) and "attributes" in cur["data"]:
        cur = cur["data"]
    if "attributes" in cur and isinstance(cur["attributes"], dict):
        cur = cur["attributes"]
    for k in keys:
        if not isinstance(cur, dict) or k not in cur or cur[k] is None:
            return default
        cur = cur[k]
    return cur


def _f(v) -> Optional[float]:
    if v is None or v == "":
        return None
    try:
        return float(v)
    except (TypeError, ValueError):
        return None


def _pool_row(inc: dict) -> dict:
    pa = inc.get("attributes") or {}
    return {
        "id": inc.get("id"),
        "name": pa.get("name"),
        "address": pa.get("address"),
        "reserve_usd": _f(pa.get("reserve_in_usd")),
        "volume_24h_usd": _f((pa.get("volume_usd") or {}).get("h24") if isinstance(pa.get("volume_usd"), dict) else pa.get("volume_usd")),
        "created_at": pa.get("pool_created_at") or pa.get("created_at"),
        "dex": pa.get("dex_id") or pa.get("dex_name"),
    }


def _pool_from_market(market: dict) -> dict:
    """Pick the included top pool with the largest reserve, not just the first id."""
    data = market.get("data") or {}
    attrs = data.get("attributes") or {}
    included = market.get("included") or []
    rel_ids = {r.get("id") for r in ((data.get("relationships") or {}).get("top_pools") or {}).get("data") or []}
    candidates = []
    for inc in included:
        if inc.get("type") in ("pool", "onchain_pool") and (not rel_ids or inc.get("id") in rel_ids):
            row = _pool_row(inc)
            if row.get("reserve_usd") is not None:
                candidates.append(row)
    if candidates:
        return max(candidates, key=lambda r: r["reserve_usd"] or 0)
    if attrs.get("total_reserve_in_usd") is not None:
        return {"reserve_usd": _f(attrs.get("total_reserve_in_usd")), "name": None, "address": None, "created_at": None, "volume_24h_usd": None, "dex": None, "id": None}
    return {}


def pool_age_hours(created_at: Optional[str], now: Optional[_dt.datetime] = None) -> Optional[float]:
    if not created_at:
        return None
    raw = created_at.replace("Z", "+00:00")
    try:
        ts = _dt.datetime.fromisoformat(raw)
    except ValueError:
        return None
    if ts.tzinfo is None:
        ts = ts.replace(tzinfo=_dt.timezone.utc)
    now = now or _dt.datetime.now(_dt.timezone.utc)
    return max(0.0, (now - ts).total_seconds() / 3600.0)


def enrich_mint(cg: CoinGecko, mint: str, now: Optional[_dt.datetime] = None) -> dict:
    ctx: Dict[str, Any] = {"mint": mint, "source": "CoinGecko API"}
    if mint == WSOL:
        ctx["symbol"] = "SOL"
        ctx["name"] = "Solana"
        ctx["notes"] = ["Priced as Solana (CoinGecko coin id solana)."]
        return ctx
    try:
        market = cg.token_market(mint)
    except RuntimeError as e:
        ctx["error"] = str(e)
        market = {}
    try:
        info = cg.token_info(mint)
    except RuntimeError as e:
        ctx.setdefault("error", str(e))
        info = {}
    try:
        holders = cg.top_holders(mint, 10)
    except RuntimeError:
        holders = {}

    mattrs = (market.get("data") or {}).get("attributes") or {}
    iattrs = (info.get("data") or {}).get("attributes") or {}
    if iattrs.get("symbol"):
        ctx["symbol"] = iattrs["symbol"]
    elif mattrs.get("symbol"):
        ctx["symbol"] = mattrs["symbol"]
    ctx["name"] = iattrs.get("name") or mattrs.get("name")
    ctx["coingecko_coin_id"] = iattrs.get("coingecko_coin_id") or mattrs.get("coingecko_coin_id")
    px = _f(mattrs.get("price_usd"))
    if px is not None:
        ctx["onchain_price_usd"] = px
    ctx["fdv_usd"] = _f(mattrs.get("fdv_usd"))
    ctx["volume_24h_usd"] = _f((mattrs.get("volume_usd") or {}).get("h24") if isinstance(mattrs.get("volume_usd"), dict) else mattrs.get("volume_usd"))
    ctx["gt_score"] = _f(iattrs.get("gt_score"))
    ctx["gt_verified"] = iattrs.get("gt_verified")
    ctx["mint_authority"] = iattrs.get("mint_authority")
    ctx["freeze_authority"] = iattrs.get("freeze_authority")
    ctx["is_honeypot"] = iattrs.get("is_honeypot")
    ctx["holders_count"] = (iattrs.get("holders") or {}).get("count") if isinstance(iattrs.get("holders"), dict) else None
    dist = (iattrs.get("holders") or {}).get("distribution_percentage") if isinstance(iattrs.get("holders"), dict) else None
    ctx["top10_pct"] = _f((dist or {}).get("top_10")) if dist else None
    pool = _pool_from_market(market)
    pool["age_hours"] = pool_age_hours(pool.get("created_at"), now=now)
    ctx["pool"] = pool
    hattrs = ((holders.get("data") or {}).get("attributes") or {})
    rows = hattrs.get("holders") or []
    ctx["top_holders"] = [
        {
            "rank": h.get("rank"),
            "address": h.get("address"),
            "label": h.get("label") or h.get("wallet_tag"),
            "percentage": _f(h.get("percentage")),
        }
        for h in rows[:10]
    ]
    return ctx


def attach_prices_and_context(scan: dict, prices: Dict[str, float], contexts: Dict[str, dict], min_usd: float, generated_at: str) -> dict:
    events = []
    unpriced = 0
    for e in scan["sol_events"] + scan["token_events"]:
        ev = dict(e)
        mint = ev["mint"]
        ctx = contexts.get(mint) or {}
        if ctx.get("symbol") and ev["mint"] != WSOL:
            ev["symbol"] = ctx["symbol"]
        p = prices.get(mint)
        if p is None and mint in STABLE_MINTS:
            # Still prefer CoinGecko; if the simple endpoint missed it, try on-chain price.
            p = (ctx or {}).get("onchain_price_usd")
        if p is None:
            p = (ctx or {}).get("onchain_price_usd")
        if p is None:
            unpriced += 1
            continue
        ev["price_usd"] = p
        ev["usd"] = round(ev["amount"] * p, 2)
        ev["price_source"] = "CoinGecko API"
        ev["context"] = {
            "mint_authority": ctx.get("mint_authority"),
            "freeze_authority": ctx.get("freeze_authority"),
            "is_honeypot": ctx.get("is_honeypot"),
            "gt_score": ctx.get("gt_score"),
            "gt_verified": ctx.get("gt_verified"),
            "holders_count": ctx.get("holders_count"),
            "top10_pct": ctx.get("top10_pct"),
            "pool": ctx.get("pool") or {},
            "coingecko_coin_id": ctx.get("coingecko_coin_id"),
            "name": ctx.get("name"),
        }
        ev["flags"] = event_flags(ev)
        if ev["usd"] >= min_usd:
            events.append(ev)
    events.sort(key=lambda x: -x["usd"])
    return {
        "generated_at": generated_at,
        "timezone": "UTC",
        "head_slot": scan["head_slot"],
        "slots_requested": scan["slots_requested"],
        "blocks_scanned": scan["blocks_scanned"],
        "min_usd": min_usd,
        "sol_usd": prices.get(WSOL),
        "price_source": "CoinGecko API",
        "events": events,
        "unpriced_candidates": unpriced,
        "tokens": contexts,
    }


def event_flags(ev: dict) -> List[str]:
    flags = []
    mint = ev.get("mint")
    # Attached "top pool" is not necessarily the venue of this transfer.
    # For SOL and known stables, still show the raw CoinGecko fields in the table,
    # but do not raise pool or issuer flags that would read as warnings.
    known_stable = mint in STABLE_MINTS or mint == WSOL
    ctx = ev.get("context") or {}
    pool = ctx.get("pool") or {}
    reserve = _f(pool.get("reserve_usd"))
    usd = ev.get("usd") or 0
    if not known_stable:
        if reserve is not None and reserve < THIN_RESERVE_USD:
            flags.append("thin_pool_liquidity")
        if reserve and reserve > 0 and usd / reserve >= TRANSFER_SHARE_WARN:
            flags.append("transfer_large_vs_pool")
        age = _f(pool.get("age_hours"))
        if age is not None and age < NEW_POOL_HOURS:
            flags.append("new_pool")
        if str(ctx.get("mint_authority") or "").lower() in ("yes", "true", "present"):
            flags.append("mint_authority_present")
        if str(ctx.get("freeze_authority") or "").lower() in ("yes", "true", "present"):
            flags.append("freeze_authority_present")
        hp = ctx.get("is_honeypot")
        if hp is True or str(hp).lower() == "true":
            flags.append("listed_as_honeypot")
        top10 = _f(ctx.get("top10_pct"))
        if top10 is not None and top10 >= 50:
            flags.append("concentrated_holders")
    return flags


def compose_brief(snapshot: dict, new_pools: Optional[list] = None) -> dict:
    ev = snapshot.get("events") or []
    biggest = ev[:5]
    thin = [e for e in ev if "thin_pool_liquidity" in e.get("flags", []) or "transfer_large_vs_pool" in e.get("flags", [])]
    newish = [e for e in ev if "new_pool" in e.get("flags", [])]
    notes = []
    if biggest:
        e = biggest[0]
        notes.append(
            f"Largest priced move in this window: {fmt_usd(e['usd'])} of {e['symbol']} "
            f"({fmt_amt(e['amount'])}) from {short(e['from'])} to {short(e['to'])}."
        )
    else:
        notes.append("No transfers in this window met the USD floor after CoinGecko pricing.")
    if thin:
        notes.append(
            f"{len(thin)} transfer(s) involve a pool with thin liquidity relative to the move "
            f"or under {fmt_usd(THIN_RESERVE_USD)} reserve (CoinGecko / GeckoTerminal pool data)."
        )
    if newish:
        notes.append(
            f"{len(newish)} transfer(s) touch a pool first seen in the last {int(NEW_POOL_HOURS)} hours."
        )
    if snapshot.get("unpriced_candidates"):
        notes.append(
            f"{snapshot['unpriced_candidates']} smaller or unlisted token-balance change(s) had no "
            "CoinGecko price and were left unvalued; they are not counted in the USD totals."
        )
    thin_new = [
        p for p in (new_pools or [])
        if (p.get("reserve_usd") or 0) < 1000 and (p.get("volume_24h_usd") or 0) > 10_000
    ]
    if thin_new:
        notes.append(
            f"{len(thin_new)} newly seen Solana pool(s) report 24-hour volume far above a reserve "
            "under $1,000 (CoinGecko on-chain megafilter). Those volume figures are quoted as published."
        )
    return {
        "headline": "SolWhale Brief",
        "window": (
            f"{snapshot['blocks_scanned']} finalized blocks "
            f"(head slot {snapshot['head_slot']}, {snapshot['slots_requested']} requested)"
        ),
        "min_usd": snapshot.get("min_usd"),
        "sol_usd": snapshot.get("sol_usd"),
        "event_count": len(ev),
        "total_usd": round(sum(e.get("usd") or 0 for e in ev), 2),
        "notes": notes,
        "biggest": [
            {"usd": e["usd"], "symbol": e["symbol"], "amount": e["amount"],
             "from": e["from"], "to": e["to"], "signature": e["signature"],
             "flags": e.get("flags") or []}
            for e in biggest
        ],
        "thin_liquidity": [
            {"usd": e["usd"], "symbol": e["symbol"], "signature": e["signature"],
             "reserve_usd": (e.get("context") or {}).get("pool", {}).get("reserve_usd"),
             "flags": e.get("flags") or []}
            for e in thin[:8]
        ],
        "new_pools_in_events": [
            {"usd": e["usd"], "symbol": e["symbol"],
             "pool_created_at": (e.get("context") or {}).get("pool", {}).get("created_at"),
             "age_hours": (e.get("context") or {}).get("pool", {}).get("age_hours")}
            for e in newish[:8]
        ],
        "notable_new_pools": new_pools or [],
    }


def fetch_new_pools(cg: CoinGecko) -> list:
    try:
        raw = cg.megafilter(
            networks="solana",
            sort="h24_volume_usd_desc",
            pool_age_max=24,
            page=1,
        )
    except RuntimeError as e:
        print(f"[warn] megafilter: {e}", file=sys.stderr)
        return []
    out = []
    for row in (raw.get("data") or []):
        a = row.get("attributes") or {}
        created = a.get("pool_created_at") or a.get("created_at")
        age = pool_age_hours(created)
        if age is None or age > 48:
            continue
        out.append({
            "name": a.get("name"),
            "address": a.get("address"),
            "reserve_usd": _f(a.get("reserve_in_usd")),
            "volume_24h_usd": _f((a.get("volume_usd") or {}).get("h24") if isinstance(a.get("volume_usd"), dict) else a.get("volume_usd")),
            "created_at": created,
            "age_hours": age,
            "dex": a.get("dex_id") or a.get("dex_name"),
        })
    out.sort(key=lambda r: (r.get("volume_24h_usd") or 0), reverse=True)
    return out[:8]


# --- formatting / render ---

def short(a: str) -> str:
    if not a or len(a) < 10:
        return a or ""
    return a[:4] + ".." + a[-4:]


def fmt_usd(v) -> str:
    if v is None:
        return "—"
    n = float(v)
    if abs(n) >= 1_000_000:
        return f"${n/1_000_000:.2f}M"
    if abs(n) >= 1_000:
        return f"${n:,.0f}"
    if abs(n) >= 1:
        return f"${n:,.2f}"
    return f"${n:.6f}"


def fmt_amt(v) -> str:
    n = float(v)
    if n >= 1000:
        return f"{n:,.2f}"
    return f"{n:.4f}"


def fmt_hours(v) -> str:
    if v is None:
        return "—"
    if v < 1:
        return f"{int(v*60)} min"
    if v < 48:
        return f"{v:.1f} h"
    return f"{v/24:.1f} d"


def iso_local(ts: Optional[int]) -> str:
    if not ts:
        return "—"
    return _dt.datetime.fromtimestamp(int(ts), tz=_dt.timezone.utc).strftime("%Y-%m-%d %H:%M UTC")


def flag_label(f: str) -> str:
    return {
        "thin_pool_liquidity": "Thin pool liquidity",
        "transfer_large_vs_pool": "Transfer is large vs pool reserve",
        "new_pool": "Pool opened in the last 48 hours",
        "mint_authority_present": "Mint authority listed as present",
        "freeze_authority_present": "Freeze authority listed as present",
        "listed_as_honeypot": "CoinGecko Token Info lists is_honeypot as true",
        "concentrated_holders": "Top 10 holders ≥ 50% of supply",
    }.get(f, f)


def render_html(snapshot: dict, brief: dict) -> str:
    ev = snapshot.get("events") or []
    notes = "".join(f"<li>{html.escape(n)}</li>" for n in brief.get("notes") or [])
    bars = []
    top = ev[:8]
    mx = max([e["usd"] for e in top] or [1])
    for e in top:
        bars.append(
            "<div class='bar'><span>{} {}&rarr;{}</span>"
            "<i style='width:{}%'></i><b>{}</b></div>".format(
                html.escape(str(e["symbol"])),
                html.escape(short(e["from"])),
                html.escape(short(e["to"])),
                max(2, int(100 * e["usd"] / mx)),
                html.escape(fmt_usd(e["usd"])),
            )
        )
    rows = []
    for e in ev:
        ctx = e.get("context") or {}
        pool = ctx.get("pool") or {}
        flags = " ".join(
            f"<span class='tag'>{html.escape(flag_label(f))}</span>" for f in (e.get("flags") or [])
        ) or "—"
        reserve = fmt_usd(pool.get("reserve_usd"))
        age = fmt_hours(pool.get("age_hours"))
        top10 = f"{ctx['top10_pct']:.1f}%" if ctx.get("top10_pct") is not None else "—"
        mint_a = ctx.get("mint_authority") if ctx.get("mint_authority") is not None else "—"
        freeze_a = ctx.get("freeze_authority") if ctx.get("freeze_authority") is not None else "—"
        hp = ctx.get("is_honeypot") if ctx.get("is_honeypot") is not None else "—"
        gt = f"{ctx['gt_score']:.0f}" if ctx.get("gt_score") is not None else "—"
        rows.append(
            "<tr>"
            f"<td>{html.escape(iso_local(e.get('time')))}</td>"
            f"<td>{html.escape(fmt_usd(e['usd']))}</td>"
            f"<td>{html.escape(str(e['symbol']))}<div class='muted'>{html.escape(fmt_amt(e['amount']))}</div></td>"
            f"<td><a href='https://solscan.io/account/{html.escape(e['from'])}'>{html.escape(short(e['from']))}</a>"
            f" → <a href='https://solscan.io/account/{html.escape(e['to'])}'>{html.escape(short(e['to']))}</a></td>"
            f"<td>{html.escape(reserve)}<div class='muted'>age {html.escape(age)}</div></td>"
            f"<td>mint {html.escape(str(mint_a))}<br>freeze {html.escape(str(freeze_a))}"
            f"<div class='muted'>honeypot {html.escape(str(hp))}; GT rating {html.escape(gt)}</div></td>"
            f"<td>{html.escape(top10)}</td>"
            f"<td>{flags}</td>"
            f"<td><a href='https://solscan.io/tx/{html.escape(e['signature'])}'>{html.escape(e['signature'][:10])}..</a></td>"
            "</tr>"
        )
    new_pool_rows = []
    for p in brief.get("notable_new_pools") or []:
        new_pool_rows.append(
            "<tr>"
            f"<td>{html.escape(str(p.get('name') or '—'))}</td>"
            f"<td>{html.escape(p.get('dex') or '—')}</td>"
            f"<td>{html.escape(fmt_usd(p.get('reserve_usd')))}</td>"
            f"<td>{html.escape(fmt_usd(p.get('volume_24h_usd')))}</td>"
            f"<td>{html.escape(fmt_hours(p.get('age_hours')))}</td>"
            f"<td>{html.escape((p.get('address') or '')[:8] + '..') if p.get('address') else '—'}</td>"
            "</tr>"
        )
    if not new_pool_rows:
        new_pool_rows.append("<tr><td colspan='6' class='muted'>No megafilter rows in this snapshot, or the endpoint was unavailable.</td></tr>")

    generated = html.escape(snapshot.get("generated_at") or "")
    return f"""<!doctype html>
<html lang="en">
<head>
<meta charset="utf-8">
<meta name="viewport" content="width=device-width, initial-scale=1">
<title>SolWhale Brief — CoinGecko-priced whale transfers</title>
<meta name="description" content="Read-only brief of large Solana transfers, priced with CoinGecko and annotated with GeckoTerminal pool, token-flag and holder data.">
<style>
:root {{
  --bg:#0b1020; --card:#141a2e; --ink:#e8eaf2; --muted:#9aa3b8; --line:#232a44;
  --accent:#8b7cff; --warn:#e6b45c; --ok:#7dcea0; --light:#f4f6fb;
}}
* {{ box-sizing:border-box; }}
body {{ margin:0; background:var(--bg); color:var(--ink); font:16px/1.45 ui-sans-serif, system-ui, -apple-system, Segoe UI, sans-serif; }}
a {{ color:var(--accent); text-decoration:none; }}
a:hover {{ text-decoration:underline; }}
header {{ padding:2.2rem 1.4rem 1rem; max-width:1120px; margin:0 auto; }}
h1 {{ font-size:2rem; margin:0 0 .4rem; letter-spacing:-0.02em; }}
.sub {{ color:var(--muted); max-width:48rem; }}
.wrap {{ max-width:1120px; margin:0 auto; padding:0 1.4rem 3rem; }}
.card {{ background:var(--card); border:1px solid var(--line); border-radius:14px; padding:1.1rem 1.2rem; margin:1rem 0; }}
.stats {{ display:flex; flex-wrap:wrap; gap:1rem; }}
.stat {{ min-width:9rem; }}
.stat b {{ display:block; font-size:1.35rem; }}
.stat span {{ color:var(--muted); font-size:.85rem; }}
h2 {{ font-size:1.15rem; margin:0 0 .8rem; }}
ol.notes, ul.notes {{ margin:.2rem 0 .6rem 1.2rem; }}
.bar {{ display:flex; gap:10px; align-items:center; margin:6px 0; }}
.bar span {{ width:240px; font-size:.82rem; color:var(--muted); }}
.bar i {{ background:var(--accent); height:12px; display:block; border-radius:6px; }}
.bar b {{ font-size:.9rem; }}
table {{ width:100%; border-collapse:collapse; font-size:.88rem; }}
th, td {{ text-align:left; padding:.55rem .45rem; border-bottom:1px solid var(--line); vertical-align:top; }}
th {{ color:var(--muted); font-weight:600; font-size:.75rem; text-transform:uppercase; letter-spacing:.04em; }}
.muted {{ color:var(--muted); font-size:.78rem; }}
.tag {{ display:inline-block; background:#2a2248; color:#d9d2ff; border-radius:999px; padding:.12rem .5rem; margin:0 4px 4px 0; font-size:.72rem; }}
.attr {{ background:var(--light); color:#0d1217; border-radius:14px; padding:1rem 1.1rem; margin:1.4rem 0 0; }}
.attr p {{ margin:.2rem 0 .6rem; font-size:.92rem; }}
.attr .row {{ display:flex; flex-wrap:wrap; gap:1.4rem; align-items:center; }}
.attr img {{ height:28px; width:auto; display:block; }}
.attr .cgchip {{ background:#0d1217; border-radius:8px; padding:.35rem .6rem; display:inline-flex; align-items:center; }}
.disc {{ color:var(--muted); font-size:.82rem; margin-top:1.2rem; }}
</style>
</head>
<body>
<header>
  <h1>SolWhale Brief</h1>
  <p class="sub">A read-only look at large Solana transfers in a recent finalized-block window.
  Each move is priced with the CoinGecko API. Pool liquidity, pool age, token flags and holder
  concentration come from CoinGecko / GeckoTerminal on-chain endpoints.</p>
</header>
<div class="wrap">
  <section class="card stats">
    <div class="stat"><b>{html.escape(fmt_usd(brief.get('total_usd')))}</b><span>priced volume in window</span></div>
    <div class="stat"><b>{brief.get('event_count', 0)}</b><span>transfers ≥ {html.escape(fmt_usd(brief.get('min_usd')))}</span></div>
    <div class="stat"><b>{snapshot.get('blocks_scanned', 0)}</b><span>finalized blocks read</span></div>
    <div class="stat"><b>{html.escape(fmt_usd(brief.get('sol_usd')))}</b><span>SOL price (CoinGecko)</span></div>
  </section>
  <section class="card">
    <h2>What this window shows</h2>
    <p class="muted">{html.escape(brief.get('window') or '')}. Snapshot {generated}. Solana data from {html.escape(snapshot.get('rpc_label') or 'Solana RPC')} (read-only). Prices and context from CoinGecko API.</p>
    <ol class="notes">{notes}</ol>
  </section>
  <section class="card">
    <h2>Largest priced moves</h2>
    {''.join(bars) or '<p class="muted">None in this window.</p>'}
    <p class="muted">Price data by CoinGecko. Not financial advice. The transfer heuristic pairs the largest net outflow with the largest net inflow in a transaction, so swaps or moves between accounts of the same entity can appear as transfers.</p>
  </section>
  <section class="card">
    <h2>Transfers with CoinGecko context</h2>
    <table>
      <thead><tr>
        <th>Time (UTC)</th><th>USD</th><th>Asset</th><th>From → To</th>
        <th>Deepest listed pool / age</th><th>Token flags</th><th>Top 10 holders</th><th>Notes</th><th>Tx</th>
      </tr></thead>
      <tbody>
        {''.join(rows) or '<tr><td colspan="9" class="muted">No priced events in this snapshot.</td></tr>'}
      </tbody>
    </table>
    <p class="muted">Mint / freeze authority, honeypot flag, GT rating, holder count and top-10 share are quoted from CoinGecko Token Info. Pool reserve and age are the deepest top pool CoinGecko returned for that mint; that pool is not necessarily the venue of this transfer. "—" means the endpoint did not return that field.</p>
  </section>
  <section class="card">
    <h2>Notable new Solana pools (last 24 hours)</h2>
    <p class="muted">From the CoinGecko on-chain megafilter, network id <code>solana</code>, pools first seen in the last 24 hours, ordered by 24-hour volume. On-chain data provided by GeckoTerminal.</p>
    <table>
      <thead><tr><th>Pool</th><th>DEX</th><th>Reserve</th><th>24h volume</th><th>Age</th><th>Address</th></tr></thead>
      <tbody>{''.join(new_pool_rows)}</tbody>
    </table>
  </section>
  <section class="attr" id="attribution">
    <p><strong>Data provided by CoinGecko.</strong> On-chain data provided by GeckoTerminal. Official logos from the <a href="https://brand.coingecko.com/resources/brand-kit">CoinGecko brand kit</a>.</p>
    <div class="row">
      <a class="cgchip" href="{CG_HOME}" title="CoinGecko"><img src="assets/coingecko-lockup.svg" alt="CoinGecko"></a>
      <a href="{GT_HOME}" title="GeckoTerminal"><img src="assets/geckoterminal-lockup.svg" alt="GeckoTerminal"></a>
      <a href="{CG_API}">CoinGecko API</a>
    </div>
  </section>
  <p class="disc">SolWhale Brief is a SolWhale Labs project. It is read-only: it never asks for a wallet, never signs, and never holds keys. Figures are a sample of recent finalized blocks, not a complete chain index. This is not financial advice and not a recommendation to buy, sell or hold any asset.</p>
</div>
</body>
</html>
"""


def write_outputs(snapshot: dict, brief: dict, outdir: str) -> None:
    os.makedirs(outdir, exist_ok=True)
    # Never persist secrets.
    snap = json.loads(json.dumps(snapshot))
    for bad in ("api_key", "rpc_url", "SOLANA_RPC_URL", "COINGECKO_API_KEY"):
        snap.pop(bad, None)
    with open(os.path.join(outdir, "data.json"), "w") as f:
        json.dump({"snapshot": snap, "brief": brief}, f, indent=2)
        f.write("\n")
    page = render_html(snap, brief)
    with open(os.path.join(outdir, "index.html"), "w") as f:
        f.write(page)
    # Markdown brief for the README / judges who prefer text
    lines = [
        "# SolWhale Brief",
        "",
        f"- Generated: {snap.get('generated_at')}",
        f"- Window: {brief.get('window')}",
        f"- USD floor: {fmt_usd(brief.get('min_usd'))}",
        f"- SOL price (CoinGecko): {fmt_usd(brief.get('sol_usd'))}",
        f"- Priced transfers: {brief.get('event_count')}, total {fmt_usd(brief.get('total_usd'))}",
        f"- Price source: CoinGecko API. On-chain context: GeckoTerminal via CoinGecko API.",
        "",
        "## Notes",
        "",
    ]
    for n in brief.get("notes") or []:
        lines.append(f"- {n}")
    lines += ["", "## Largest priced moves", "",
              "| USD | Asset | Amount | From | To | Tx |",
              "|---|---|---|---|---|---|"]
    for e in (snap.get("events") or [])[:15]:
        lines.append(
            f"| {e['usd']:,.0f} | {e['symbol']} | {e['amount']} | {short(e['from'])} | {short(e['to'])} | {e['signature'][:12]}.. |"
        )
    lines += ["", "Data provided by CoinGecko. On-chain data provided by GeckoTerminal. Not financial advice.", ""]
    with open(os.path.join(outdir, "brief.md"), "w") as f:
        f.write("\n".join(lines))


def now_utc() -> str:
    return _dt.datetime.now(_dt.timezone.utc).strftime("%Y-%m-%dT%H:%M:%SZ")


def cmd_run(a) -> None:
    url = resolve_rpc(a.rpc)
    label = rpc_label(url)
    print(f"scanning {a.slots} finalized slots via {label}…", flush=True)
    scan = scan_blocks(url, a.slots, a.min_sol, a.sleep)
    print(f"read {scan['blocks_scanned']} blocks; {len(scan['sol_events'])} SOL candidates, {len(scan['token_events'])} token candidates", flush=True)
    cg = CoinGecko(_api_key())
    mints = [WSOL] + [e["mint"] for e in scan["token_events"]]
    print("fetching CoinGecko prices…", flush=True)
    prices = cg.simple_prices(mints)
    # Price first, then attach on-chain context only for mints that clear the USD floor.
    prelim = attach_prices_and_context(scan, prices, {}, a.min_usd, now_utc())
    need = []
    seen = set()
    for e in prelim["events"]:
        m = e["mint"]
        if m not in seen:
            seen.add(m)
            need.append(m)
    if WSOL not in seen:
        need.append(WSOL)
        seen.add(WSOL)
    print(f"{len(prelim['events'])} transfers met {fmt_usd(a.min_usd)}; fetching context for {len(need)} mint(s)…", flush=True)
    contexts: Dict[str, dict] = {}
    now = _dt.datetime.now(_dt.timezone.utc)
    for m in need:
        contexts[m] = enrich_mint(cg, m, now=now)
        if m in prices:
            contexts[m]["onchain_price_usd"] = prices[m]
    print("fetching megafilter new pools…", flush=True)
    new_pools = fetch_new_pools(cg)
    generated = now_utc()
    snapshot = attach_prices_and_context(scan, prices, contexts, a.min_usd, generated)
    snapshot["rpc_label"] = label
    brief = compose_brief(snapshot, new_pools=new_pools)
    write_outputs(snapshot, brief, a.out)
    print(f"wrote {len(snapshot['events'])} priced events ≥ {fmt_usd(a.min_usd)} -> {a.out}/", flush=True)


def cmd_render(a) -> None:
    with open(a.snapshot) as f:
        payload = json.load(f)
    snapshot = payload.get("snapshot") or payload
    prior = payload.get("brief") or {}
    brief = compose_brief(snapshot, new_pools=prior.get("notable_new_pools"))
    write_outputs(snapshot, brief, a.out)
    print(f"rendered {a.out}/index.html from {a.snapshot}", flush=True)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)

    run = sub.add_parser("run", help="scan Solana, enrich with CoinGecko, write the static brief")
    run.add_argument("--rpc", default=None, help="RPC URL. Defaults to env SOLANA_RPC_URL, else the public Solana RPC. Never commit a keyed URL.")
    run.add_argument("--slots", type=int, default=400, help="number of recent finalized slots to scan")
    run.add_argument("--min-usd", type=float, default=50_000, help="USD floor after CoinGecko pricing")
    run.add_argument("--min-sol", type=float, default=50, help="pre-filter: smallest SOL move considered")
    run.add_argument("--sleep", type=float, default=0.05, help="seconds between block fetches")
    run.add_argument("--out", default="docs")
    run.set_defaults(func=cmd_run)

    rend = sub.add_parser("render", help="rebuild HTML from an existing snapshot (no API key needed)")
    rend.add_argument("--snapshot", default="docs/data.json")
    rend.add_argument("--out", default="docs")
    rend.set_defaults(func=cmd_render)

    a = ap.parse_args()
    a.func(a)


if __name__ == "__main__":
    main()
