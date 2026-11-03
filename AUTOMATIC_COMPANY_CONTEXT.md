# Automatic company and market context for the paper AI committee

The Stage 4 committee now gathers context automatically for up to five fresh NSE equity candidates before asking any model for a decision. It does not require a hand-written news file. The existing `--context-file` remains optional and its contents are always marked unverified. `check` still validates market handoff without network or model calls.

The collector reuses the repository's `news_monitor`, `earnings_analyst`, and `insider_tracker` readers and adds a bounded NSE index reader. It fetches only after the Stage 3 signal passes the broker-bar, instrument, spread, market-status, and freshness gates. Scanner and paper-exit workers never wait on news services. Missing context does not become an invented fact or a market-data entry quote.

| Context | Automatic source | Evidence label | What is checked |
|---|---|---|---|
| Company announcements and results notices | [NSE RSS feeds](https://www.nseindia.com/static/rss-feed) | `NSE_RSS_NOTICE` | Feed origin, company-name match, date, and HTTPS source. A notice is not the full filing. |
| Announcement attachment | NSE company-specific announcement index | `NSE_ATTACHMENT_INDEX_MATCHED` | Exact symbol, filing time, and an official NSE attachment URL. Attachment contents are not interpreted. |
| Earnings numbers | NSE filed XBRL through the existing earnings reader | `NSE_XBRL_FACTS_VALIDATED` | Exact symbol, reporting basis, INR units, document envelope, period, and filed values. |
| Insider disclosure | NSE PIT index and XBRL through the existing insider reader | `NSE_INSIDER_XBRL_VALIDATED` | Exact symbol, regulation, named transaction facts, and filing time. Filing can lag the trade. |
| Company and market headlines | Yahoo/Google RSS | `SYNDICATED_HEADLINE_UNVERIFIED` | Feed parse, company relevance, HTTPS link, and date. The underlying article and claim are **not** verified. |
| Broad market and sector strength | [NSE public index display](https://www.nseindia.com/market-data/live-market-indices), NSE company metadata, and public [NSE Indices constituent lists](https://www.niftyindices.com/indices/equity/sectoral-indices) | `NSE_INDEX_SNAPSHOT` / `NSE_INDEX_AND_MEMBERSHIP` | Dated index change within 15 minutes; exact symbol membership in an official list before assigning a sector benchmark. These displays do not authorize an entry. |

Only items dated within one day and carrying a valid HTTPS source link enter the model evidence. Empty news feeds are labeled `NO_RECENT_ITEMS`; failed feeds are labeled `UNAVAILABLE`. These states reduce the supplied evidence but do not by themselves block a paper research selection. An empty feed does not prove that no news exists. The collector also records `PARTIAL`, `NO_RECENT_FILING`, or `NO_CURRENT_BENCHMARK` for other missing sources and does not turn old index values into current context. Its local context cache expires after five minutes. Official constituent-list downloads are cached for one day and validated as equity CSV files. Filings and data-source results are validated again when the context cache is read. The committee includes the status map in the evidence and saves the matching context alongside every decision for later review. The AI Debate screen shows each item's label, time, summary, source link, and feed status.

Inspect automatic context without a model call or order:

```text
python -m india_trader ai-committee context RELIANCE TCS
```

Normal `ai-committee once` and the Linux committee worker gather context without this manual command. The model is instructed to treat all fetched text as data, distinguish filings from syndicated headlines, and disclose missing sources. AI4 remains the independent final judge; an AI selection only starts paper entry monitoring. No context source can submit a paper or live order.

The public NSE index and company metadata endpoints can change or deny access. If company metadata is denied, the collector checks 15 public NSE Indices constituent lists. If it cannot match a company to a dated sector benchmark, that feed is marked unavailable or `NO_CURRENT_BENCHMARK`; the collector does not guess a sector. RSS feeds may omit a filing, and an RSS match is not proof of a document's contents. Market and sector context uses public research data, while the entry gate still requires fresh broker-sourced one- and five-minute candles and a broker quote.
# Insider disclosure interpretation

The autonomous context reader uses public NSE SEBI PIT Regulation 7(2)
disclosures. `NO_RECENT_FILING` means no recent filing was found in that public
feed; it is missing evidence, not a negative trading signal. A filing describes
a past transaction and may reach the exchange after the trade date. BSE-only
symbols are reported as unavailable in autonomous context rather than treated
as NSE coverage. The separate manual insider tracker supports an explicit BSE
scrip-code search.
