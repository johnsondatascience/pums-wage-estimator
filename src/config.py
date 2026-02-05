"""Configuration management for the PUMS data collector."""

import os
from dataclasses import dataclass
from dotenv import load_dotenv
from sqlalchemy import URL

load_dotenv()


@dataclass
class DatabaseConfig:
    """Database connection configuration."""
    host: str = os.getenv("POSTGRES_HOST", "localhost")
    port: int = int(os.getenv("POSTGRES_PORT", "5432"))
    user: str = os.getenv("POSTGRES_USER", "pums_user")
    password: str = os.getenv("POSTGRES_PASSWORD", "pums_password")
    database: str = os.getenv("POSTGRES_DB", "pums_db")

    @property
    def connection_string(self) -> URL:
        """Return SQLAlchemy connection URL.
        
        Uses URL.create() to handle credentials securely, avoiding
        password exposure in logs and stack traces.
        """
        return URL.create(
            drivername="postgresql",
            username=self.user,
            password=self.password,
            host=self.host,
            port=self.port,
            database=self.database
        )


@dataclass
class CensusConfig:
    """Census API configuration.
    
    Note on data availability:
    - ACS 1-year PUMS data is released ~11 months after the year ends
    - 2023 data: Released September 2024
    - 2024 data: Expected September 2025
    - 2025 data: Expected September 2026
    
    Use `python main.py --check-years` to see current availability.
    Use `python main.py --collect-latest` to auto-download the latest data.
    """
    api_key: str = os.getenv("CENSUS_API_KEY", "")
    base_url: str = "https://api.census.gov/data"
    year: int = int(os.getenv("ACS_YEAR", "2023"))  # Default to 2023 (most likely available)
    dataset: str = os.getenv("ACS_DATASET", "acs/acs1/pums")

    @property
    def api_url(self) -> str:
        """Return full API URL for the configured dataset."""
        return f"{self.base_url}/{self.year}/{self.dataset}"


# Global config instances
db_config = DatabaseConfig()
census_config = CensusConfig()
