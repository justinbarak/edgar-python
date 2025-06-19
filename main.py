import edgar
import pandas as pd
from datetime import datetime, timedelta
import re
from typing import List, Dict, Optional, Any, Union, Tuple

# Set your user agent (required by SEC)
edgar.set_identity("Acorn Concepts Inc. justin@conceptualacorn.com")

# Search for SC-13E3 filings
def search_sc13e3_by_year(year: int, quarter: Optional[int] = None) -> Optional[edgar.Filings]:
    """Search for SC 13E3 filings by year and optional quarter."""
    try:
        print(f"Searching SC 13E3 filings for year {year}" + (f", quarter {quarter}" if quarter else ""))
        
        filings: Optional[edgar.Filings] = edgar.get_filings(
            year=year,
            quarter=quarter,
            form='SC 13E3',
            amendments=True,
            index='form'
        )
        
        return filings
    except Exception as e:
        print(f"Error searching year {year}: {e}")
        return None

def search_multiple_years(start_year: int, end_year: int) -> List[edgar.Filing]:
    """Search for SC 13E3 filings across multiple years."""
    all_filings: List[edgar.Filing] = []
    
    for year in range(start_year, end_year + 1):
        filings = search_sc13e3_by_year(year)
        
        if filings and len(filings) > 0:
            all_filings.extend(list(filings))
            print(f"Found {len(filings)} filings in {year}")
        else:
            print(f"No filings found in {year}")
    
    return all_filings

# Keywords to look for in filings
KEYWORDS: List[str] = [
    'fractional shares',
    'no proration',
    'small shareholder',
    'odd lot',
    'minimum tender',
    'threshold',
    'cash in lieu',
    'cashing out',
    'below.*shares.*not.*prorated',
    'holders.*of.*fewer.*than',
    'shareholders.*holding.*less.*than'
]

def extract_specific_terms(filing_text: str) -> Dict[str, List[str]]:
    """Extract specific terms and thresholds mentioned in filings."""
    patterns: Dict[str, str] = {
        'share_threshold': r'(\d+(?:,\d+)*)\s+(?:or\s+fewer\s+)?(?:shares?|ADSs?)',
        'proration_exemption': r'no\s+proration.*?(\d+(?:,\d+)*)\s+(?:shares?|ADSs?)',
        'cash_out_threshold': r'cash.*?out.*?(?:holders?.*?)?(\d+(?:,\d+)*)\s+(?:shares?|ADSs?)',
        'minimum_tender': r'minimum.*?tender.*?(\d+(?:,\d+)*)\s+(?:shares?|ADSs?)'
    }
    
    findings: Dict[str, List[str]] = {}
    for pattern_name, pattern in patterns.items():
        matches: List[str] = re.findall(pattern, filing_text, re.IGNORECASE)
        if matches:
            findings[pattern_name] = matches
    
    return findings

def analyze_filing_content(filing: edgar.Filing) -> Optional[Dict[str, Any]]:
    """Extract and analyze filing content for relevant terms."""
    try:
        print(f"  Analyzing filing {filing.accession_number}...")
        
        # Get the filing content
        content: str = filing.text()
        if not content:
            print(f"  No content found for {filing.accession_number}")
            return None
            
        content_lower = content.lower()
        
        matches: List[str] = []
        for keyword in KEYWORDS:
            if re.search(keyword, content_lower):
                matches.append(keyword)
        
        # Extract specific terms and thresholds
        specific_terms: Dict[str, List[str]] = extract_specific_terms(content)
        
        return {
            'ticker': getattr(filing, 'ticker', 'N/A'),
            'company': getattr(filing, 'company', 'N/A'),
            'date': str(getattr(filing, 'date', 'N/A')),
            'accession': getattr(filing, 'accession_number', 'N/A'),
            'matches': matches,
            'match_count': len(matches),
            'specific_terms': specific_terms,
            'url': getattr(filing, 'url', 'N/A')
        }
    except Exception as e:
        print(f"  Error processing filing {getattr(filing, 'accession_number', 'unknown')}: {e}")
        return None

