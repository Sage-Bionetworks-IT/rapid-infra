import sys
from pathlib import Path

# The Pulumi program's modules (storage.py, projects.py) import one another as they do when
# Pulumi runs infra/, and src/ as the package the program puts on sys.path
ROOT = Path(__file__).parents[1]
for _dir in (ROOT / "infra", ROOT):
    if str(_dir) not in sys.path:
        sys.path.insert(0, str(_dir))
