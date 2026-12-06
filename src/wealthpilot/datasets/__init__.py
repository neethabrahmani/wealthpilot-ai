"""User-supplied datasets (dashboard uploads): parse, validate, convert to the engine's own types.

Standard library only, so it can be tested without the dashboard dependencies.
"""

from .market import UploadedMarketPath, build_market_path
from .parsing import Issue, ParsedTable, parse_upload
from .schema import CASH_SYMBOL, SCHEMAS
from .validate import ValidationResult, validate_dataset

__all__ = ["CASH_SYMBOL", "Issue", "ParsedTable", "SCHEMAS", "UploadedMarketPath", "ValidationResult",
           "build_market_path", "parse_upload", "validate_dataset"]
