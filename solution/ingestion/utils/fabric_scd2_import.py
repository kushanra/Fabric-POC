"""
Fabric import helper for scd2_utils via poc-prepare-env.

Canonical runtime copy:
  solution/ingestion/poc-prepare-env.Environment/Libraries/CustomLibraries/scd2_utils.py
Edit solution/ingestion/utils/scd2_utils.py first, then copy to CustomLibraries before commit.
"""

FABRIC_SCD2_IMPORT_SNIPPET = '''
# scd2_utils ships as a custom library on poc-prepare-env (Libraries/CustomLibraries).
try:
    from scd2_utils import apply_scd2_merge
except ImportError as exc:
    raise ImportError(
        "scd2_utils is not available. Attach this notebook to poc-prepare-env, "
        "sync Libraries/CustomLibraries/scd2_utils.py from Git, and publish the environment."
    ) from exc
'''
