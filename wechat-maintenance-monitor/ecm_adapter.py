"""Load the standalone project's HTTP adapter; never import its storage."""
import importlib.util
from pathlib import Path

_source = Path(__file__).resolve().parent.parent / 'equipment-condition-manager' / 'integrations' / 'maintenance_workbench' / 'adapter.py'
_spec = importlib.util.spec_from_file_location('ecm_workbench_adapter', _source)
_module = importlib.util.module_from_spec(_spec)
_spec.loader.exec_module(_module)
ECMAdapter = _module.ECMAdapter
ECMUnavailable = _module.ECMUnavailable
