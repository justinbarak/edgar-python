"""
SC 13E3 Small Shareholder Opportunity Scanner
==============================================
Finds going-private transactions where small holders get cashed out at a premium.

Two mechanisms:
  1. TENDER OFFER (odd-lot):  Buy < threshold shares → tendered at full offer price, no proration.
  2. REVERSE SPLIT:           Buy < split ratio shares → fractional share cashed out at fair value.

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
from typing import Any, List, Literal, Optional, Tuple

import edgar
import pandas as pd

edgar.set_identity("Acorn Concepts Inc. justin@conceptualacorn.com")

Mechanism = Literal["tender_offer", "reverse_split", "both", "unknown"]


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

    mechanism: Mechanism = "unknown"
    offer_price: Optional[float] = None
    split_ratio: Optional[int] = None       # X in "1-for-X"
    share_threshold: Optional[int] = None   # explicit tender offer threshold, or derived from split_ratio
    expiration_date: Optional[str] = None   # tender expiry or reverse split effective/record date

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

    @property
    def action_threshold(self) -> Optional[int]:
        """The number of shares to hold to qualify for cash-out."""
        if self.share_threshold:
            return self.share_threshold
        if self.split_ratio:
            return self.split_ratio - 1
        return None


# ---------------------------------------------------------------------------
# Keyword / pattern definitions
# ---------------------------------------------------------------------------

# (regex, label, score_weight)
ODD_LOT_PATTERNS: List[Tuple[str, str, int]] = [
    # Strong — specific no-proration language for small holders
    (r"\bodd[- ]lot\b", "odd-lot", 4),
    (r"no\s+proration\s+for\s+(?:small|odd|minority)", "no-proration-small", 4),
    (r"not\s+subject\s+to\s+(?:any\s+)?proration", "not-subject-proration", 4),
    (r"without\s+(?:any\s+)?proration", "without-proration", 3),
    (r"exempt(?:ed)?\s+from\s+proration", "exempt-proration", 3),
    (
        r"(?:holders?|shareholders?)\s+(?:of|owning|holding|with)\s+(?:fewer|less)\s+than\s+"
        r"\d{1,5}\s+(?:shares?|ADSs?)[^.]{0,120}not\s+(?:be\s+)?(?:subject\s+to\s+)?prorat",
        "fewer-than-N-no-proration",
        5,
    ),
    (r"preferential\s+treatment\s+(?:for|to)\s+(?:small|odd|minority)", "preferential-treatment", 3),
    (r"small\s+shareholder\s+(?:program|facility|offer|election)", "small-shareholder-program", 3),
    (r"priority\s+(?:for|to)\s+(?:small|odd|minority)\s+(?:shareholder|holder)", "priority-small", 3),
    # Moderate
    (r"minimum\s+tender\s+condition", "minimum-tender", 2),
    (r"de\s+minimis\s+(?:exception|exclusion|treatment)", "de-minimis-exception", 2),
    (r"cash\s+in\s+lieu\s+of\s+fractional", "cash-in-lieu-fractional", 1),
    (r"\bfractional\s+(?:share|interest)\b", "fractional-share", 1),
    (r"squeeze[- ]out", "squeeze-out", 1),
    (r"freeze[- ]out", "freeze-out", 1),
    (r"short[- ]form\s+merger", "short-form-merger", 1),
]

REVERSE_SPLIT_PATTERNS: List[Tuple[str, str, int]] = [
    (r"\breverse\s+stock\s+split\b", "reverse-split", 3),
    (r"\breverse\s+split\b", "reverse-split", 3),
    (r"1[- ]for[- ]\d{2,4}", "split-ratio", 2),        # only multi-digit ratios matter
    (r"\d{2,4}[- ]for[- ]1\b", "split-ratio-fwd", 2),
    (r"cash\s+(?:out|payment)\s+(?:for|of)\s+fractional", "cash-fractional-split", 2),
    (r"fractional\s+shares?\s+(?:will\s+be|shall\s+be)\s+(?:cashed?\s+out|paid)", "fractional-cashed-out", 3),
    (r"going\s+(?:dark|private)\s+transaction", "going-dark", 2),
    (r"deregistr(?:ation|ing|ate)", "deregistration", 1),
    (r"reduce\s+(?:the\s+number\s+of\s+)?(?:record\s+)?(?:holders?|shareholders?)\s+(?:of\s+record\s+)?(?:below|to\s+fewer\s+than)\s+300", "reduce-below-300", 3),
]

# Hard negative — truly untradeable or irrelevant
HARD_NEGATIVE_PATTERNS: List[str] = [
    r"\bgrey\s+market\b",
    r"\bexpert\s+market\b",
    r"\bshell\s+company\b",
    r"\bblank\s+check\s+company\b",
    r"\bspac\b",
    r"\bspecial\s+purpose\s+acquisition\b",
]

# Soft negative — still tradeable, but dock the score
SOFT_NEGATIVE_PATTERNS: List[Tuple[str, str, int]] = [
    (r"\botcqb\b", "otcqb", -1),
    (r"\botcqx\b", "otcqx", -1),
    (r"\botc\s+pink\b", "otc-pink", -2),
    (r"\bpink\s+sheet", "pink-sheets", -2),
    (r"\bbulletin\s+board\b", "otcbb", -2),
    (r"\botcbb\b", "otcbb", -2),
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
    r"\bhkex\b", r"\bhkse\b",
    r"\bshanghai\s+stock\s+exchange\b",
    r"\bshenzhen\s+stock\s+exchange\b",
    r"\btokyo\s+stock\s+exchange\b",
    r"\blondon\s+stock\s+exchange\b",
    r"\beuro(?:next|nm)\b",
    r"\bb3\s+stock\b", r"\bbovespa\b",
    r"\basx\b", r"\btsx\b",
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
    all_filings: List[Any] = []
    seen: set = set()
    for year, quarter in get_recent_quarters(quarters_lookback):
        print(f"  Fetching SC 13E3 for {year} Q{quarter}...")
        try:
            filings = edgar.get_filings(
                year=year, quarter=quarter, form="SC 13E3", amendments=True, index="form"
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
    """Extract per-share offer price using frequency voting."""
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
                if 0.10 <= val <= 100_000:
                    candidates.append(round(val, 4))
            except ValueError:
                pass
    if not candidates:
        return None
    freq = Counter(candidates)
    top_count = freq.most_common(1)[0][1]
    top_prices = [p for p, c in freq.items() if c == top_count]
    return max(top_prices)


def extract_split_ratio(text: str) -> Optional[int]:
    """
    Extract the reverse split ratio (X in '1-for-X').
    Only returns ratios >= 10 — small ratios are forward splits or noise.
    Returns the most-common large ratio found.
    """
    patterns = [
        r"1[- ]for[- ](\d{2,4})",
        r"(\d{2,4})[- ]for[- ]1\b",
        r"one\s+\(\s*1\s*\)\s+share\s+for\s+every\s+(\d{2,4})",
        r"one\s+share\s+for\s+every\s+(\d{2,4})\s+shares?",
    ]
    candidates: List[int] = []
    for pattern in patterns:
        for m in re.finditer(pattern, text, re.IGNORECASE):
            try:
                val = int(m.group(1))
                if 10 <= val <= 10_000:
                    candidates.append(val)
            except ValueError:
                pass
    if not candidates:
        return None
    freq = Counter(candidates)
    return freq.most_common(1)[0][0]


def extract_share_threshold(text: str) -> Optional[int]:
    """
    Extract explicit odd-lot / tender offer share threshold (1–10,000).
    Does NOT use the split ratio — that's handled separately.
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


