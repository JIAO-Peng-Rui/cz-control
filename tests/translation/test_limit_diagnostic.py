"""Protocol safety checks for the standalone limit diagnostic, without hardware."""

from importlib.util import module_from_spec, spec_from_file_location
from io import StringIO
from pathlib import Path
import sys

import pytest


spec = spec_from_file_location(
    "read_translation_limits", Path(__file__).resolve().parents[2] / "read_translation_limits.py"
)
diagnostic = module_from_spec(spec)
sys.modules[spec.name] = diagnostic
spec.loader.exec_module(diagnostic)


class FakeTransport:
    def __init__(self, **overrides):
        self.responses = {
            "PR PN": "LMDCE423", "PR VR": "LMDCM 5.017, Hw: 2.8",
            "PR EF": "1", "PR MS": "256", "PR EE": "0", "PR AS": "0",
            "PR LM": "1", "PR P": "512000", "PR V": "0",
            "PR VI": "70", "PR VM": "1000", "PR D": "2000",
            "PR IS,2": "IS = 2, 2, 1", "PR IS,3": "IS = 3, 3, 0",
            "PR IS,4": "IS = 4, 0, 1", "PR I2": "0", "PR I3": "1",
            "PR I4": "0", "PR D2": "10", "PR D3": "10", "PR D4": "0",
        }
        self.responses.update(overrides)
        self.transactions = []

    def transact(self, commands, query):
        self.transactions.append((commands, query))
        return self.responses[query]


def test_snapshot_preserves_error_evidence_and_never_sends_write_commands():
    transport = FakeTransport()
    output = StringIO()
    setups, states = diagnostic.LimitReader(transport, output).snapshot()
    assert all(commands == () for commands, _ in transport.transactions)
    assert all(query.startswith("PR ") for _, query in transport.transactions)
    assert not {"PR ER", "PR AL", "PR I1"} & {q for _, q in transport.transactions}
    assert transport.transactions[2] == ((), "PR EF")
    assert setups[2].function == 2 and setups[3].active == 0
    assert states == {2: 0, 3: 1, 4: 0}
    assert "EF was set" in output.getvalue()
    assert "Position: -1.000000 mm" in output.getvalue()


@pytest.mark.parametrize("command", ["SL 0", "IS=2,2,1", "PR ER", "PR AL", "PR P\rMA 1"])
def test_non_allowlisted_commands_are_rejected_before_transport(command):
    transport = FakeTransport()
    with pytest.raises(ValueError):
        diagnostic.LimitReader(transport, StringIO()).query(command)
    assert not transport.transactions


def test_wrong_device_is_rejected_before_querying_configuration():
    transport = FakeTransport(**{"PR PN": "balance"})
    with pytest.raises(ValueError, match="identify"):
        diagnostic.LimitReader(transport, StringIO()).snapshot()
    assert transport.transactions == [((), "PR PN")]


def test_old_firmware_is_rejected_before_unsupported_input_queries():
    transport = FakeTransport(**{"PR VR": "LMDCM 5.013, Hw: 2.8"})
    with pytest.raises(ValueError, match="firmware"):
        diagnostic.LimitReader(transport, StringIO()).snapshot()
    assert len(transport.transactions) == 2


def test_mismatched_input_reply_is_not_treated_as_configuration():
    transport = FakeTransport(**{"PR IS,2": "IS=3,2,1"})
    with pytest.raises(ValueError, match="no guessing"):
        diagnostic.LimitReader(transport, StringIO()).snapshot()
    assert transport.transactions[-1] == ((), "PR IS,2")


def test_missing_limit_assignment_and_torque_mode_are_reported():
    transport = FakeTransport(**{"PR IS,2": "IS=2,0,1", "PR AS": "3"})
    output = StringIO()
    diagnostic.LimitReader(transport, output).snapshot()
    assert "expected one native + limit" in output.getvalue()
    assert "AS=3 is torque mode" in output.getvalue()


def test_switch_state_changes_can_be_observed_without_any_motor_command():
    transport = FakeTransport()
    reader = diagnostic.LimitReader(transport, StringIO())
    initial = reader.read_inputs()
    transport.responses["PR I2"] = "1"
    pressed = reader.read_inputs()
    assert initial[2] == 0 and pressed[2] == 1
    assert {q for _, q in transport.transactions} == {"PR I2", "PR I3", "PR I4"}
