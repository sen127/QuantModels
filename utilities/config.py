import os
from pathlib import Path

# Authoritative Serving Database
# All production models, research, and standard views must target this file.
PROJECT_ROOT = Path(__file__).parent.parent.absolute()
SERVING_DB_PATH = str(PROJECT_ROOT / 'market_data' / 'warehouse' / 'QuantModels.db')
STAGING_DB_PATH = str(PROJECT_ROOT / 'market_data' / 'warehouse' / 'QuantModels_Warehouse.db')
