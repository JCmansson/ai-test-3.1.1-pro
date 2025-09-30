"""
Fetch Business Central API data and export to Excel.

Validates settings from Business Central tables via API, exports to multi-sheet Excel.
Supports multiple environments, companies, and API endpoints with configurable settings.
"""

from typing import Dict, Any, List, Optional
from dataclasses import dataclass, field

from utils.logger import setup_logger
from utils.script_runner import parse_args_and_load_config
from utils.load_n_save import TxoDataHandler
from utils.path_helpers import Dir
from utils.api_factory import create_rest_api
from utils.exceptions import HelpfulError, ApiError

logger = setup_logger()
data_handler = TxoDataHandler()


@dataclass
class ProcessingResults:
    """Track API call results for summary reporting."""
    successful: List[str] = field(default_factory=list)
    warnings: List[str] = field(default_factory=list)
    failed: List[str] = field(default_factory=list)

    def add_success(self, context: str, record_count: int):
        """Record successful API call."""
        self.successful.append(f"{context}: {record_count} records")

    def add_warning(self, context: str, message: str):
        """Record warning (non-fatal issue)."""
        self.warnings.append(f"{context}: {message}")

    def add_failure(self, context: str, error: str):
        """Record failed API call."""
        self.failed.append(f"{context}: {error}")

    def summary(self) -> str:
        """Generate user-friendly summary with status indicators."""
        total_calls = len(self.successful) + len(self.warnings) + len(self.failed)
        
        summary_lines = ["", "=" * 80, "SUMMARY REPORT", "=" * 80]
        
        # Successful calls
        if self.successful:
            summary_lines.append("\n✅ SUCCESSFUL API CALLS:")
            for item in self.successful:
                summary_lines.append(f"  {item}")
        
        # Warnings
        if self.warnings:
            summary_lines.append("\n⚠️  WARNINGS:")
            for item in self.warnings:
                summary_lines.append(f"  {item}")
        
        # Failures
        if self.failed:
            summary_lines.append("\n❌ FAILED API CALLS:")
            for item in self.failed:
                summary_lines.append(f"  {item}")
        
        # Overall status
        summary_lines.append("\n" + "=" * 80)
        if self.failed:
            summary_lines.append(
                f"❌ Completed with {len(self.failed)} failures: "
                f"{len(self.successful)} successful, {len(self.warnings)} warnings, "
                f"{len(self.failed)} failed (Total: {total_calls} calls)"
            )
        else:
            summary_lines.append(
                f"✅ All {len(self.successful)} API calls successful "
                f"({len(self.warnings)} warnings)"
            )
        summary_lines.append("=" * 80)
        
        return "\n".join(summary_lines)


def build_api_url(config: Dict[str, Any], environment: str, company: str, api_name: str) -> str:
    """
    Build Business Central OData API URL.
    
    Args:
        config: Configuration dictionary
        environment: BC environment name (e.g., 'TestSE')
        company: Company technical name (e.g., 'TXO')
        api_name: API endpoint name (e.g., 'IntercompanyPartner')
    
    Returns:
        Complete API URL
    
    Example:
        https://api.businesscentral.dynamics.com/v2.0/{tenant}/TestSE/ODataV4/Company('TXO')/IntercompanyPartner
    """
    bc_config = config['business-central']
    base_url = bc_config['base-url']
    tenant_id = config['global']['tenant-id']
    
    url = f"{base_url}/{tenant_id}/{environment}/ODataV4/Company('{company}')/{api_name}"
    return url


def fetch_api_data(api, url: str, context: str) -> Optional[List[Dict[str, Any]]]:
    """
    Fetch data from Business Central API.
    
    Args:
        api: Configured REST API client
        url: Complete API URL
        context: Logging context string
    
    Returns:
        List of records or None if error
    
    Raises:
        ApiError: If API call fails
    """
    logger.debug(f"{context} Calling API: {url}")
    
    try:
        response = api.get(url)
        
        # BC OData responses have 'value' array
        if isinstance(response, dict) and 'value' in response:
            records = response['value']
            logger.debug(f"{context} Retrieved {len(records)} records")
            return records
        else:
            logger.warning(f"{context} Unexpected response format (no 'value' key)")
            return None
            
    except ApiError as e:
        logger.error(f"{context} API call failed: {e}")
        raise


