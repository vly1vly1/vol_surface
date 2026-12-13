# Test fixtures

Small, trimmed snapshots of **public, unauthenticated market-data endpoints**
(DESIGN.md §3), captured 2026-12-13 ~14:00 UTC (a Sunday, so the CBOE chain is
Friday 2026-12-11's close). Public market data only — no account data, no
request headers. Rows were dropped (strike/expiry subsets); kept rows are
byte-for-byte what the venue returned.

| file | endpoint | subset |
|---|---|---|
| `hl_meta_and_ctxs_main.json` | Hyperliquid `metaAndAssetCtxs` | BTC, ETH, SOL, HYPE, PAXG + one delisted coin (MATIC); `marginTables` emptied |
| `hl_meta_and_ctxs_xyz.json` | Hyperliquid `metaAndAssetCtxs`, `dex: "xyz"` | the 11 xyz names in `config.UNIVERSE` + one delisted (xyz:VIX) |
| `hl_candles_xyz_MU_1m.json` | Hyperliquid `candleSnapshot` | xyz:MU 1m, 2026-12-11 20:45Z–21:15Z (around the 16:00 ET close) |
| `deribit_book_summary_btc.json` | Deribit `get_book_summary_by_currency?currency=BTC&kind=option` | 18DEC26, 29JAN27, 26MAR27 strike subsets |
| `deribit_book_summary_usdc.json` | Deribit `...currency=USDC&kind=option` | HYPE_USDC 18DEC26 + 26MAR27, 6 SOL_USDC rows, 6 XRP_USDC rows with `d` strikes |
| `cboe_MU.json` | CBOE `delayed_quotes/options/MU.json` | header + 261211 (expired at as_of), 261218, 270115, 270319 subsets + 4 zero-bid wing rows + 4 `B1MU` binary rows |
| `bybit_tickers_hype.json` | Bybit `/v5/market/tickers?category=option&baseCoin=HYPE` | 18DEC26 + 29JAN27 strike subsets |

Regenerate by fetching the same endpoints and trimming; keep the folder well
under 400 KB.
