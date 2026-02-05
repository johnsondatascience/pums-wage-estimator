"""Main entry point for the ACS PUMS Data Collector."""

import argparse
import json
import logging
import sys

from src.census_api import CensusAPIClient, STATE_CODES
from src.file_collector import PumsFileCollector
from src.config import census_config

# Configure logging
logging.basicConfig(
    level=logging.INFO,
    format="%(asctime)s - %(name)s - %(levelname)s - %(message)s",
    handlers=[
        logging.StreamHandler(sys.stdout),
    ],
)
logger = logging.getLogger(__name__)


def list_states() -> None:
    """Print available state codes."""
    print("\nAvailable State Codes:")
    print("-" * 40)
    for code, name in sorted(STATE_CODES.items(), key=lambda x: x[1]):
        print(f"  {code}: {name}")
    print()


def check_connections() -> bool:
    """Check API connectivity."""
    print("\nChecking connections...")
    
    # Check Census API
    print("  Census API: ", end="")
    client = CensusAPIClient()
    if client.test_connection():
        print("OK")
    else:
        print("FAILED")
        if not census_config.api_key:
            print("    Warning: No API key configured. Get one at:")
            print("    https://api.census.gov/data/key_signup.html")
        return False
    
    print()
    return True


def check_available_years() -> None:
    """Check which years of PUMS data are available."""
    print("\nChecking available PUMS data years...")
    print("-" * 50)
    
    try:
        report = CensusAPIClient.get_data_availability_report()
        
        print(f"\nCheck performed: {report['check_date'][:10]}")
        print(f"\nAvailable years: {', '.join(map(str, report['available_years']))}")
        print(f"Latest available: {report['latest_available']}")
        
        print(f"\nNext expected release:")
        print(f"  Year: {report['expected_next_release']['year']}")
        print(f"  Expected: {report['expected_next_release']['expected_date']}")
        print(f"  Note: {report['expected_next_release']['note']}")
        
    except Exception as e:
        logger.error(f"Failed to check available years: {e}")
        sys.exit(1)


def check_for_updates(output_dir: str = "data") -> None:
    """Check if newer PUMS data is available."""
    print("\nChecking for PUMS data updates...")
    print("-" * 50)
    
    try:
        result = PumsFileCollector.check_for_updates(output_dir=output_dir)
        
        print(f"\nLatest available from Census: {result['latest_available']}")
        print(f"\nLocal data files:")
        
        if result['local_person_years']:
            print(f"  Person data: {', '.join(map(str, result['local_person_years']))}")
            print(f"    Latest: {result['latest_local_person']}")
        else:
            print(f"  Person data: None found")
        
        if result['local_household_years']:
            print(f"  Household data: {', '.join(map(str, result['local_household_years']))}")
            print(f"    Latest: {result['latest_local_household']}")
        else:
            print(f"  Household data: None found")
        
        print(f"\nUpdate status:")
        if result['update_available']:
            print(f"  ⚠️  UPDATE AVAILABLE!")
            if result['person_update_available']:
                print(f"      Person data: {result['latest_available']} available (current: {result['latest_local_person'] or 'none'})")
            if result['household_update_available']:
                print(f"      Household data: {result['latest_available']} available (current: {result['latest_local_household'] or 'none'})")
            print(f"\n  Recommendation: {result['recommendation']}")
            print(f"\n  To download: python main.py --collect-latest person")
        else:
            print(f"  ✅ Data is up to date ({result['latest_available']})")
        
    except Exception as e:
        logger.error(f"Failed to check for updates: {e}")
        sys.exit(1)


def collect_latest(
    data_type: str,
    states: list,
    output_dir: str = "data",
    force: bool = False,
) -> None:
    """Collect the latest available PUMS data.
    
    Args:
        data_type: Type of data to collect ('person', 'household', or 'all').
        states: List of state codes to collect.
        output_dir: Directory to write output files.
        force: Force re-download even if file exists.
    """
    state_codes = states if states else None
    state_desc = ", ".join(states) if states else "all states"
    
    print(f"\nFinding and collecting latest {data_type} data for {state_desc}...")
    print(f"Output directory: {output_dir}")
    print("-" * 60)
    
    try:
        result = PumsFileCollector.collect_latest_available(
            output_dir=output_dir,
            state_codes=state_codes,
            data_type=data_type,
            force_download=force,
        )
        
        if not result['success']:
            print(f"\n❌ Collection failed: {result.get('error', 'Unknown error')}")
            sys.exit(1)
        
        print(f"\nAvailable years: {', '.join(map(str, result['available_years']))}")
        print(f"Latest available: {result['latest_available']}")
        
        if result['downloaded']:
            print(f"\n✅ Downloaded {data_type} data for year {result['year_downloaded']}")
            print(f"   Records collected: {result['records_collected']:,}")
            if 'person_records' in result:
                print(f"     Person records: {result['person_records']:,}")
            if 'household_records' in result:
                print(f"     Household records: {result['household_records']:,}")
        else:
            print(f"\nℹ️  {result.get('message', 'No download performed')}")
        
    except Exception as e:
        logger.error(f"Collection failed: {e}")
        sys.exit(1)


