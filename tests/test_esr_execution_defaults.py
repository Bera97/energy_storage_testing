"""ESR planning derives execution settings when the profile omits them."""
from copy import deepcopy
from pathlib import Path
import pytest
import yaml
from experiments.esr_planning import build_esr_plan
CONFIG = Path(__file__).resolve().parent.parent / "configs" / "esr_rest_7_8_ch1.yaml"
def document():
    return yaml.safe_load(CONFIG.read_text(encoding="utf-8"))
def test_plan_without_execution_matches_explicit_execution():
    derived = document()
    assert "execution" not in derived
    explicit = deepcopy(derived)
    explicit["execution"] = {"expected_serial": "MY61391173", "maximum_voltage_v": 3.81,
                             "maximum_current_a": 0.4}
    assert build_esr_plan(derived) == build_esr_plan(explicit)
def test_placeholder_serial_without_execution_is_refused():
    doc = document()
    doc["instrument"]["visa_address"] = "USB0::0x2A8D::0x9201::REPLACE_SERIAL::0::INSTR"
    with pytest.raises(ValueError, match="execution.expected_serial is required"):
        build_esr_plan(doc)