def process_bc_apis(config: Dict[str, Any]) -> Dict[str, Any]:
    """
    Process all Business Central API calls and collect data.
    
    Args:
        config: Configuration dictionary with BC settings
    
    Returns:
        Dictionary with sheet_name -> DataFrame mappings
    """
    results = ProcessingResults()
    all_data = {}
    
    # Create API client with authentication
    api = create_rest_api(config, require_auth=True)
    
    # Extract configuration
    bc_config = config['business-central']
    environments = bc_config['environments']
    companies = bc_config['companies']
    apis = bc_config['apis']
    
    logger.info(f"Processing {len(environments)} environments, {len(companies)} companies, {len(apis)} APIs")
    
    # Process all combinations
    for environment in environments:
        for company in companies:
            for api_name in apis:
                # Build hierarchical context for logging (ADR-B006)
                context = f"[{environment}/{company}/{api_name}]"
                
                try:
                    # Build API URL
                    url = build_api_url(config, environment, company, api_name)
                    logger.info(f"{context} Starting API call")
                    
                    # Fetch data
                    records = fetch_api_data(api, url, context)
                    
                    if records is None:
                        # Unexpected format
                        results.add_failure(context, "Unexpected response format")
                        continue
                    
                    if len(records) == 0:
                        # Empty response - warning, not failure
                        logger.warning(f"{context} No records returned (empty response)")
                        results.add_warning(context, "0 records (empty response)")
                        continue
                    
                    # Success - store data
                    sheet_name = f"{environment}_{company}_{api_name}"
                    all_data[sheet_name] = records
                    results.add_success(context, len(records))
                    logger.info(f"{context} ✅ Retrieved {len(records)} records")
                    
                except ApiError as e:
                    # HTTP errors or API failures
                    error_msg = f"{e.status_code} - {str(e)}" if hasattr(e, 'status_code') else str(e)
                    results.add_failure(context, error_msg)
                    logger.error(f"{context} ❌ {error_msg}")
                    continue
                
                except Exception as e:
                    # Unexpected errors
                    results.add_failure(context, f"Unexpected error: {str(e)}")
                    logger.error(f"{context} ❌ Unexpected error: {e}", exc_info=True)
                    continue
    
    return all_data, results


def main():
    """Main script execution."""
    
    # Initialize with OAuth requirement
    config = parse_args_and_load_config(
        "Fetch Business Central API data and export to Excel",
        require_token=True
    )
    
    org_id = config['_org_id']
    env_type = config['_env_type']
    
    logger.info(f"Starting BC data fetch for {org_id}/{env_type}")
    
    # Validate configuration
    try:
        bc_config = config['business-central']
        required_keys = ['base-url', 'environments', 'companies', 'apis']
        for key in required_keys:
            if key not in bc_config:
                raise HelpfulError(
                    what_went_wrong=f"Missing required config key: business-central.{key}",
                    how_to_fix=f"Add '{key}' to business-central section in config file",
                    example=f'"business-central": {{ "{key}": [...] }}'
                )
    except KeyError as e:
        raise HelpfulError(
            what_went_wrong="Missing 'business-central' configuration section",
            how_to_fix="Add 'business-central' section to config file with BC settings",
            example='See config/org-env-config_example.json for structure'
        )
    
    # Process all API calls
    logger.info("Fetching data from Business Central APIs")
    all_data, results = process_bc_apis(config)
    
    # Convert to DataFrames and save to Excel
    if all_data:
        logger.info(f"Converting {len(all_data)} datasets to Excel sheets")
        
        # Import pandas for DataFrame conversion
        import pandas as pd
        sheets = {name: pd.DataFrame(data) for name, data in all_data.items()}
        
        # Save multi-sheet Excel
        output_filename = f"{org_id}-{env_type}-bc-data.xlsx"
        output_path = data_handler.save_with_timestamp(
            sheets, 
            Dir.OUTPUT, 
            output_filename,
            add_timestamp=True
        )
        
        logger.info(f"✅ Saved Excel file: {output_path}")
    else:
        logger.warning("⚠️  No data retrieved - Excel file not created")
    
    # Display summary
    logger.info(results.summary())
    
    # Return exit code based on results
    if results.failed:
        logger.warning("Script completed with failures")
        return 1
    else:
        logger.info("Script completed successfully")
        return 0


if __name__ == "__main__":
    exit(main())