def collect_data(
    data_type: str,
    states: list,
    year: int,
    output_dir: str = "data",
) -> None:
    """Run data collection.
    
    Args:
        data_type: Type of data to collect ('person', 'household', or 'all').
        states: List of state codes to collect.
        year: Survey year.
        output_dir: Directory to write output files.
    """
    collector = PumsFileCollector(year=year, output_dir=output_dir)
    
    state_codes = states if states else None
    state_desc = ", ".join(states) if states else "all states"
    
    print(f"\nCollecting {data_type} data for {state_desc}, year {year}...")
    print(f"Output directory: {output_dir}")
    print("-" * 60)
    
    try:
        if data_type == "person":
            count = collector.collect_person_data(state_codes)
            print(f"\nCompleted: {count} person records written to {output_dir}/")
        elif data_type == "household":
            count = collector.collect_household_data(state_codes)
            print(f"\nCompleted: {count} household records written to {output_dir}/")
        else:  # all
            results = collector.collect_all(state_codes)
            print(f"\nCompleted:")
            print(f"  Person records: {results['person_records']}")
            print(f"  Household records: {results['household_records']}")
            print(f"  Output: {results['output_dir']}/")
    except Exception as e:
        logger.error(f"Collection failed: {e}")
        sys.exit(1)


def main():
    """Main entry point."""
    parser = argparse.ArgumentParser(
        description="ACS PUMS Data Collector - Fetch Census Bureau microdata",
        formatter_class=argparse.RawDescriptionHelpFormatter,
        epilog="""
Examples:
  # Check connectivity
  python main.py --check
  
  # List available state codes
  python main.py --list-states
  
  # Check what years are available from Census API
  python main.py --check-years
  
  # Check if newer data is available than what you have locally
  python main.py --check-updates
  
  # Automatically download the LATEST available data
  python main.py --collect-latest person
  python main.py --collect-latest all --states 06
  
  # Collect data for a specific year
  python main.py --collect all --states 06
  python main.py --collect person --states 06 36 48
  python main.py --collect all --year 2024 --states 06
  
  # Force re-download even if file exists
  python main.py --collect-latest person --force
        """,
    )
    
    parser.add_argument(
        "--check",
        action="store_true",
        help="Check API connectivity",
    )
    parser.add_argument(
        "--list-states",
        action="store_true",
        help="List available state codes",
    )
    parser.add_argument(
        "--check-years",
        action="store_true",
        help="Check which years of PUMS data are available from Census API",
    )
    parser.add_argument(
        "--check-updates",
        action="store_true",
        help="Check if newer PUMS data is available than your local files",
    )
    parser.add_argument(
        "--collect",
        choices=["person", "household", "all"],
        help="Type of data to collect for a specific year",
    )
    parser.add_argument(
        "--collect-latest",
        choices=["person", "household", "all"],
        help="Automatically find and collect the LATEST available data",
    )
    parser.add_argument(
        "--states",
        nargs="+",
        help="State codes to collect (e.g., 06 36 48). If not specified, collects all states.",
    )
    parser.add_argument(
        "--year",
        type=int,
        default=census_config.year,
        help=f"Survey year for --collect (default: {census_config.year})",
    )
    parser.add_argument(
        "--output",
        default="data",
        help="Output directory for CSV files (default: data)",
    )
    parser.add_argument(
        "--force",
        action="store_true",
        help="Force re-download even if file already exists (for --collect-latest)",
    )
    
    args = parser.parse_args()
    
    # Handle commands
    if args.list_states:
        list_states()
        return
    
    if args.check:
        success = check_connections()
        sys.exit(0 if success else 1)
    
    if args.check_years:
        # Check connections first
        if not check_connections():
            print("Please fix connection issues first.")
            sys.exit(1)
        check_available_years()
        return
    
    if args.check_updates:
        # Check connections first
        if not check_connections():
            print("Please fix connection issues first.")
            sys.exit(1)
        check_for_updates(args.output)
        return
    
    if args.collect_latest:
        # Validate state codes
        if args.states:
            invalid = [s for s in args.states if s not in STATE_CODES]
            if invalid:
                print(f"Error: Invalid state codes: {', '.join(invalid)}")
                print("Use --list-states to see valid codes.")
                sys.exit(1)
        
        # Check connections before collecting
        if not check_connections():
            print("Please fix connection issues before collecting data.")
            sys.exit(1)
        
        collect_latest(args.collect_latest, args.states, args.output, args.force)
        return
    
    if args.collect:
        # Validate state codes
        if args.states:
            invalid = [s for s in args.states if s not in STATE_CODES]
            if invalid:
                print(f"Error: Invalid state codes: {', '.join(invalid)}")
                print("Use --list-states to see valid codes.")
                sys.exit(1)
        
        # Check connections before collecting
        if not check_connections():
            print("Please fix connection issues before collecting data.")
            sys.exit(1)
        
        collect_data(args.collect, args.states, args.year, args.output)
        return
    
    # No command specified
    parser.print_help()


if __name__ == "__main__":
    main()
