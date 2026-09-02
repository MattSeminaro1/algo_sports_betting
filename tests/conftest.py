"""Put the repo root on sys.path so tests import the packages directly.

Without this, `pytest` from the repo root cannot see `batch_pickem` or
`shared` -- there is no installed package and no src layout, and requiring
PYTHONPATH to be set by hand would mean the agent daemon's pre-commit gate
fails for a reason that has nothing to do with the change under test.
"""

import sys
from pathlib import Path

ROOT = Path(__file__).resolve().parent.parent
if str(ROOT) not in sys.path:
    sys.path.insert(0, str(ROOT))
