# Genuine NSE/Upstox recovery results — 18 December 2026

This cloud job used the deployed safety gates and genuine provider inputs. It did not stage trades, invoke buys/sells, change strategy thresholds or alter paper accounts. Raw responses remain private in the existing trader volume. A BLOCKED result is unresolved evidence, not a successful adjustment. No source-code fix is claimed by this report.

The cloud Codex runner had no authenticated login. This job can run existing verified recovery logic and record results; it cannot independently implement new unsupported rights/demerger valuation rules.

```json
{
  "adjustments": {
    "CAMS.NS": {
      "captured_at": "2026-12-18T22:47:07.661701+05:30",
      "failure": {
        "error_category": "EvidenceRecoveryError",
        "locations": [
          {
            "function": "<module>",
            "line": 54,
            "module": "<stdin>"
          },
          {
            "function": "adjusted_bars",
            "line": 434,
            "module": "positional_evidence_recovery.py"
          },
          {
            "function": "_archived_action",
            "line": 403,
            "module": "positional_evidence_recovery.py"
          }
        ],
        "reason": "NSE_UPSTOX_CAPITAL_EVENT_SET_DISAGREES",
        "stage": "DAILY_HISTORY_RECOVERY"
      },
      "isin": "INE596I01020",
      "provider": "UPSTOX",
      "response_sha256": "72dac0514e7fb04ec4d0325732e50d3e0127d36b0eb8a8209d884cb05c225cee",
      "status": "BLOCKED"
    },
    "HEGAM.NS": {
      "captured_at": "2026-12-18T22:47:07.918166+05:30",
      "failure": {
        "error_category": "EvidenceRecoveryError",
        "locations": [
          {
            "function": "<module>",
            "line": 54,
            "module": "<stdin>"
          },
          {
            "function": "adjusted_bars",
            "line": 424,
            "module": "positional_evidence_recovery.py"
          }
        ],
        "reason": "DEMERGER_VERIFIED_PRICE_ADJUSTMENT_REQUIRED",
        "stage": "DAILY_HISTORY_RECOVERY"
      },
      "isin": "INE545A01024",
      "provider": "UPSTOX",
      "response_sha256": "de00b3e9f57986cfc8d2f06e050822fd7cf22ce2e797e3274bdbf4a60be86b1c",
      "status": "BLOCKED"
    },
    "HINDUNILVR.NS": {
      "captured_at": "2026-12-18T22:47:08.010650+05:30",
      "failure": {
        "error_category": "EvidenceRecoveryError",
        "locations": [
          {
            "function": "<module>",
            "line": 54,
            "module": "<stdin>"
          },
          {
            "function": "adjusted_bars",
            "line": 424,
            "module": "positional_evidence_recovery.py"
          }
        ],
        "reason": "DEMERGER_VERIFIED_PRICE_ADJUSTMENT_REQUIRED",
        "stage": "DAILY_HISTORY_RECOVERY"
      },
      "isin": "INE030A01027",
      "provider": "UPSTOX",
      "response_sha256": "aeea01b56dc5e425ba36c15863d57c9ab95a21cd1d0d5b347271682400cc97e7",
      "status": "BLOCKED"
    },
    "NATCOPHARM.NS": {
      "captured_at": "2026-12-18T22:47:08.098465+05:30",
      "failure": {
        "error_category": "EvidenceRecoveryError",
        "locations": [
          {
            "function": "<module>",
            "line": 54,
            "module": "<stdin>"
          },
          {
            "function": "adjusted_bars",
            "line": 426,
            "module": "positional_evidence_recovery.py"
          }
        ],
        "reason": "RIGHTS_VERIFIED_PRICE_ADJUSTMENT_REQUIRED",
        "stage": "DAILY_HISTORY_RECOVERY"
      },
      "isin": "INE987B01026",
      "provider": "UPSTOX",
      "response_sha256": "1f61b2ac73e285f70ae09830e2bd26ed996335cc3fe2bd506ad042acf6407640",
      "status": "BLOCKED"
    },
    "OLAELEC.NS": {
      "captured_at": "2026-12-18T22:47:08.197721+05:30",
      "failure": {
        "error_category": "EvidenceRecoveryError",
        "locations": [
          {
            "function": "<module>",
            "line": 54,
            "module": "<stdin>"
          },
          {
            "function": "adjusted_bars",
            "line": 426,
            "module": "positional_evidence_recovery.py"
          }
        ],
        "reason": "RIGHTS_VERIFIED_PRICE_ADJUSTMENT_REQUIRED",
        "stage": "DAILY_HISTORY_RECOVERY"
      },
      "isin": "INE0LXG01040",
      "provider": "UPSTOX",
      "response_sha256": "f225ccdb34613970a4034da30318fd0fed83de89247e5d7ec61291885d5ad40d",
      "status": "BLOCKED"
    },
    "VEDL.NS": {
      "captured_at": "2026-12-18T22:47:08.286564+05:30",
      "failure": {
        "error_category": "EvidenceRecoveryError",
        "locations": [
          {
            "function": "<module>",
            "line": 54,
            "module": "<stdin>"
          },
          {
            "function": "adjusted_bars",
            "line": 424,
            "module": "positional_evidence_recovery.py"
          }
        ],
        "reason": "DEMERGER_VERIFIED_PRICE_ADJUSTMENT_REQUIRED",
        "stage": "DAILY_HISTORY_RECOVERY"
      },
      "isin": "INE205A01025",
      "provider": "UPSTOX",
      "response_sha256": "0c039546ea8281faa7574d6d952447c8e64e15b2f9c2534cd68c3ce4182dbd18",
      "status": "BLOCKED"
    }
  },
  "as_of": "2026-12-18",
  "automatic_recovery": {
    "as_of": "2026-12-18",
    "evidence_quality": {
      "circuit_history_unverified": 0,
      "corporate_action_feed_missing": 0,
      "fully_verified_for_raw_screening": 490,
      "price_event_or_adjustment_review_required": 6,
      "raw_price_adjustment_unverified": 6,
      "scope": "SOURCE_FIELDS_ONLY_NOT_A_BUY_SIGNAL",
      "sector_missing": 0,
      "surveillance_unverified": 0
    },
    "members": 496,
    "orders_possible": false,
    "paper_only": true,
    "source_recovery": {
      "as_of": "2026-12-18",
      "captured_at": "2026-12-18T19:41:25.066965+05:30",
      "circuit_gap_details": {},
      "circuit_unknown": [],
      "circuit_verified": 496,
      "listing_dates": "PRESENT",
      "orders_possible": false,
      "paper_only": true,
      "price_blockers": {
        "CAMS.NS": "NSE_UPSTOX_CAPITAL_EVENT_SET_DISAGREES",
        "HEGAM.NS": "DEMERGER_VERIFIED_PRICE_ADJUSTMENT_REQUIRED",
        "HINDUNILVR.NS": "DEMERGER_VERIFIED_PRICE_ADJUSTMENT_REQUIRED",
        "NATCOPHARM.NS": "RIGHTS_VERIFIED_PRICE_ADJUSTMENT_REQUIRED",
        "OLAELEC.NS": "RIGHTS_VERIFIED_PRICE_ADJUSTMENT_REQUIRED",
        "VEDL.NS": "DEMERGER_VERIFIED_PRICE_ADJUSTMENT_REQUIRED"
      },
      "price_recovered": [
        "AIIL.NS",
        "ANANDRATHI.NS",
        "ANGELONE.NS",
        "AUROPHARMA.NS",
        "BAJAJ-AUTO.NS",
        "BRIGADE.NS",
        "CHOICEIN.NS",
        "CONCORDBIO.NS",
        "CUB.NS",
        "CUPID.NS",
        "CYIENT.NS",
        "ECLERX.NS",
        "IRB.NS",
        "KAJARIACER.NS",
        "KOTAKBANK.NS",
        "LALPATHLAB.NS",
        "LICI.NS",
        "MCX.NS",
        "NUVAMA.NS",
        "PVRINOX.NS",
        "TDPOWERSYS.NS",
        "TECHM.NS",
        "TRENT.NS",
        "WELSPUNLIV.NS",
        "WIPRO.NS",
        "ZEEL.NS",
        "ZFCVINDIA.NS",
        "ZYDUSLIFE.NS"
      ],
      "retry_after": "2026-12-19T01:41:25.066965+05:30",
      "schema": 4,
      "status": "SOURCE_RECOVERY_CHECKED"
    },
    "status": "ALREADY_AUDITED"
  },
  "finished_at": "2026-12-18T22:47:40.395304+05:30",
  "history_recovery": {
    "AEGISLOG.NS": {
      "history_sha256": "3d4a557d6858e48c9ff8e6a00dc504d4f7763d912ae1980bd60773f298108359",
      "normal_provider": "UPSTOX",
      "normal_sessions": 518,
      "provider": "NSE",
      "sessions": 260,
      "status": "NSE_RECOVERY_VERIFIED"
    },
    "TECHM.NS": {
      "history_sha256": "717c583c2d1aa810e21f12ac3136fe0c6ae7a0de8d0d466b2f22eb76d12d139b",
      "normal_provider": "UPSTOX",
      "normal_sessions": 518,
      "provider": "NSE",
      "sessions": 260,
      "status": "NSE_RECOVERY_VERIFIED"
    }
  },
  "index_history_sha256": "1dce4635d456a6b24f9f6eeb3e5339520d600ea55b8536650f86bc3133bd8c90",
  "index_provider": "UPSTOX",
  "members": 496,
  "nse_actions_sha256": "806c835b35fd17ace60852b54494e70b5796b3f7fdae683fbf6f2ab4d25deabc",
  "orders_possible": false,
  "paper_only": true,
  "started_at": "2026-12-18T22:46:34.645563+05:30",
  "status": "COLLECTION_COMPLETE_WITH_EXPLICIT_BLOCKERS"
}
```
