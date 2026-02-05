"""Data collection to CSV files for PUMS data."""

import csv
import logging
import os
from datetime import datetime
from pathlib import Path
from typing import Dict, List, Optional, Any

from src.census_api import CensusAPIClient, STATE_CODES

logger = logging.getLogger(__name__)


class PumsFileCollector:
    """Collects PUMS data from Census API and writes to CSV files."""

    def __init__(
        self,
        api_key: Optional[str] = None,
        year: Optional[int] = None,
        output_dir: str = "data",
    ):
        """Initialize the collector.
        
        Args:
            api_key: Census API key.
            year: Survey year to collect.
            output_dir: Directory to write CSV files.
        """
        self.client = CensusAPIClient(api_key=api_key, year=year)
        self.year = self.client.year
        self.output_dir = Path(output_dir)
        self.output_dir.mkdir(parents=True, exist_ok=True)

    def _write_csv(self, records: List[dict], filename: str) -> str:
        """Write records to a CSV file.
        
        Args:
            records: List of dictionaries to write.
            filename: Name of the output file.
            
        Returns:
            Path to the written file.
        """
        if not records:
            return ""
        
        filepath = self.output_dir / filename
        fieldnames = list(records[0].keys())
        
        with open(filepath, "w", newline="", encoding="utf-8") as f:
            writer = csv.DictWriter(f, fieldnames=fieldnames)
            writer.writeheader()
            writer.writerows(records)
        
        return str(filepath)

    def collect_person_data(
        self,
        state_codes: Optional[List[str]] = None,
    ) -> int:
        """Collect person-level PUMS data for specified states.
        
        Writes incrementally to CSV to avoid memory issues with large datasets.
        
        Args:
            state_codes: List of FIPS state codes. If None, collects all states.
            
        Returns:
            Total number of records collected.
        """
        if state_codes is None:
            state_codes = list(STATE_CODES.keys())
        
        filename = f"pums_person_{self.year}.csv"
        filepath = self.output_dir / filename
        total_records = 0
        first_write = True
        
        for state_code in state_codes:
            try:
                logger.info(f"Fetching person data for state {state_code}...")
                records = self.client.fetch_person_data(state_code)
                
                if records:
                    # Write incrementally to avoid memory buildup
                    if first_write:
                        fieldnames = list(records[0].keys())
                        with open(filepath, "w", newline="", encoding="utf-8") as f:
                            writer = csv.DictWriter(f, fieldnames=fieldnames)
                            writer.writeheader()
                            writer.writerows(records)
                        first_write = False
                    else:
                        with open(filepath, "a", newline="", encoding="utf-8") as f:
                            writer = csv.DictWriter(f, fieldnames=list(records[0].keys()))
                            writer.writerows(records)
                    
                    total_records += len(records)
                    logger.info(f"Fetched {len(records)} person records for state {state_code}")
                else:
                    logger.warning(f"No person records found for state {state_code}")
                    
            except Exception as e:
                logger.error(f"Failed to collect person data for state {state_code}: {e}")
                logger.warning(f"Skipping state {state_code}, continuing with remaining states...")
                continue
        
        if total_records > 0:
            logger.info(f"Wrote {total_records} person records to {filepath}")
        
        return total_records

    def collect_household_data(
        self,
        state_codes: Optional[List[str]] = None,
    ) -> int:
        """Collect household-level PUMS data for specified states.
        
        Writes incrementally to CSV to avoid memory issues with large datasets.
        
        Args:
            state_codes: List of FIPS state codes. If None, collects all states.
            
        Returns:
            Total number of records collected.
        """
        if state_codes is None:
            state_codes = list(STATE_CODES.keys())
        
        filename = f"pums_household_{self.year}.csv"
        filepath = self.output_dir / filename
        total_records = 0
        first_write = True
        
        for state_code in state_codes:
            try:
                logger.info(f"Fetching household data for state {state_code}...")
                records = self.client.fetch_household_data(state_code)
                
                if records:
                    # Write incrementally to avoid memory buildup
                    if first_write:
                        fieldnames = list(records[0].keys())
                        with open(filepath, "w", newline="", encoding="utf-8") as f:
                            writer = csv.DictWriter(f, fieldnames=fieldnames)
                            writer.writeheader()
                            writer.writerows(records)
                        first_write = False
                    else:
                        with open(filepath, "a", newline="", encoding="utf-8") as f:
                            writer = csv.DictWriter(f, fieldnames=list(records[0].keys()))
                            writer.writerows(records)
                    
                    total_records += len(records)
                    logger.info(f"Fetched {len(records)} household records for state {state_code}")
                else:
                    logger.warning(f"No household records found for state {state_code}")
                    
            except Exception as e:
                logger.error(f"Failed to collect household data for state {state_code}: {e}")
                logger.warning(f"Skipping state {state_code}, continuing with remaining states...")
                continue
        
        if total_records > 0:
            logger.info(f"Wrote {total_records} household records to {filepath}")
        
        return total_records

    def collect_all(
        self,
        state_codes: Optional[List[str]] = None,
    ) -> dict:
        """Collect both person and household data.
        
        Args:
            state_codes: List of FIPS state codes. If None, collects all states.
            
        Returns:
            Dictionary with counts of collected records.
        """
        logger.info(f"Starting full data collection for year {self.year}")
        
        person_count = self.collect_person_data(state_codes)
        household_count = self.collect_household_data(state_codes)
        
        logger.info(
            f"Collection complete: {person_count} person records, "
            f"{household_count} household records"
        )
        
        return {
            "person_records": person_count,
            "household_records": household_count,
            "year": self.year,
            "output_dir": str(self.output_dir),
        }
    
    def get_existing_data_files(self) -> Dict[str, List[int]]:
        """Find existing PUMS data files and their years.
        
        Returns:
            Dictionary with 'person' and 'household' keys, each containing
            a list of years for which data files exist.
        """
        existing = {"person": [], "household": []}
        
        for filepath in self.output_dir.glob("pums_person_*.csv"):
            try:
                year = int(filepath.stem.split("_")[-1])
                existing["person"].append(year)
            except ValueError:
                continue
        
        for filepath in self.output_dir.glob("pums_household_*.csv"):
            try:
                year = int(filepath.stem.split("_")[-1])
                existing["household"].append(year)
            except ValueError:
                continue
        
        existing["person"].sort(reverse=True)
        existing["household"].sort(reverse=True)
        
        return existing
    
    @classmethod
    def collect_latest_available(
        cls,
        api_key: Optional[str] = None,
        output_dir: str = "data",
        state_codes: Optional[List[str]] = None,
        data_type: str = "person",
        force_download: bool = False,
    ) -> Dict[str, Any]:
        """Find and collect the latest available PUMS data.
        
        This method:
        1. Checks which years are available from the Census API
        2. Compares against existing local data files
        3. Downloads newer data if available (or if force_download=True)
        
        Args:
            api_key: Census API key.
            output_dir: Directory to write CSV files.
            state_codes: List of state codes. If None, collects all states.
            data_type: 'person', 'household', or 'all'.
            force_download: If True, download even if file already exists.
            
        Returns:
            Dictionary with collection results and metadata.
        """
        logger.info("Checking for latest available PUMS data...")
        
        # Find available years
        available_years = CensusAPIClient.find_available_years(api_key)
        
        if not available_years:
            return {
                "success": False,
                "error": "No PUMS data years found. Check API key and connectivity.",
                "available_years": [],
            }
        
        latest_year = available_years[0]
        logger.info(f"Latest available year: {latest_year}")
        
        # Check existing files
        collector = cls(api_key=api_key, year=latest_year, output_dir=output_dir)
        existing = collector.get_existing_data_files()
        
        result = {
            "success": True,
            "available_years": available_years,
            "latest_available": latest_year,
            "existing_person_years": existing["person"],
            "existing_household_years": existing["household"],
            "downloaded": False,
            "records_collected": 0,
        }
        
        # Check if we need to download
        needs_download = force_download
        
        if data_type in ("person", "all"):
            if latest_year not in existing["person"]:
                needs_download = True
                logger.info(f"Person data for {latest_year} not found locally")
            else:
                logger.info(f"Person data for {latest_year} already exists")
        
        if data_type in ("household", "all"):
            if latest_year not in existing["household"]:
                needs_download = True
                logger.info(f"Household data for {latest_year} not found locally")
            else:
                logger.info(f"Household data for {latest_year} already exists")
        
        if not needs_download:
            result["message"] = f"Data for {latest_year} already exists. Use force_download=True to re-download."
            return result
        
        # Download the data
        logger.info(f"Downloading {data_type} data for year {latest_year}...")
        
        try:
            if data_type == "person":
                count = collector.collect_person_data(state_codes)
                result["records_collected"] = count
            elif data_type == "household":
                count = collector.collect_household_data(state_codes)
                result["records_collected"] = count
            else:  # all
                counts = collector.collect_all(state_codes)
                result["records_collected"] = counts["person_records"] + counts["household_records"]
                result["person_records"] = counts["person_records"]
                result["household_records"] = counts["household_records"]
            
            result["downloaded"] = True
            result["year_downloaded"] = latest_year
            result["output_file"] = str(collector.output_dir / f"pums_{data_type}_{latest_year}.csv")
            
        except Exception as e:
            result["success"] = False
            result["error"] = str(e)
        
        return result
    
    @classmethod
    def check_for_updates(
        cls,
        api_key: Optional[str] = None,
        output_dir: str = "data",
    ) -> Dict[str, Any]:
        """Check if newer PUMS data is available than what's downloaded.
        
        Args:
            api_key: Census API key.
            output_dir: Directory containing existing data files.
            
        Returns:
            Dictionary with update availability information.
        """
        logger.info("Checking for PUMS data updates...")
        
        # Find available years from API
        available_years = CensusAPIClient.find_available_years(api_key)
        
        if not available_years:
            return {
                "update_available": False,
                "error": "Could not check Census API for available years",
            }
        
        latest_available = available_years[0]
        
        # Check existing files
        output_path = Path(output_dir)
        output_path.mkdir(parents=True, exist_ok=True)
        
        existing_person = []
        existing_household = []
        
        for filepath in output_path.glob("pums_person_*.csv"):
            try:
                year = int(filepath.stem.split("_")[-1])
                existing_person.append(year)
            except ValueError:
                continue
        
        for filepath in output_path.glob("pums_household_*.csv"):
            try:
                year = int(filepath.stem.split("_")[-1])
                existing_household.append(year)
            except ValueError:
                continue
        
        latest_local_person = max(existing_person) if existing_person else None
        latest_local_household = max(existing_household) if existing_household else None
        
        person_update = latest_local_person is None or latest_available > latest_local_person
        household_update = latest_local_household is None or latest_available > latest_local_household
        
        return {
            "update_available": person_update or household_update,
            "available_years": available_years,
            "latest_available": latest_available,
            "local_person_years": sorted(existing_person, reverse=True),
            "local_household_years": sorted(existing_household, reverse=True),
            "latest_local_person": latest_local_person,
            "latest_local_household": latest_local_household,
            "person_update_available": person_update,
            "household_update_available": household_update,
            "recommendation": (
                f"Download {latest_available} data" if (person_update or household_update)
                else "Data is up to date"
            ),
        }
