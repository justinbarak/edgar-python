"""
SC 13E3 Small Shareholder Opportunity Scanner
==============================================
Finds going-private transactions (SC 13E3 filings) where small/odd-lot holders
receive preferential treatment — typically: cash out at full offer price, no proration.

Strategy:
  Buy shares BELOW the stated threshold BEFORE the expiration date.
  Your position gets cashed out at the offer price without proration.

Usage:
  uv run python main.py                  # scan last 2 quarters
  uv run python main.py --quarters 4     # scan last 4 quarters
  uv run python main.py --analyze 0001234567-25-000001  # single filing
  uv run python main.py --stats          # filing count stats only
"""

import re
import sys
from collections import Counter
from dataclasses import dataclass, field
from datetime import datetime
from typing import Any, List, Optional, Tuple

import edgar
import pandas as pd

edgar.set_identity("Acorn Concepts Inc. justin@conceptualacorn.com")


# ---------------------------------------------------------------------------
# Data model
# ---------------------------------------------------------------------------

@dataclass
class Opportunity:
    company: str
    cik: str
    ticker: str
    exchange: str
    filing_date: str
    accession: str
    url: str
    form: str

    offer_price: Optional[float] = None
    share_threshold: Optional[int] = None
    expiration_date: Optional[str] = None

    score: int = 0
    score_reasons: List[str] = field(default_factory=list)
    matched_keywords: List[str] = field(default_factory=list)

    @property
    def tier(self) -> str:
        if self.score >= 8:
            return "🔥 HIGH"
        if self.score >= 4:
            return "⚡ MED"
        return "➖ LOW"


# ---------------------------------------------------------------------------
# Keyword / pattern definitions
# ---------------------------------------------------------------------------

# (regex, label, score_weight)
ODD_LOT_PATTERNS: List[Tuple[str, str, int]] = [
    # Strong signals — these patterns specifically describe no-proration for small holders
    (r"\bodd[- ]lot\b", "odd-lot", 4),
    (r"no\s+proration\s+for\s+(?:small|odd|minority)", "no-proration-small", 4),
    (r"not\s+subject\s+to\s+(?:any\s+)?proration", "not-subject-proration", 4),
    (r"without\s+(?:any\s+)?proration", "without-proration", 3),
    (r"exempt(?:ed)?\s+from\s+proration", "exempt-proration", 3),
    (
        r"(?:holders?|shareholders?)\s+(?:of|owning|holding|with)\s+(?:fewer|less)\s+than\s+"
        r"(\d{1,5})\s+(?:shares?|ADSs?)[^.]{0,120}not\s+(?:be\s+)?(?:subject\s+to\s+)?prorat",
        "fewer-than-N-no-proration",
        5,
    ),
    (r"preferential\s+treatment\s+(?:for|to)\s+(?:small|odd|minority)", "preferential-treatment", 3),
    (r"small\s+shareholder\s+(?:program|facility|offer|election)", "small-shareholder-program", 3),
    (r"priority\s+(?:for|to)\s+(?:small|odd|minority)\s+(?:shareholder|holder)", "priority-small", 3),

    # Moderate signals
    (r"minimum\s+tender\s+condition", "minimum-tender", 2),
    (r"de\s+minimis\s+(?:exception|exclusion|treatment)", "de-minimis-exception", 2),
    (r"cash\s+in\s+lieu\s+of\s+fractional", "cash-in-lieu-fractional", 1),
    (r"\bfractional\s+(?:share|interest)\b", "fractional-share", 1),
    (r"squeeze[- ]out", "squeeze-out", 1),
    (r"freeze[- ]out", "freeze-out", 1),
    (r"short[- ]form\s+merger", "short-form-merger", 1),
]

NEGATIVE_PATTERNS: List[str] = [
    r"\botcqb\b",
    r"\botcqx\b",
    r"\botc\s+pink\b",
    r"\bpink\s+sheet",
    r"\bbulletin\s+board\b",
    r"\botcbb\b",
    r"\bgrey\s+market\b",
    r"\bexpert\s+market\b",
    r"\bshell\s+company\b",
    r"\bblank\s+check\s+company\b",
    r"\bspac\b",
    r"\bspecial\s+purpose\s+acquisition\b",
]