def find_relevant_filings(start_year: int, end_year: Optional[int] = None) -> List[Dict[str, Any]]:
    """Main search function to find relevant SC-13E3 filings."""
    if end_year is None:
        end_year = datetime.now().year
    
    print(f"Searching for SC-13E3 filings from {start_year} to {end_year}...")
    
    all_filings: List[edgar.Filing] = search_multiple_years(start_year, end_year)
    
    if not all_filings:
        print("No SC-13E3 filings found in the specified time range")
        return []
    
    print(f"Found {len(all_filings)} total SC-13E3 filings")
    
    relevant_filings: List[Dict[str, Any]] = []
    
    for i, filing in enumerate(all_filings, 1):
        try:
            company_name = getattr(filing, 'company', 'Unknown')
            ticker = getattr(filing, 'ticker', 'N/A')
            filing_date = getattr(filing, 'date', 'N/A')
            
            print(f"[{i}/{len(all_filings)}] {company_name} ({ticker}) - {filing_date}")
            
            result: Optional[Dict[str, Any]] = analyze_filing_content(filing)
            
            if result and result['match_count'] > 0:
                relevant_filings.append(result)
                print(f"  ✓ Found {result['match_count']} matches: {result['matches']}")
                if result['specific_terms']:
                    print(f"  ✓ Specific terms found: {result['specific_terms']}")
            else:
                print(f"  - No relevant matches found")
                
        except Exception as e:
            print(f"  Error processing filing {i}: {e}")
            continue
    
    return relevant_filings

def save_results_to_csv(relevant_filings: List[Dict[str, Any]], 
                       filename: str = 'sc13e3_small_shareholder_opportunities.csv') -> None:
    """Save results to CSV file."""
    if not relevant_filings:
        print("No relevant filings found with the specified criteria")
        return
    
    df: pd.DataFrame = pd.DataFrame(relevant_filings)
    
    # Expand specific_terms column for better readability
    df['specific_terms_str'] = df['specific_terms'].apply(
        lambda x: str(x) if x else ''
    )
    
    print(f"\nFound {len(df)} potentially relevant filings:")
    print(df[['company', 'ticker', 'date', 'match_count']].to_string())
    
    # Save results
    df.to_csv(filename, index=False)
    print(f"\nResults saved to '{filename}'")

def filter_by_share_threshold(relevant_filings: List[Dict[str, Any]], 
                            max_threshold: int = 5000) -> List[Dict[str, Any]]:
    """Filter filings by share threshold mentioned in specific terms."""
    filtered: List[Dict[str, Any]] = []
    
    for filing in relevant_filings:
        specific_terms: Dict[str, List[str]] = filing.get('specific_terms', {})
        
        # Check if any threshold is below our max_threshold
        for term_type, values in specific_terms.items():
            for value in values:
                try:
                    # Remove commas and convert to int
                    threshold: int = int(value.replace(',', ''))
                    if threshold <= max_threshold:
                        filtered.append(filing)
                        break
                except ValueError:
                    continue
            if filing in filtered:  # Break outer loop if already added
                break
    
    return filtered

def main() -> None:
    """Main execution function."""
    try:
        # Search the last few years - start conservatively
        current_year: int = datetime.now().year
        start_year: int = current_year  # Last 3 years
        
        print(f"Starting search from {start_year} to {current_year}")
        
        relevant_filings: List[Dict[str, Any]] = find_relevant_filings(start_year, current_year)
        
        if not relevant_filings:
            print("No relevant filings found. Try expanding the search criteria or time range.")
            return
        
        save_results_to_csv(relevant_filings)
        
        # Filter by share threshold
        low_threshold_filings = filter_by_share_threshold(relevant_filings, max_threshold=5000)
        if low_threshold_filings:
            print(f"\nFilings with thresholds <= 5,000 shares: {len(low_threshold_filings)}")
            save_results_to_csv(low_threshold_filings, 'low_threshold_opportunities.csv')
        
        # Print detailed results
        print(f"\n{'='*60}")
        print("DETAILED RESULTS")
        print(f"{'='*60}")
        
        for i, filing in enumerate(relevant_filings, 1):
            print(f"\n[{i}] {filing['company']} ({filing['ticker']})")
            print(f"    Date: {filing['date']}")
            print(f"    Accession: {filing['accession']}")
            print(f"    URL: {filing['url']}")
            print(f"    Keyword matches: {filing['matches']}")
            if filing['specific_terms']:
                print(f"    Specific terms: {filing['specific_terms']}")
            
    except Exception as e:
        print(f"Error in main execution: {e}")
        import traceback
        traceback.print_exc()

if __name__ == "__main__":
    main()