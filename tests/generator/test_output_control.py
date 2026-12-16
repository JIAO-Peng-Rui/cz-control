"""Output transitions use manual commands; faults never trigger reset/ON."""

from decimal import Decimal

import pytest

from cz_control.devices.generator import GeneratorSafetyError, GeneratorSerialSettings, SerialTruHeatGenerator
from cz_control.devices.generator.protocol import decode_frame, encode_frame
from cz_control.devices.generator import serial_generator as module


class GeneratorWire:
    def __init__(self):
        self.is_open = True
        self.incoming = bytearray()
        self.writes = []
        self.operating = self.switching = self.raw = self.fault = 0
        self.mode = 2
        self.remote = 3
        self.reject_on = self.fault_after_on = False
        self.drop_once = None
        self.extra_faults = 0

    def reset_input_buffer(self):
        self.incoming.clear()

    def reset_output_buffer(self): pass
    def flush(self): pass
    def close(self): self.is_open = False

    def write(self, data):
        self.writes.append(data)
        command = decode_frame(data)
        f, v = command.function, command.value
        if f == 0x4F:
            self.operating = v if not self.reject_on else 0
            if v and self.fault_after_on:
                self.fault = 50
        elif f == 0x50:
            self.switching = v
        elif f == 0x51 and v == 1:
            self.fault = 0
        if (f, v) == self.drop_once:
            self.drop_once = None
            return len(data)  # command executed, but acknowledgement was lost
        values = {0xCF:self.operating, 0xD0:self.switching, 0xC3:self.raw,
                  0xCD:self.mode, 0xE1:(0x4000 | self.remote << 8), 0xE2:0,
                  0xE3:int(bool(self.fault)) + self.extra_faults, 0xE4:519, 0xE5:self.fault}
        self.incoming.extend(encode_frame(f & 0x7F, values[f]) if f in values else encode_frame(0x06))
        return len(data)

    def read(self, size):
        data = bytes(self.incoming[:size])
        del self.incoming[:size]
        return data

    @property
    def output_writes(self):
        return [(frame.function, frame.value) for data in self.writes
                if (frame := decode_frame(data)).function < 0x80]


def connected(monkeypatch, **kwargs):
    wire = GeneratorWire()
    def open_serial(**_):
        wire.is_open = True
        return wire
    monkeypatch.setattr(module.serial, "Serial", open_serial)
    settings = dict(port="FAKE", timeout_seconds=.001, trials=2,
                    writes_enabled=True, output_changes_enabled=True, max_power_percent=Decimal(5))
    settings.update(kwargs)
    return SerialTruHeatGenerator(GeneratorSerialSettings(**settings)), wire


def test_enable_uses_block_low_high_release_and_confirms_readbacks(monkeypatch):
    driver, wire = connected(monkeypatch)
    driver.enable_output()
    assert wire.output_writes == [(0x50,0), (0x4F,0), (0x4F,1), (0x50,1)]
    assert wire.operating == wire.switching == 1
    assert any(data == encode_frame(0xD0) for data in wire.writes)


@pytest.mark.parametrize("field,value", [("raw",41), ("fault",50), ("mode",0), ("remote",1)])
def test_enable_rejects_nonzero_fault_wrong_mode_or_remote_without_writes(monkeypatch, field, value):
    driver, wire = connected(monkeypatch)
    setattr(wire, field, value)
    with pytest.raises(GeneratorSafetyError):
        driver.enable_output()
    assert wire.output_writes == []


def test_output_permission_defaults_to_disabled_without_opening_port(monkeypatch):
    driver, wire = connected(monkeypatch, output_changes_enabled=False)
    with pytest.raises(GeneratorSafetyError, match="disabled"):
        driver.enable_output()
    assert wire.writes == [] and not driver.is_connected


@pytest.mark.parametrize("failure", ["reject_on", "fault_after_on"])
def test_failed_enable_blocks_and_turns_off_without_releasing_or_resetting(monkeypatch, failure):
    driver, wire = connected(monkeypatch)
    setattr(wire, failure, True)
    with pytest.raises(GeneratorSafetyError):
        driver.enable_output()
    assert wire.operating == wire.switching == 0
    assert (0x50,1) not in wire.output_writes
    assert all(f != 0x51 for f, _ in wire.output_writes)