US_EXCHANGE_PATTERNS: List[Tuple[str, str]] = [
    (r"\bnasdaq\b", "NASDAQ"),
    (r"\bnyse\s+american\b", "NYSE American"),
    (r"\bnyse\s+arca\b", "NYSE Arca"),
    (r"\bnyse\b", "NYSE"),
    (r"\bnew\s+york\s+stock\s+exchange\b", "NYSE"),
]

FOREIGN_EXCHANGE_PATTERNS: List[str] = [
    r"\bhong\s+kong\s+stock\s+exchange\b",
    r"\bhkex\b",
    r"\bhkse\b",
    r"\bshanghai\s+stock\s+exchange\b",
    r"\bshenzhen\s+stock\s+exchange\b",
    r"\btokyo\s+stock\s+exchange\b",
    r"\blondon\s+stock\s+exchange\b",
    r"\beuro(?:next|nm)\b",
    r"\bbmv\b",
    r"\bb3\s+stock\b",
    r"\bbovespa\b",
    r"\basx\b",
    r"\btsx\b",
]


# ---------------------------------------------------------------------------
# Fetching
# ---------------------------------------------------------------------------

def get_recent_quarters(quarters_lookback: int = 2) -> List[Tuple[int, int]]:
    now = datetime.now()
    year, quarter = now.year, ((now.month - 1) // 3) + 1
    result = []
    for _ in range(quarters_lookback):
        result.append((year, quarter))
        quarter -= 1
        if quarter == 0:
            quarter, year = 4, year - 1
    return result


def fetch_sc13e3_filings(quarters_lookback: int = 2) -> List[Any]:
    """Return unique SC 13E3 filings (deduplicated by accession number)."""
    all_filings: List[Any] = []
    seen: set = set()

    for year, quarter in get_recent_quarters(quarters_lookback):
        print(f"  Fetching SC 13E3 for {year} Q{quarter}...")
        try:
            filings = edgar.get_filings(
                year=year,
                quarter=quarter,
                form="SC 13E3",
                amendments=True,
                index="form",
            )
            if filings:
                added = 0
                for f in filings:
                    acc = getattr(f, "accession_no", None) or getattr(f, "accession_number", "")
                    if acc and acc not in seen:
                        seen.add(acc)
                        all_filings.append(f)
                        added += 1
                print(f"    → {added} new unique filings")
        except Exception as e:
            print(f"    Error: {e}")

    return all_filings


# ---------------------------------------------------------------------------
# Text extraction
# ---------------------------------------------------------------------------

def get_filing_text(filing: Any, max_attachments: int = 5) -> str:
    """Concatenate main filing text and up to N attachments."""
    parts: List[str] = []

    try:
        main = filing.text()
        if main:
            parts.append(main)
    except Exception as e:
        print(f"    Warning (main text): {e}")

    try:
        for i, att in enumerate(filing.attachments or []):
            if i >= max_attachments:
                break
            try:
                t = att.text()
                if t:
                    parts.append(t)
            except Exception:
                pass
    except Exception:
        pass

    return "\n\n".join(parts)


# ---------------------------------------------------------------------------
# Term extraction helpers
# ---------------------------------------------------------------------------

def extract_offer_price(text: str) -> Optional[float]:
    """
    Extract the per-share offer price.
    Uses frequency voting: the price that appears most often in canonical
    price-per-share contexts wins.
    """
    patterns = [
        r"\$(\d{1,6}(?:\.\d{1,4})?)\s+per\s+(?:share|ADS|ordinary\s+share)",
        r"(?:offer|purchase|tender|merger|transaction)\s+(?:consideration|price)\s+of\s+\$(\d{1,6}(?:\.\d{1,4})?)",
        r"cash\s+consideration\s+of\s+\$(\d{1,6}(?:\.\d{1,4})?)\s+per\s+(?:share|ADS)",
        r"(?:receive|paid|payment\s+of)\s+\$(\d{1,6}(?:\.\d{1,4})?)\s+per\s+(?:share|ADS)",
    ]

    candidates: List[float] = []
    for pattern in patterns:
        for m in re.finditer(pattern, text, re.IGNORECASE):
            try:
                val = float(m.group(1))
                # Sanity: a real per-share price
                if 0.10 <= val <= 100_000:
                    candidates.append(round(val, 4))
            except ValueError:
                pass

    if not candidates:
        return None

    # Most-common wins; break ties by taking the largest (conservatively)
    freq = Counter(candidates)
    top_count = freq.most_common(1)[0][1]
    top_prices = [p for p, c in freq.items() if c == top_count]
    return max(top_prices)


def extract_share_threshold(text: str) -> Optional[int]:
    """
    Extract the odd-lot / small-shareholder share threshold.
    Only returns numbers in 1–10,000 (actionable range).
    Requires the number to appear in a context that implies a holding limit.
    """
    patterns = [
        r"(?:fewer|less)\s+than\s+(\d{1,4}(?:,\d{3})?)\s+(?:shares?|ADSs?)",
        r"(\d{1,4}(?:,\d{3})?)\s+or\s+fewer\s+(?:shares?|ADSs?)",
        r"(\d{1,4}(?:,\d{3})?)\s+or\s+less\s+(?:shares?|ADSs?)",
        r"odd\s+lot[^.]{0,80}?(\d{1,4}(?:,\d{3})?)\s+(?:shares?|ADSs?)",
        r"(?:shares?|ADSs?)\s+(?:of\s+)?(\d{1,4}(?:,\d{3})?)\s+or\s+(?:fewer|less)",
        r"not\s+(?:more|to\s+exceed)\s+(?:than\s+)?(\d{1,4}(?:,\d{3})?)\s+(?:shares?|ADSs?)",
        r"holding\s+(?:fewer|less)\s+than\s+(\d{1,4}(?:,\d{3})?)\s+(?:shares?|ADSs?)",
        r"own(?:ing|s)?\s+(?:fewer|less)\s+than\s+(\d{1,4}(?:,\d{3})?)\s+(?:shares?|ADSs?)",
    ]

    candidates: List[int] = []
    for pattern in patterns:
        for m in re.finditer(pattern, text, re.IGNORECASE):
            try:
                val = int(m.group(1).replace(",", ""))
                if 1 <= val <= 10_000:
                    candidates.append(val)
            except ValueError:
                pass

    return min(candidates) if candidates else None


def extract_expiration_date(text: str) -> Optional[str]:
    """Extract the most likely tender offer expiration date."""
    patterns = [
        r"offer\s+(?:will\s+)?expir\w+\s+(?:at\s+[\d:]+\s*[ap]\.?m\.?\s+[A-Z]{2,4}\s+)?(?:on\s+)?(\w+\s+\d{1,2},?\s+\d{4})",
        r"expir(?:es?|ation)\s+(?:date\s+(?:is|of)\s+)?(\w+\s+\d{1,2},?\s+\d{4})",
        r"expir(?:es?|ation)\s+(?:at\s+[\d:]+\s*[ap]\.?m\.?\s+)?(?:on\s+)?(\d{1,2}[\/\-]\d{1,2}[\/\-]\d{4})",
        r"(?:initial\s+)?expiration\s+time[^.]{0,60}?(\w+\s+\d{1,2},?\s+\d{4})",
    ]
    for pattern in patterns:
        m = re.search(pattern, text, re.IGNORECASE)
        if m:
            return m.group(1).strip()
    return None


def detect_exchange(text: str) -> Tuple[str, bool]:
    """Returns (exchange_label, is_us_listed)."""
    text_lower = text.lower()

    # Foreign check first — if it mentions a foreign exchange prominently, skip
    for pat in FOREIGN_EXCHANGE_PATTERNS:
        if re.search(pat, text_lower):
            return "FOREIGN", False

    for pat, label in US_EXCHANGE_PATTERNS:
        if re.search(pat, text_lower):
            return label, True

    return "UNKNOWN", False


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def score_opportunity(
    text: str,
    threshold: Optional[int],
    price: Optional[float],
    expiry: Optional[str],
    is_us: bool,
    matched_keywords: List[str],
) -> Tuple[int, List[str]]:
    score = 0
    reasons: List[str] = []
    text_lower = text.lower()

    # Keyword scoring
    for pattern, label, weight in ODD_LOT_PATTERNS:
        if re.search(pattern, text_lower):
            score += weight
            reasons.append(f"+{weight} {label}")

    # US listing bonus
    if is_us:
        score += 2
        reasons.append("+2 us-listed")

    # Share threshold bonus
    if threshold is not None:
        if threshold <= 99:
            score += 4
            reasons.append(f"+4 threshold≤99 ({threshold:,}sh)")
        elif threshold <= 300:
            score += 3
            reasons.append(f"+3 threshold≤300 ({threshold:,}sh)")
        elif threshold <= 1_000:
            score += 2
            reasons.append(f"+2 threshold≤1000 ({threshold:,}sh)")
        else:
            score += 1
            reasons.append(f"+1 threshold≤10000 ({threshold:,}sh)")

    # Price bonus
    if price is not None:
        score += 2
        reasons.append(f"+2 price=${price:.2f}")

    # Expiry bonus
    if expiry:
        score += 1
        reasons.append(f"+1 expiry='{expiry}'")

    return score, reasons


# ---------------------------------------------------------------------------
# Main analysis
# ---------------------------------------------------------------------------

def get_ticker(filing: Any) -> str:
    try:
        entity = filing.get_entity()
        if entity and entity.tickers:
            tickers = entity.tickers
            return tickers[0] if isinstance(tickers, list) else str(tickers)
    except Exception:
        pass
    return "N/A"


def analyze_filing(filing: Any) -> Optional[Opportunity]:
    acc = getattr(filing, "accession_no", None) or getattr(filing, "accession_number", "N/A")
    company = getattr(filing, "company", "Unknown")
    cik = str(getattr(filing, "cik", ""))
    form = getattr(filing, "form", "SC 13E3")
    filing_date = getattr(filing, "filing_date", None)
    filing_date_str = (
        filing_date.strftime("%Y-%m-%d") if hasattr(filing_date, "strftime") else str(filing_date or "N/A")
    )
    url = getattr(filing, "url", f"https://www.sec.gov/cgi-bin/browse-edgar?action=getcompany&CIK={cik}")

    print(f"  [{form}] {company}  ({acc[:25]}...)")

    text = get_filing_text(filing)
    if not text:
        print("    → No text content, skipping.")
        return None

    text_lower = text.lower()

    # Negative filter
    for neg in NEGATIVE_PATTERNS:
        if re.search(neg, text_lower):
            print(f"    → Filtered (negative: {neg})")
            return None

    # Require at least one positive signal
    matched_keywords: List[str] = []
    for pattern, label, _ in ODD_LOT_PATTERNS:
        if re.search(pattern, text_lower):
            matched_keywords.append(label)

    if not matched_keywords:
        print("    → No positive keyword matches, skipping.")
        return None

    # Extract deal terms
    offer_price = extract_offer_price(text)
    share_threshold = extract_share_threshold(text)
    expiration_date = extract_expiration_date(text)
    exchange, is_us = detect_exchange(text)
    ticker = get_ticker(filing)

    # Score
    score, score_reasons = score_opportunity(
        text, share_threshold, offer_price, expiration_date, is_us, matched_keywords
    )

    print(
        f"    → score={score} | price={f'${offer_price:.2f}' if offer_price else '?'} | "
        f"threshold={f'{share_threshold:,}sh' if share_threshold else '?'} | "
        f"exchange={exchange} | expiry={expiration_date or '?'}"
    )

    return Opportunity(
        company=company,
        cik=cik,
        ticker=ticker,
        exchange=exchange,
        filing_date=filing_date_str,
        accession=acc,
        url=url,
        form=form,
        offer_price=offer_price,
        share_threshold=share_threshold,
        expiration_date=expiration_date,
        score=score,
        score_reasons=score_reasons,
        matched_keywords=matched_keywords,
    )


def find_opportunities(quarters_lookback: int = 2) -> List[Opportunity]:
    print("🔍 SC 13E3 Small Shareholder Opportunity Scanner")
    print("=" * 60)
    print(f"Scanning last {quarters_lookback} quarter(s)...\n")

    filings = fetch_sc13e3_filings(quarters_lookback)
    print(f"\nFound {len(filings)} unique filings. Analyzing...\n")

    opportunities: List[Opportunity] = []
    for i, filing in enumerate(filings, 1):
        company = getattr(filing, "company", "Unknown")
        print(f"[{i}/{len(filings)}] {company}")
        opp = analyze_filing(filing)
        if opp:
            opportunities.append(opp)

    opportunities.sort(key=lambda o: o.score, reverse=True)
    return opportunities


# ---------------------------------------------------------------------------
# Output
# ---------------------------------------------------------------------------

SEPARATOR = "─" * 70


def print_summary(opportunities: List[Opportunity]) -> None:
    if not opportunities:
        print("\n❌ No actionable opportunities found.")
        return

    high = [o for o in opportunities if o.score >= 8]
    med = [o for o in opportunities if 4 <= o.score < 8]
    low = [o for o in opportunities if o.score < 4]

    print(f"\n{SEPARATOR}")
    print(f"📊  RESULTS  —  {len(opportunities)} filing(s) matched")
    print(f"     🔥 High: {len(high)}   ⚡ Med: {len(med)}   ➖ Low: {len(low)}")
    print(SEPARATOR)

    for opp in opportunities:
        print(f"\n{opp.tier}  {opp.company}  ({opp.ticker})")
        print(f"  Exchange  : {opp.exchange}")
        print(f"  Filed     : {opp.filing_date}  [{opp.form}]")
        print(f"  Price     : {'${:.2f} per share'.format(opp.offer_price) if opp.offer_price else '—'}")
        print(f"  Threshold : {'{:,} shares or fewer'.format(opp.share_threshold) if opp.share_threshold else '—'}")
        print(f"  Expires   : {opp.expiration_date or '—'}")
        print(f"  Score     : {opp.score}  ({', '.join(opp.score_reasons)})")
        print(f"  URL       : {opp.url}")

    print(f"\n{SEPARATOR}")

    if high:
        print("\n🎯 ACTION LIST (score ≥ 8):")
        for o in high:
            price_str = f"${o.offer_price:.2f}" if o.offer_price else "price=?"
            thresh_str = f"≤{o.share_threshold:,} sh" if o.share_threshold else "threshold=?"
            expiry_str = o.expiration_date or "expiry=?"
            print(f"   • {o.company} ({o.ticker}) | {price_str} | {thresh_str} | {expiry_str}")


def save_results(opportunities: List[Opportunity], filename: str = "opportunities.csv") -> None:
    rows = [
        {
            "tier": o.tier,
            "score": o.score,
            "company": o.company,
            "ticker": o.ticker,
            "exchange": o.exchange,
            "filing_date": o.filing_date,
            "form": o.form,
            "offer_price": o.offer_price,
            "share_threshold": o.share_threshold,
            "expiration_date": o.expiration_date,
            "accession": o.accession,
            "url": o.url,
            "keywords": ", ".join(o.matched_keywords),
            "score_breakdown": " | ".join(o.score_reasons),
        }
        for o in opportunities
    ]
    df = pd.DataFrame(rows)
    df.to_csv(filename, index=False)
    print(f"\n💾 Saved {len(df)} result(s) to {filename}")


# ---------------------------------------------------------------------------
# CLI
# ---------------------------------------------------------------------------

def cmd_stats() -> None:
    print("📊 SC 13E3 filing counts by quarter:\n")
    for year, quarter in get_recent_quarters(4):
        try:
            filings = edgar.get_filings(
                year=year, quarter=quarter, form="SC 13E3", amendments=True, index="form"
            )
            print(f"  {year} Q{quarter}: {len(filings) if filings else 0} filings")
        except Exception as e:
            print(f"  {year} Q{quarter}: Error — {e}")


def cmd_analyze(accession: str) -> None:
    """
    Analyze a specific filing by accession number.
    Format: 0001234567-25-000001 or 0001234567250000001
    """
    print(f"🔍 Analyzing specific filing: {accession}\n")
    try:
        # edgartools uses Filing(accession_no=...) — no get_filing() function
        filing = edgar.Filing(accession_no=accession)
        opp = analyze_filing(filing)
        if opp:
            print_summary([opp])
        else:
            print("No actionable opportunity found in this filing.")
    except Exception as e:
        print(f"❌ Error: {e}")


def main() -> None:
    if "--stats" in sys.argv:
        cmd_stats()
        return

    if "--analyze" in sys.argv:
        idx = sys.argv.index("--analyze")
        try:
            cmd_analyze(sys.argv[idx + 1])
        except IndexError:
            print("Usage: --analyze <accession_number>")
        return

    quarters = 2
    if "--quarters" in sys.argv:
        idx = sys.argv.index("--quarters")
        try:
            quarters = int(sys.argv[idx + 1])
        except (IndexError, ValueError):
            print("Usage: --quarters <n>  (default: 2)")

    opportunities = find_opportunities(quarters_lookback=quarters)
    print_summary(opportunities)
    save_results(opportunities)


if __name__ == "__main__":
    main()