def extract_key_date(text: str) -> Optional[str]:
    """
    Extract the most actionable date — tender expiry, reverse split effective/record date.

    Strategy: find keywords, then search for a date pattern within 300 chars after
    each hit. This is robust to newlines, whitespace, and legal boilerplate between
    the keyword and the date.

    Supported date formats:
      - January 26, 2026
      - Monday, January 26,2026  (no space before year)
      - 01/26/2026
    """
    month_names = (
        r"(?:January|February|March|April|May|June|"
        r"July|August|September|October|November|December)"
    )
    day_names = r"(?:Monday|Tuesday|Wednesday|Thursday|Friday|Saturday|Sunday)"
    # Date capture patterns (tried in order; first match in window wins)
    date_patterns = [
        rf"(?:{day_names},?\s+)?({month_names}\s+\d{{1,2}},?\s*\d{{4}})",
        r"(\d{1,2}[\/\-]\d{1,2}[\/\-]\d{4})",
    ]

    # Anchor keywords in priority order
    anchor_keywords = [
        # Tender offer expiry — highest priority
        r"offer\s+(?:will\s+)?expir",
        r"expiration\s+(?:date|time)",
        r"expir(?:es?|ed)\s+(?:at|on)",
        # Reverse split effective / record
        r"effective\s+(?:date|time)",
        r"record\s+date",
        r"payment\s+date",
    ]

    for anchor in anchor_keywords:
        for m in re.finditer(anchor, text, re.IGNORECASE):
            window = text[m.start() : m.start() + 300]
            for dpat in date_patterns:
                dm = re.search(dpat, window, re.IGNORECASE)
                if dm:
                    raw = dm.group(1).strip()
                    # Normalize: collapse whitespace and ensure "Month D, YYYY"
                    raw = re.sub(r"\s+", " ", raw)
                    raw = re.sub(r",(\d{4})", r", \1", raw)  # fix "26,2026" → "26, 2026"
                    return raw
    return None