def test_lost_on_ack_does_not_repeat_on_and_attempts_off(monkeypatch):
    driver, wire = connected(monkeypatch)
    wire.drop_once = (0x4F,1)
    with pytest.raises(Exception, match="Timed out"):
        driver.enable_output()
    assert wire.output_writes.count((0x4F,1)) == 1
    assert wire.output_writes[-2:] == [(0x50,0), (0x4F,0)]
    assert wire.operating == wire.switching == 0


def test_off_still_attempted_if_block_ack_lost(monkeypatch):
    driver, wire = connected(monkeypatch)
    wire.operating = wire.switching = 1
    wire.drop_once = (0x50,0)
    with pytest.raises(GeneratorSafetyError, match="panel verification"):
        driver.disable_output()
    assert wire.output_writes == [(0x50,0), (0x4F,0)]
    assert wire.operating == wire.switching == 0


def test_reviewed_cooling_reset_sends_only_one_reset_and_checks_confirmation(monkeypatch):
    driver, wire = connected(monkeypatch)
    wire.fault = 50
    checks = []
    driver.reset_cooling_fault(before_write=lambda: checks.append(list(wire.output_writes)))
    assert checks == [[]] and wire.output_writes == [(0x51, 1)]
    assert wire.operating == wire.switching == wire.raw == wire.fault == 0


@pytest.mark.parametrize("field,value", [
    ("extra_faults", 1), ("fault", 0), ("fault", 49), ("raw", 1), ("operating", 1),
    ("switching", 1), ("remote", 1),
])
def test_cooling_reset_rechecks_hardware_before_write(monkeypatch, field, value):
    driver, wire = connected(monkeypatch)
    wire.fault = 50
    setattr(wire, field, value)
    with pytest.raises(GeneratorSafetyError):
        driver.reset_cooling_fault(before_write=lambda: pytest.fail("unexpected write attempt"))
    assert wire.output_writes == []


def test_cooling_reset_timeout_never_resends_and_permission_is_required(monkeypatch):
    driver, wire = connected(monkeypatch, writes_enabled=False)
    with pytest.raises(GeneratorSafetyError):
        driver.reset_cooling_fault(before_write=lambda: pytest.fail("unexpected write attempt"))
    assert not wire.writes
    driver, wire = connected(monkeypatch)
    wire.fault = 50
    wire.drop_once = (0x51, 1)
    with pytest.raises(Exception, match="Timed out"):
        driver.reset_cooling_fault(before_write=lambda: None)
    assert wire.output_writes == [(0x51, 1)]


def recovery_rig(monkeypatch):
    """Real driver and UDC runtime on an emulated link that answers level and status reads."""
    from cz_control.gui.udc_runtime import UdcGeneratorRuntime

    class Plant(GeneratorWire):
        water_ok = True

        def write(self, data):
            command = decode_frame(data)
            f, v = command.function, command.value
            if f == 0x43:
                self.raw = v
            elif f == 0x51 and v == 1 and not self.water_ok:
                # Low flow: the reset is acknowledged but the fault stays.
                self.writes.append(data)
                self.incoming.extend(encode_frame(0x06))
                return len(data)
            elif f in (0xE1, 0xE6, 0xE7, 0xE8):
                self.writes.append(data)
                on = self.operating and self.switching
                level = self.raw * 1000 // 4095 if on else 0
                status = 0x4000 | self.remote << 8 | (3 if on else 0)
                self.incoming.extend(encode_frame(f & 0x7F, status if f == 0xE1 else level))
                return len(data)
            return super().write(data)

    wire = Plant()
    wire.mode = 0
    def open_serial(**_):
        wire.is_open = True
        return wire
    monkeypatch.setattr(module.serial, "Serial", open_serial)
    driver = SerialTruHeatGenerator(GeneratorSerialSettings(
        port="FAKE", timeout_seconds=.001, trials=2, writes_enabled=True, mode_changes_enabled=True,
        output_changes_enabled=True, max_power_percent=Decimal(50), max_voltage_percent=Decimal(50)))
    clock = [0.0]
    runtime = UdcGeneratorRuntime(driver, maximum_power=50, maximum_voltage=50, monotonic=lambda: clock[0])
    runtime.enable_output()
    runtime.start_ramp(5, 3600)
    for clock[0] in range(1, 20):
        runtime.poll()
    assert wire.raw > 0 and wire.operating == wire.switching == 1
    return wire, runtime, clock


