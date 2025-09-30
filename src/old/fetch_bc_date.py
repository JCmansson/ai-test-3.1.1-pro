# fetch_bc_date.py
"""
Fetch Business Central (BC) configuration tables for multiple companies and export
to a multi-sheet Excel workbook with a summary sheet.

TXO patterns used:
- parse_args_and_load_config(require_token=True)
- TxoDataHandler for all file I/O (save_with_timestamp)
- Dir.* constants (no string literals for directories)
- create_rest_api / ApiManager for HTTP client
- setup_logger for structured, redacted logging
- Hard-fail config access: config['key']

Usage:
    python src/fetch_bc_date.py chris test
Traceback (most recent call last):
  File "/Users/chris/PycharmProjects/ai-test-3.1.1-pro/src/fetch_bc_date.py", line 33, in <module>
    from utils.logger import setup_logger
ModuleNotFoundError: No module named 'utils'
Expected output:
    output/chris-test-bc-data.xlsx
"""

from __future__ import annotations

# --- Standard library imports
from dataclasses import dataclass, field
from typing import Any, Dict, List, Tuple
from urllib.parse import quote
import time

# --- Third-party imports
import pandas as pd  # Used for DataFrame creation

# --- TXO framework imports
from utils.logger import setup_logger
from utils.script_runner import parse_args_and_load_config
from utils.load_n_save import TxoDataHandler
from utils.path_helpers import Dir
from utils.api_factory import create_rest_api, ApiManager
from utils.exceptions import (
    HelpfulError,
    ApiError,
    ApiAuthenticationError,
    ApiTimeoutError,
    TxoBaseError,
)

logger = setup_logger()
data_handler = TxoDataHandler()


# --- Processing results pattern ------------------------------------------------
@dataclass
class ProcessingResults:
    """Track operation results for summary reporting."""
    created: List[str] = field(default_factory=list)
    updated: List[str] = field(default_factory=list)
    failed: List[str] = field(default_factory=list)
    expected_errors: int = 0

    def add_success(self, api_name: str, company: str, operation: str = "updated") -> None:
        ident = f"{api_name}/{company}"
        if operation == "created":
            self.created.append(ident)
        else:
            self.updated.append(ident)

    def add_failure(self, api_name: str, company: str, message: str) -> None:
        self.failed.append(f"{api_name}/{company}: {message}")

    def summary(self) -> str:
        total_success = len(self.created) + len(self.updated)
        if self.failed:
            return (f"❌ Completed with {len(self.failed)} failures: "
                    f"{len(self.created)} created, {len(self.updated)} updated, "
                    f"{len(self.failed)} failed")
        note = f" ({self.expected_errors} handled expected duplicates)" if self.expected_errors else ""
        return f"✅ All {total_success} operations successful: {len(self.created)} created, {len(self.updated)} updated{note}"


# --- Helpers ------------------------------------------------------------------
def _build_bc_url(base_url: str, tenant_id: str, environment: str, company: str, entity_set: str) -> str:
    """
    Construct the full Business Central OData v4 URL for a given company & entity set.
    Example:
    https://api.businesscentral.dynamics.com/v2.0/{tenant}/{environment}/ODataV4/Company('TXO')/IntercompanyPartner
    """
    # Encode the company name for inclusion inside OData key quotes
    encoded_company = quote(company, safe="")
    return (
        f"{base_url}/v2.0/{tenant_id}/{environment}/ODataV4/Company('{encoded_company}')/{entity_set}"
    )


def _fetch_odata_collection(rest_api, url: str, context: str, delay_seconds: float) -> List[Dict[str, Any]]:
    """
    Fetch all pages for an OData collection, following @odata.nextLink when present.
    Returns a list of dicts (zero length if no rows).
    """
    rows: List[Dict[str, Any]] = []
    next_url: str | None = url

    while next_url:
        logger.info(f"{context} GET {next_url}")
        payload: Any = rest_api.get(next_url)
        # Typical OData v4 shape: {"@odata.context": "...", "value": [...], "@odata.nextLink": "..."}
        if isinstance(payload, dict):
            value = payload.get("value", [])
            rows.extend(value if isinstance(value, list) else [])
            next_url = payload.get("@odata.nextLink")
        elif isinstance(payload, list):
            # Some clients might already return the "value" list
            rows.extend(payload)
            next_url = None
        else:
            # Unexpected shape; record and stop
            logger.error(f"{context} Unexpected payload type: {type(payload)!r}")
            break

        if delay_seconds and next_url:
            time.sleep(delay_seconds)

    logger.info(f"{context} Retrieved {len(rows)} rows")
    return rows


