"""Equipment Condition Manager, local read-only equipment telemetry."""
from pathlib import Path
import site

# Optional installation is scoped to this project, never the system interpreter.
_dependencies = Path(__file__).resolve().parents[1] / '.deps'
if _dependencies.is_dir():
    site.addsitedir(str(_dependencies))

__version__ = '0.3.0'