def test_automatic_51950_recovery_wire_sequence_through_the_real_driver(monkeypatch):
    """Worker-level recovery on an emulated link: OFF, zero, one reset, guarded ON."""
    wire, runtime, clock = recovery_rig(monkeypatch)
    before = wire.raw
    wire.fault, wire.operating, wire.switching = 50, 0, 0      # generator trips on 519/50
    wire.writes.clear()
    clock[0] = 20
    snapshot = runtime.poll()
    writes = wire.output_writes
    assert writes.count((0x51, 1)) == 1 and writes.count((0x4F, 1)) == 1 and writes.count((0x50, 1)) == 1
    reset, on, release = writes.index((0x51, 1)), writes.index((0x4F, 1)), writes.index((0x50, 1))
    assert (0x43, 0) in writes[:reset] and (0x4F, 0) in writes[:reset] and (0x50, 0) in writes[:reset]
    assert reset < on < release
    # The request stays zero until output is released, then returns in one write.
    assert [w for w in writes if w[0] == 0x43] == [(0x43, 0), (0x43, before)]
    assert writes.index((0x43, before)) > release and wire.raw == before
    assert snapshot.recovery_count == 1 and not snapshot.output_interlock and not snapshot.fault_number
    for clock[0] in range(21, 60):
        snapshot = runtime.poll()
    assert wire.raw > 0 and snapshot.ramp_target_percent == 5 and not snapshot.output_interlock
    assert wire.output_writes.count((0x51, 1)) == 1


def test_low_water_flow_gets_15_resets_and_never_an_on_command(monkeypatch):
    """Real driver, fault kept by the generator: 15 resets 2 s apart, output stays OFF."""
    wire, runtime, clock = recovery_rig(monkeypatch)
    wire.water_ok = False
    wire.fault, wire.operating, wire.switching = 50, 0, 0
    wire.writes.clear()
    for clock[0] in range(20, 90):
        snapshot = runtime.poll()
    writes = wire.output_writes
    assert writes.count((0x51, 1)) == 15
    assert (0x4F, 1) not in writes and (0x50, 1) not in writes
    assert all(f != 0x43 or v == 0 for f, v in writes)
    assert wire.operating == wire.switching == 0 and wire.raw == 0
    assert "Check the cooling water" in snapshot.output_interlock and snapshot.fault_number == 50
    wire.water_ok = True                                         # flow restored later: nothing is sent
    wire.writes.clear()
    for clock[0] in range(90, 120):
        runtime.poll()
    assert wire.output_writes == []


def test_operator_reset_sends_one_0x51_for_any_fault_and_never_switches_on(monkeypatch):
    driver, wire = connected(monkeypatch)
    wire.fault, wire.extra_faults = 12, 1                       # two pending, neither required to be 51950
    checks = []
    driver.reset_fault(before_write=lambda: checks.append(list(wire.output_writes)))
    assert checks == [[]] and wire.output_writes == [(0x51, 1)]
    assert wire.operating == wire.switching == 0 and wire.fault == 0


@pytest.mark.parametrize("state", ["output on", "switching on", "nonzero setpoint", "local control"])
def test_operator_reset_requires_rs232_and_output_off_at_zero(monkeypatch, state):
    driver, wire = connected(monkeypatch)
    wire.fault = 50
    if state == "output on": wire.operating = 1
    if state == "switching on": wire.switching = 1
    if state == "nonzero setpoint": wire.raw = 10
    if state == "local control": wire.remote = 0
    with pytest.raises(GeneratorSafetyError):
        driver.reset_fault(before_write=lambda: pytest.fail("unexpected write attempt"))
    assert wire.output_writes == [] and wire.fault == 50


def test_operator_reset_needs_unlocked_output_controls(monkeypatch):
    driver, wire = connected(monkeypatch, output_changes_enabled=False)
    wire.fault = 50
    with pytest.raises(GeneratorSafetyError):
        driver.reset_fault(before_write=lambda: pytest.fail("unexpected write attempt"))
    assert wire.writes == []