def _to_dataframe(records: List[Dict[str, Any]]) -> pd.DataFrame:
    """Convert list of dicts to a pandas DataFrame (empty frame if no records)."""
    if not records:
        return pd.DataFrame()
    return pd.DataFrame.from_records(records)


def _safe_sheet_name(company: str, api_name: str) -> str:
    """
    Build a safe Excel sheet name under 31 chars.
    Format: {company}__{api}
    """
    raw = f"{company}__{api_name}"
    return raw[:31]  # openpyxl limit


# --- Main ---------------------------------------------------------------------
def main() -> None:
    # 1) Initialization – token required for BC API
    config = parse_args_and_load_config("Fetch BC configuration tables", require_token=True)

    # 2) Required configuration (hard-fail access)
    global_cfg = config['global']
    base_url: str = global_cfg['api-base-url']
    tenant_id: str = global_cfg['tenant-id']
    environment: str = global_cfg['bc-environment']
    api_version: str = global_cfg['api-version']  # Not used in path directly; kept for validation/consistency

    bc_cfg = config['business-central']
    companies: List[str] = bc_cfg['companies']
    apis: List[str] = bc_cfg['apis']
    output_filename: str = bc_cfg['output-filename']

    behavior = config['script-behavior']
    delay_seconds: float = float(behavior['api-delay-seconds'])

    # 3) Prepare API client
    results = ProcessingResults()
    all_sheets: Dict[str, pd.DataFrame] = {}
    summary_rows: List[Dict[str, Any]] = []

    env_label = f"BC-{environment}"  # For logging context

    with ApiManager(config) as manager:
        rest_api = manager.get_rest_api(require_auth=True)

        for company in companies:
            for api_name in apis:
                context = f"[{env_label}/{company}/{api_name}]"
                try:
                    url = _build_bc_url(base_url, tenant_id, environment, company, api_name)
                    records = _fetch_odata_collection(rest_api, url, context, delay_seconds)
                    df = _to_dataframe(records)
                    sheet = _safe_sheet_name(company, api_name)
                    all_sheets[sheet] = df

                    results.add_success(api_name, company, operation="updated")
                    summary_rows.append({
                        "environment": environment,
                        "company": company,
                        "api": api_name,
                        "status": "✅",
                        "row_count": len(df.index),
                        "message": "",
                    })
                except (ApiAuthenticationError, ApiTimeoutError, ApiError, TxoBaseError) as e:
                    logger.error(f"{context} API error: {e}")
                    results.add_failure(api_name, company, str(e))
                    summary_rows.append({
                        "environment": environment,
                        "company": company,
                        "api": api_name,
                        "status": "❌",
                        "row_count": 0,
                        "message": str(e),
                    })
                except KeyError as e:
                    # Configuration errors should fail fast with clear guidance
                    raise HelpfulError(
                        what_went_wrong=f"Missing configuration key: {e}",
                        how_to_fix="Open your org-env config JSON and add the required key (kebab-case).",
                        example='{"global": {"api-base-url": "...", "tenant-id": "...", "bc-environment": "TestSE"}}',
                    )
                except Exception as e:
                    logger.error(f"{context} Unexpected error: {e}")
                    results.add_failure(api_name, company, f"Unexpected: {e}")

    # 4) Build summary sheet
    summary_df = pd.DataFrame.from_records(summary_rows)
    all_sheets = {"Summary": summary_df, **all_sheets}

    # 5) Save to Excel (no timestamp added to respect exact filename requirement)
    output_path = data_handler.save_with_timestamp(
        all_sheets, Dir.OUTPUT, output_filename, add_timestamp=False
    )
    logger.info(f"Saved Excel report to: {output_path}")

    # 6) Log final summary
    logger.info(results.summary())


if __name__ == "__main__":
    main()