def detect_exchange(text: str) -> Tuple[str, bool, bool]:
    """Returns (exchange_label, is_us_listed, is_otc)."""
    text_lower = text.lower()
    for pat in FOREIGN_EXCHANGE_PATTERNS:
        if re.search(pat, text_lower):
            return "FOREIGN", False, False
    for pat, label in US_EXCHANGE_PATTERNS:
        if re.search(pat, text_lower):
            return label, True, False
    # Check OTC
    for pat, label, _ in SOFT_NEGATIVE_PATTERNS:
        if re.search(pat, text_lower):
            return label.upper(), False, True
    return "UNKNOWN", False, False


def detect_mechanism(text: str, split_ratio: Optional[int], tender_threshold: Optional[int]) -> Mechanism:
    text_lower = text.lower()
    has_reverse_split = bool(re.search(r"\breverse\s+(?:stock\s+)?split\b", text_lower))
    has_tender = bool(re.search(r"\btender\s+offer\b", text_lower))

    if has_reverse_split and has_tender:
        return "both"
    if has_reverse_split or split_ratio:
        return "reverse_split"
    if has_tender or tender_threshold:
        return "tender_offer"
    return "unknown"


# ---------------------------------------------------------------------------
# Scoring
# ---------------------------------------------------------------------------

def score_opportunity(
    text: str,
    split_ratio: Optional[int],
    tender_threshold: Optional[int],
    price: Optional[float],
    expiry: Optional[str],
    is_us: bool,
    is_otc: bool,
    mechanism: Mechanism,
) -> Tuple[int, List[str]]:
    score = 0
    reasons: List[str] = []
    scored_labels: set = set()  # prevent double-counting same label
    text_lower = text.lower()

    # Odd-lot / tender keywords
    for pattern, label, weight in ODD_LOT_PATTERNS:
        if label not in scored_labels and re.search(pattern, text_lower):
            score += weight
            reasons.append(f"+{weight} {label}")
            scored_labels.add(label)

    # Reverse split keywords
    for pattern, label, weight in REVERSE_SPLIT_PATTERNS:
        if label not in scored_labels and re.search(pattern, text_lower):
            score += weight
            reasons.append(f"+{weight} {label}")
            scored_labels.add(label)

    # Exchange bonuses
    if is_us:
        score += 2
        reasons.append("+2 us-listed")
    elif is_otc:
        score += 0
        reasons.append("+0 otc (tradeable)")

    # Soft negative penalty
    for pat, label, penalty in SOFT_NEGATIVE_PATTERNS:
        if re.search(pat, text_lower):
            score += penalty  # negative value
            reasons.append(f"{penalty} {label}")

    # Threshold bonuses — prefer explicit tender threshold over derived split ratio
    effective_threshold = tender_threshold or (split_ratio - 1 if split_ratio else None)
    if effective_threshold is not None:
        if effective_threshold <= 99:
            score += 4; reasons.append(f"+4 threshold≤99 ({effective_threshold:,}sh)")
        elif effective_threshold <= 300:
            score += 3; reasons.append(f"+3 threshold≤300 ({effective_threshold:,}sh)")
        elif effective_threshold <= 999:
            score += 2; reasons.append(f"+2 threshold<1000 ({effective_threshold:,}sh)")
        else:
            score += 1; reasons.append(f"+1 threshold≤10000 ({effective_threshold:,}sh)")

    # Large split ratio bonus (cheap position to set up)
    if split_ratio and split_ratio >= 100:
        score += 1
        reasons.append(f"+1 large-ratio ({split_ratio}:1)")

    if price is not None:
        score += 2
        reasons.append(f"+2 price=${price:.2f}")

    if expiry:
        score += 1
        reasons.append(f"+1 date='{expiry}'")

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

    # Hard negative filter
    for neg in HARD_NEGATIVE_PATTERNS:
        if re.search(neg, text_lower):
            print(f"    → Filtered (hard negative: {neg})")
            return None

    # Check positive signals — need at least one odd-lot OR reverse-split keyword
    matched_keywords: List[str] = []
    for pattern, label, _ in ODD_LOT_PATTERNS + REVERSE_SPLIT_PATTERNS:
        if re.search(pattern, text_lower):
            matched_keywords.append(label)

    if not matched_keywords:
        print("    → No positive keyword matches, skipping.")
        return None

    # Extract deal terms
    offer_price = extract_offer_price(text)
    split_ratio = extract_split_ratio(text)
    tender_threshold = extract_share_threshold(text)
    key_date = extract_key_date(text)
    exchange, is_us, is_otc = detect_exchange(text)
    mechanism = detect_mechanism(text, split_ratio, tender_threshold)
    ticker = get_ticker(filing)

    score, score_reasons = score_opportunity(
        text, split_ratio, tender_threshold, offer_price, key_date, is_us, is_otc, mechanism
    )

    # Derived threshold for display
    effective_threshold = tender_threshold or (split_ratio - 1 if split_ratio else None)

    print(
        f"    → [{mechanism}] score={score} | "
        f"price={f'${offer_price:.2f}' if offer_price else '?'} | "
        f"threshold={f'{effective_threshold:,}sh' if effective_threshold else '?'} | "
        f"ratio={'1:' + str(split_ratio) if split_ratio else '—'} | "
        f"exchange={exchange} | date={key_date or '?'}"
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
        mechanism=mechanism,
        offer_price=offer_price,
        split_ratio=split_ratio,
        share_threshold=tender_threshold,
        expiration_date=key_date,
        score=score,
        score_reasons=score_reasons,
        matched_keywords=list(dict.fromkeys(matched_keywords)),  # dedup, preserve order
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
MECH_ICON = {
    "tender_offer": "📋",
    "reverse_split": "🔀",
    "both": "📋🔀",
    "unknown": "❓",
}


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
        icon = MECH_ICON.get(opp.mechanism, "❓")
        threshold = opp.action_threshold
        print(f"\n{opp.tier}  {icon}  {opp.company}  ({opp.ticker})")
        print(f"  Mechanism : {opp.mechanism.replace('_', ' ').title()}")
        print(f"  Exchange  : {opp.exchange}")
        print(f"  Filed     : {opp.filing_date}  [{opp.form}]")
        print(f"  Price     : {'${:.2f} per share'.format(opp.offer_price) if opp.offer_price else '—'}")
        if opp.split_ratio:
            print(f"  Split     : 1-for-{opp.split_ratio:,}  →  hold ≤{opp.split_ratio - 1:,} shares")
        if opp.share_threshold:
            print(f"  Threshold : {opp.share_threshold:,} shares or fewer (tender offer odd-lot)")
        if not opp.split_ratio and not opp.share_threshold:
            print(f"  Threshold : — (not extracted)")
        print(f"  Key Date  : {opp.expiration_date or '—'}")
        print(f"  Score     : {opp.score}  ({', '.join(opp.score_reasons)})")
        print(f"  URL       : {opp.url}")

    print(f"\n{SEPARATOR}")

    if high:
        # Deduplicate by CIK — show only the highest-scoring filing per company
        best_by_cik: dict = {}
        for o in high:
            key = o.cik or o.company
            if key not in best_by_cik or o.score > best_by_cik[key].score:
                best_by_cik[key] = o
        deduped = sorted(best_by_cik.values(), key=lambda o: o.score, reverse=True)

        print(f"\n🎯 ACTION LIST ({len(deduped)} unique compan{'y' if len(deduped) == 1 else 'ies'}, score ≥ 8):")
        for o in deduped:
            icon = MECH_ICON.get(o.mechanism, "❓")
            price_str = f"${o.offer_price:.2f}" if o.offer_price else "price=?"
            thresh = o.action_threshold
            thresh_str = f"≤{thresh:,} sh" if thresh else "threshold=?"
            date_str = o.expiration_date or "date=?"
            split_str = f" [1:{o.split_ratio}]" if o.split_ratio else ""
            print(f"   {icon} {o.company} ({o.ticker}) | {price_str} | {thresh_str}{split_str} | {date_str}")


def save_results(opportunities: List[Opportunity], filename: str = "opportunities.csv") -> None:
    rows = [
        {
            "tier": o.tier,
            "score": o.score,
            "mechanism": o.mechanism,
            "company": o.company,
            "ticker": o.ticker,
            "exchange": o.exchange,
            "filing_date": o.filing_date,
            "form": o.form,
            "offer_price": o.offer_price,
            "split_ratio": o.split_ratio,
            "share_threshold": o.share_threshold,
            "action_threshold": o.action_threshold,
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
    print(f"🔍 Analyzing specific filing: {accession}\n")
    try:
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
