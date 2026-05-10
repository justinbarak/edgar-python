import edgar
import pandas as pd
from datetime import datetime, timedelta
import re
from typing import List, Dict, Optional, Any, Union, Tuple

# Set your user agent (required by SEC)
edgar.set_identity("Acorn Concepts Inc. justin@conceptualacorn.com")

def get_recent_quarters(quarters_lookback: int=1) -> List[Tuple[int, int]]:
    """Get the last 2 quarters (year, quarter) tuples."""
    now = datetime.now()
    current_year = now.year
    current_month = now.month
    
    # Determine current quarter
    current_quarter = ((current_month - 1) // 3) + 1
    
    quarters = []
    year, quarter = current_year, current_quarter
    
    for i in range(quarters_lookback):  # Last 2 quarters
        quarters.append((year, quarter))
        quarter -= 1
        if quarter == 0:
            quarter = 4
            year -= 1
    
    return quarters

def search_recent_sc13e3_filings() -> List[edgar.Filing]:
    """Search for SC 13E3 filings in the last 2 quarters."""
    all_filings: List[edgar.Filing] = []
    quarters = get_recent_quarters()
    
    for year, quarter in quarters:
        try:
            print(f"Searching SC 13E3 filings for {year} Q{quarter}...")
            
            filings: Optional[edgar.Filings] = edgar.get_filings(
                year=year,
                quarter=quarter,
                form='SC 13E3',
                amendments=True,
                index='form'
            )
            
            if filings and len(filings) > 0:
                all_filings.extend(list(filings))
                print(f"Found {len(filings)} filings in {year} Q{quarter}")
            else:
                print(f"No filings found in {year} Q{quarter}")
                
        except Exception as e:
            print(f"Error searching {year} Q{quarter}: {e}")
            continue
    
    return all_filings

# Enhanced keywords for better matching
POSITIVE_KEYWORDS: List[str] = [
    # Fractional shares
    'fractional shares',
    'fractional interests',
    'cash in lieu of fractional',
    
    # No proration
    'no proration',
    'not prorated',
    'without proration',
    'exempt from proration',
    
    # Small shareholder benefits
    'small shareholder',
    'odd lot',
    'odd-lot',
    'minimum tender',
    'threshold',
    r'below.*shares.*not.*prorated',
    r'holders.*of.*fewer.*than',
    r'shareholders.*holding.*less.*than',
    'small holdings',
    'de minimis',
    
    # Cash out terms
    'cash in lieu',
    'cashing out',
    'cash-out',
    'forced sale',
    r'squeeze.*out',
    r'freeze.*out',
    
    # Specific exemptions
    r'first.*\d+.*shares',
    r'up to.*\d+.*shares',
    r'not more than.*\d+.*shares',
    r'fewer than.*\d+.*shares',
    r'less than.*\d+.*shares',
    r'\d+.*or fewer.*shares',
    
    # Tender offer mechanics
    r'acceptance.*priority',
    r'order.*of.*acceptance',
    r'pro.*rata.*basis',
    'oversubscription',
    'over-subscription'
]

# Negative keywords to filter out unwanted filings
NEGATIVE_KEYWORDS: List[str] = [
    'otcqb',
    'otcqx',
    'otc markets',
    'pink sheets',
    'otc pink',
    'bulletin board',
    'otcbb',
    'grey market',
    'expert market',
    'shell company',
    'blank check',
    'spac',
    'special purpose acquisition'
]

# Must have at least one of these to confirm an active tender offer is present.
# Straight mergers also use terms like "cash in lieu" and "fractional shares" for
# equity award conversions, so without a tender offer signal those matches are
# boilerplate and not actionable for odd-lot / small-shareholder strategies.
TENDER_OFFER_SIGNALS: List[str] = [
    'offer to purchase',
    'tender offer',
    r'commencement.*offer',
    r'expiration.*offer',
    'proration',
    r'odd.?lot',
    'withdrawal rights',
    'oversubscription',
    'over-subscription',
    'minimum tender',
]

# Presence of these signals (without any TENDER_OFFER_SIGNALS) indicates a straight
# merger where all shareholders receive the merger consideration automatically.
# No proration risk exists, so there is no structural advantage for small holders.
STRAIGHT_MERGER_SIGNALS: List[str] = [
    r'agreement and plan of merger',
    r'effective time of the merger',
    r'merger sub',
    r'surviving corporation',
]

def extract_comprehensive_terms(filing_text: str) -> Dict[str, Any]:
    """Extract comprehensive terms including pricing and dates."""
    
    # Share threshold patterns
    share_patterns: Dict[str, str] = {
        'share_threshold': r'(\d+(?:,\d+)*)\s+(?:or\s+fewer\s+)?(?:shares?|ADSs?)',
        'proration_exemption': r'no\s+proration.*?(\d+(?:,\d+)*)\s+(?:shares?|ADSs?)',
        'cash_out_threshold': r'cash.*?out.*?(?:holders?.*?)?(\d+(?:,\d+)*)\s+(?:shares?|ADSs?)',
        'minimum_tender': r'minimum.*?tender.*?(\d+(?:,\d+)*)\s+(?:shares?|ADSs?)',
        'first_shares': r'first\s+(\d+(?:,\d+)*)\s+(?:shares?|ADSs?)',
        'up_to_shares': r'up\s+to\s+(\d+(?:,\d+)*)\s+(?:shares?|ADSs?)'
    }
    
    # Pricing patterns
    price_patterns: Dict[str, str] = {
        'tender_price': r'\$(\d+(?:\.\d{2})?)\s+per\s+share',
        'cash_price': r'cash.*?\$(\d+(?:\.\d{2})?)',
        'offer_price': r'offer.*?price.*?\$(\d+(?:\.\d{2})?)',
        'purchase_price': r'purchase.*?price.*?\$(\d+(?:\.\d{2})?)'
    }
    
    # Date patterns
    date_patterns: Dict[str, str] = {
        'expiration_date': r'expir(?:e|ation).*?(\d{1,2}[\/\-]\d{1,2}[\/\-]\d{4}|\w+ \d{1,2}, \d{4})',
        'commencement_date': r'commenc(?:e|ement).*?(\d{1,2}[\/\-]\d{1,2}[\/\-]\d{4}|\w+ \d{1,2}, \d{4})',
        'withdrawal_date': r'withdraw(?:al)?.*?(\d{1,2}[\/\-]\d{1,2}[\/\-]\d{4}|\w+ \d{1,2}, \d{4})',
        'proration_date': r'prorat(?:e|ion).*?(\d{1,2}[\/\-]\d{1,2}[\/\-]\d{4}|\w+ \d{1,2}, \d{4})'
    }
    
    findings: Dict[str, Any] = {
        'share_thresholds': {},
        'pricing': {},
        'important_dates': {}
    }
    
    text_lower = filing_text.lower()
    
    # Extract share thresholds
    for pattern_name, pattern in share_patterns.items():
        matches: List[str] = re.findall(pattern, text_lower)
        if matches:
            findings['share_thresholds'][pattern_name] = matches
    
    # Extract pricing
    for pattern_name, pattern in price_patterns.items():
        matches: List[str] = re.findall(pattern, text_lower)
        if matches:
            findings['pricing'][pattern_name] = matches
    
    # Extract dates
    for pattern_name, pattern in date_patterns.items():
        matches: List[str] = re.findall(pattern, filing_text, re.IGNORECASE)
        if matches:
            findings['important_dates'][pattern_name] = matches
    
    return findings

def get_all_filing_content(filing: edgar.Filing) -> str:
    """Get content from main document and all attachments."""
    full_content = ""
    
    try:
        # Get main document content
        main_content = filing.text()
        if main_content:
            full_content += main_content + "\n\n"
            print(f"    Main document: {len(main_content)} characters")
        
        # Get attachments if available
        try:
            attachments = filing.attachments
            if attachments:
                print(f"    Found {len(attachments)} attachments")
                for i, attachment in enumerate(attachments):
                    try:
                        att_content = attachment.text()
                        if att_content:
                            full_content += f"\n\n--- ATTACHMENT {i+1} ---\n\n" + att_content
                            print(f"    Attachment {i+1}: {len(att_content)} characters")
                    except Exception as e:
                        print(f"    Could not read attachment {i+1}: {e}")
            else:
                print(f"    No attachments found")
        except Exception as e:
            print(f"    Error accessing attachments: {e}")
            
    except Exception as e:
        print(f"    Error reading main content: {e}")
    
    return full_content

def detect_filing_structure(content: str) -> str:
    """
    Classify the filing as 'tender_offer', 'straight_merger', or 'unknown'.

    SC 13E-3 filings cover all going-private transactions. Only tender offers
    (with proration mechanics) are relevant for odd-lot / small-shareholder plays.
    Straight mergers deliver consideration automatically to all holders, so keywords
    like 'fractional shares' and 'cash in lieu' appear as boilerplate (e.g., for
    equity award treatment) rather than as actionable small-holder programs.
    """
    content_lower = content.lower()
    has_tender = any(re.search(kw, content_lower) for kw in TENDER_OFFER_SIGNALS)
    has_merger = any(re.search(kw, content_lower) for kw in STRAIGHT_MERGER_SIGNALS)

    if has_tender:
        return 'tender_offer'
    if has_merger:
        return 'straight_merger'
    return 'unknown'


def check_negative_filters(filing: edgar.Filing, content: str) -> Tuple[bool, List[str]]:
    """Check if filing should be filtered out based on negative criteria."""
    reasons_to_exclude = []
    
    # Check ticker/exchange info
    ticker = getattr(filing, 'ticker', '').upper()
    company = getattr(filing, 'company', '').lower()
    
    # Check content for negative keywords
    content_lower = content.lower()
    
    for negative_keyword in NEGATIVE_KEYWORDS:
        if re.search(negative_keyword, content_lower):
            reasons_to_exclude.append(f"Contains: {negative_keyword}")
    
    # Additional checks for OTC/non-exchange listings
    if any(otc_indicator in company for otc_indicator in ['otc', 'pink', 'bulletin']):
        reasons_to_exclude.append("Company name suggests OTC listing")

    # Exclude straight mergers: all shareholders receive merger consideration
    # automatically, so positive keyword matches (fractional shares, cash in lieu,
    # de minimis) are equity-award boilerplate, not odd-lot program language.
    structure = detect_filing_structure(content)
    if structure == 'straight_merger':
        reasons_to_exclude.append("Straight merger (no tender offer): merger consideration paid automatically to all holders; no proration risk or small-holder advantage")

    should_exclude = len(reasons_to_exclude) > 0
    return should_exclude, reasons_to_exclude

def analyze_comprehensive_filing(filing: edgar.Filing) -> Optional[Dict[str, Any]]:
    """Comprehensive analysis of filing including all documents."""
    try:
        accession = getattr(filing, 'accession_number', 'N/A')
        print(f"  Analyzing filing {accession}...")
        
        # Get all content
        full_content = get_all_filing_content(filing)
        
        if not full_content:
            print(f"  No content found for {accession}")
            return None
        
        # Check negative filters first
        should_exclude, exclusion_reasons = check_negative_filters(filing, full_content)
        if should_exclude:
            print(f"  ❌ Excluding: {', '.join(exclusion_reasons)}")
            return None
        
        content_lower = full_content.lower()
        
        # Check positive matches
        positive_matches: List[str] = []
        for keyword in POSITIVE_KEYWORDS:
            if re.search(keyword, content_lower):
                positive_matches.append(keyword)
        
        # Extract comprehensive terms
        comprehensive_terms = extract_comprehensive_terms(full_content)
        
        # Get filing metadata
        filing_date = getattr(filing, 'date', None)
        if filing_date:
            filing_date_str = filing_date.strftime('%Y-%m-%d') if hasattr(filing_date, 'strftime') else str(filing_date)
        else:
            filing_date_str = 'N/A'
        
        structure = detect_filing_structure(full_content)

        return {
            'ticker': getattr(filing, 'ticker', 'N/A'),
            'company': getattr(filing, 'company', 'N/A'),
            'filing_date': filing_date_str,
            'accession': accession,
            'structure': structure,
            'positive_matches': positive_matches,
            'match_count': len(positive_matches),
            'share_thresholds': comprehensive_terms['share_thresholds'],
            'pricing': comprehensive_terms['pricing'],
            'important_dates': comprehensive_terms['important_dates'],
            'url': getattr(filing, 'url', 'N/A'),
            'content_length': len(full_content)
        }
        
    except Exception as e:
        print(f"  Error processing filing: {e}")
        return None

def find_recent_opportunities() -> List[Dict[str, Any]]:
    """Find recent small shareholder opportunities in SC 13E3 filings."""
    print("Searching for recent SC 13E3 filings (last 2 quarters)...")
    
    all_filings = search_recent_sc13e3_filings()
    
    if not all_filings:
        print("No SC 13E3 filings found in recent quarters")
        return []
    
    print(f"Found {len(all_filings)} total SC 13E3 filings")
    print(f"Analyzing content from all documents and attachments...")
    
    relevant_filings: List[Dict[str, Any]] = []
    
    for i, filing in enumerate(all_filings, 1):
        try:
            company_name = getattr(filing, 'company', 'Unknown')
            ticker = getattr(filing, 'ticker', 'N/A')
            filing_date = getattr(filing, 'date', 'N/A')
            
            print(f"\n[{i}/{len(all_filings)}] {company_name} ({ticker}) - {filing_date}")
            
            result = analyze_comprehensive_filing(filing)
            
            if result and result['match_count'] > 0:
                relevant_filings.append(result)
                print(f"  ✅ Found {result['match_count']} positive matches")
                print(f"  📊 Share thresholds: {len(result['share_thresholds'])} types")
                print(f"  💰 Pricing info: {len(result['pricing'])} types")
                print(f"  📅 Important dates: {len(result['important_dates'])} types")
            else:
                if result:
                    print(f"  ➖ No relevant matches found")
                
        except Exception as e:
            print(f"  ❌ Error processing filing {i}: {e}")
            continue
    
    return relevant_filings

def save_comprehensive_results(relevant_filings: List[Dict[str, Any]], 
                             filename: str = 'recent_sc13e3_opportunities.csv') -> None:
    """Save comprehensive results to CSV."""
    if not relevant_filings:
        print("No relevant filings found")
        return
    
    # Flatten the nested dictionaries for CSV
    flattened_data = []
    for filing in relevant_filings:
        row = {
            'company': filing['company'],
            'ticker': filing['ticker'],
            'filing_date': filing['filing_date'],
            'accession': filing['accession'],
            'structure': filing.get('structure', 'unknown'),
            'url': filing['url'],
            'match_count': filing['match_count'],
            'positive_matches': ', '.join(filing['positive_matches']),
            'content_length': filing['content_length']
        }
        
        # Add share threshold info
        for threshold_type, values in filing['share_thresholds'].items():
            row[f'threshold_{threshold_type}'] = ', '.join(values) if values else ''
        
        # Add pricing info
        for price_type, values in filing['pricing'].items():
            row[f'price_{price_type}'] = ', '.join(values) if values else ''
        
        # Add date info
        for date_type, values in filing['important_dates'].items():
            row[f'date_{date_type}'] = ', '.join(values) if values else ''
        
        flattened_data.append(row)
    
    df = pd.DataFrame(flattened_data)
    
    print(f"\n📈 SUMMARY: Found {len(df)} potentially relevant filings")
    print("\nTop opportunities by filing date:")
    summary_df = df[['company', 'ticker', 'filing_date', 'match_count']].sort_values('filing_date', ascending=False)
    print(summary_df.to_string(index=False))
    
    df.to_csv(filename, index=False)
    print(f"\n💾 Detailed results saved to '{filename}'")

def print_detailed_opportunities(relevant_filings: List[Dict[str, Any]]) -> None:
    """Print detailed analysis of opportunities."""
    if not relevant_filings:
        return
    
    print(f"\n{'='*80}")
    print("DETAILED OPPORTUNITY ANALYSIS")
    print(f"{'='*80}")
    
    # Sort by filing date (most recent first)
    sorted_filings = sorted(relevant_filings, 
                           key=lambda x: x['filing_date'], 
                           reverse=True)
    
    for i, filing in enumerate(sorted_filings, 1):
        print(f"\n[{i}] {filing['company']} ({filing['ticker']})")
        print(f"    📅 Filing Date: {filing['filing_date']}")
        print(f"    🏗  Structure: {filing.get('structure', 'unknown')}")
        print(f"    🔗 URL: {filing['url']}")
        print(f"    📝 Accession: {filing['accession']}")
        print(f"    ✅ Positive Matches ({filing['match_count']}): {', '.join(filing['positive_matches'])}")
        
        if filing['share_thresholds']:
            print(f"    📊 Share Thresholds:")
            for threshold_type, values in filing['share_thresholds'].items():
                if values:
                    print(f"        {threshold_type}: {', '.join(values)}")
        
        if filing['pricing']:
            print(f"    💰 Pricing Information:")
            for price_type, values in filing['pricing'].items():
                if values:
                    print(f"        {price_type}: ${', $'.join(values)}")
        
        if filing['important_dates']:
            print(f"    📅 Important Dates:")
            for date_type, values in filing['important_dates'].items():
                if values:
                    print(f"        {date_type}: {', '.join(values)}")

def main() -> None:
    """Main execution function."""
    try:
        print("🔍 SC 13E3 Small Shareholder Opportunity Finder")
        print("=" * 50)
        
        relevant_filings = find_recent_opportunities()
        
        if not relevant_filings:
            print("\n❌ No relevant opportunities found in recent quarters.")
            print("This could mean:")
            print("- No SC 13E3 filings with small shareholder benefits recently")
            print("- All recent filings were filtered out (OTC, etc.)")
            print("- The keywords need adjustment")
            return
        
        save_comprehensive_results(relevant_filings)
        print_detailed_opportunities(relevant_filings)
        
        # Additional analysis
        high_opportunity_filings = [f for f in relevant_filings if f['match_count'] >= 3]
        if high_opportunity_filings:
            print(f"\n🎯 HIGH OPPORTUNITY FILINGS ({len(high_opportunity_filings)} filings with 3+ matches):")
            for filing in high_opportunity_filings:
                print(f"    • {filing['company']} ({filing['ticker']}) - {filing['match_count']} matches")
        
        # Filter by specific thresholds
        low_threshold_filings = []
        for filing in relevant_filings:
            for threshold_type, values in filing['share_thresholds'].items():
                for value in values:
                    try:
                        threshold = int(value.replace(',', ''))
                        if threshold <= 5000:  # 5,000 share threshold or less
                            low_threshold_filings.append(filing)
                            break
                    except (ValueError, AttributeError):
                        continue
                if filing in low_threshold_filings:
                    break
        
        if low_threshold_filings:
            print(f"\n🔥 LOW THRESHOLD OPPORTUNITIES ({len(low_threshold_filings)} filings with ≤5,000 share thresholds):")
            save_comprehensive_results(low_threshold_filings, 'low_threshold_opportunities.csv')
            for filing in low_threshold_filings:
                print(f"    • {filing['company']} ({filing['ticker']}) - Filed: {filing['filing_date']}")
        
        # Show filings with pricing information
        priced_filings = [f for f in relevant_filings if f['pricing']]
        if priced_filings:
            print(f"\n💰 FILINGS WITH PRICING INFO ({len(priced_filings)} filings):")
            for filing in priced_filings:
                print(f"    • {filing['company']} ({filing['ticker']})")
                for price_type, values in filing['pricing'].items():
                    if values:
                        print(f"        {price_type}: ${', $'.join(values)}")
        
        # Show filings with upcoming dates
        dated_filings = [f for f in relevant_filings if f['important_dates']]
        if dated_filings:
            print(f"\n📅 FILINGS WITH IMPORTANT DATES ({len(dated_filings)} filings):")
            for filing in dated_filings:
                print(f"    • {filing['company']} ({filing['ticker']})")
                for date_type, values in filing['important_dates'].items():
                    if values:
                        print(f"        {date_type}: {', '.join(values)}")
        
        print(f"\n{'=' * 50}")
        print("🎉 Analysis Complete!")
        print(f"📊 Total relevant filings: {len(relevant_filings)}")
        print(f"🎯 High opportunity (3+ matches): {len(high_opportunity_filings)}")
        print(f"🔥 Low threshold (≤5K shares): {len(low_threshold_filings)}")
        print(f"💰 With pricing info: {len(priced_filings)}")
        print(f"📅 With important dates: {len(dated_filings)}")
        
    except Exception as e:
        print(f"❌ Error in main execution: {e}")
        import traceback
        traceback.print_exc()

def analyze_specific_filing(accession_number: str) -> None:
    """Analyze a specific filing by accession number for detailed review."""
    try:
        print(f"🔍 Analyzing specific filing: {accession_number}")
        
        filing = edgar.get_filing(accession_number)
        if not filing:
            print(f"❌ Could not find filing {accession_number}")
            return
        
        result = analyze_comprehensive_filing(filing)
        if result:
            print(f"\n📋 DETAILED ANALYSIS:")
            print(f"Company: {result['company']} ({result['ticker']})")
            print(f"Filing Date: {result['filing_date']}")
            print(f"URL: {result['url']}")
            print(f"Content Length: {result['content_length']:,} characters")
            
            if result['positive_matches']:
                print(f"\n✅ Positive Matches ({len(result['positive_matches'])}):")
                for match in result['positive_matches']:
                    print(f"    • {match}")
            
            if result['share_thresholds']:
                print(f"\n📊 Share Thresholds:")
                for threshold_type, values in result['share_thresholds'].items():
                    if values:
                        print(f"    {threshold_type}: {', '.join(values)}")
            
            if result['pricing']:
                print(f"\n💰 Pricing Information:")
                for price_type, values in result['pricing'].items():
                    if values:
                        print(f"    {price_type}: ${', $'.join(values)}")
            
            if result['important_dates']:
                print(f"\n📅 Important Dates:")
                for date_type, values in result['important_dates'].items():
                    if values:
                        print(f"    {date_type}: {', '.join(values)}")
        
    except Exception as e:
        print(f"❌ Error analyzing specific filing: {e}")

def get_filing_statistics() -> None:
    """Get statistics about recent SC 13E3 filings."""
    try:
        print("📊 Getting SC 13E3 filing statistics...")
        
        quarters = get_recent_quarters()
        total_filings = 0
        
        for year, quarter in quarters:
            try:
                filings = edgar.get_filings(
                    year=year,
                    quarter=quarter,
                    form='SC 13E3',
                    amendments=True,
                    index='form'
                )
                
                count = len(filings) if filings else 0
                total_filings += count
                print(f"    {year} Q{quarter}: {count} filings")
                
            except Exception as e:
                print(f"    {year} Q{quarter}: Error - {e}")
        
        print(f"\n📈 Total SC 13E3 filings in last 2 quarters: {total_filings}")
        
    except Exception as e:
        print(f"❌ Error getting statistics: {e}")

def interactive_mode() -> None:
    """Interactive mode for exploring filings."""
    print("\n🎮 Interactive Mode")
    print("Available commands:")
    print("  'stats' - Show filing statistics")
    print("  'analyze <accession>' - Analyze specific filing")
    print("  'search' - Run main search")
    print("  'quit' - Exit")
    
    while True:
        try:
            command = input("\n> ").strip().lower()
            
            if command == 'quit':
                break
            elif command == 'stats':
                get_filing_statistics()
            elif command == 'search':
                main()
            elif command.startswith('analyze '):
                accession = command.replace('analyze ', '').strip()
                analyze_specific_filing(accession)
            else:
                print("❓ Unknown command. Type 'quit' to exit.")
                
        except KeyboardInterrupt:
            print("\n👋 Goodbye!")
            break
        except Exception as e:
            print(f"❌ Error: {e}")

if __name__ == "__main__":
    try:
        import sys
        
        # Check if interactive mode requested
        if len(sys.argv) > 1 and sys.argv[1] == '--interactive':
            interactive_mode()
        elif len(sys.argv) > 1 and sys.argv[1] == '--stats':
            get_filing_statistics()
        elif len(sys.argv) > 2 and sys.argv[1] == '--analyze':
            analyze_specific_filing(sys.argv[2])
        else:
            main()
            
            # Ask if user wants interactive mode
            try:
                response = input("\n🎮 Enter interactive mode? (y/n): ").strip().lower()
                if response in ['y', 'yes']:
                    interactive_mode()
            except KeyboardInterrupt:
                print("\n👋 Goodbye!")
                
    except Exception as e:
        print(f"❌ Fatal error: {e}")
        import traceback
        traceback.print_exc()