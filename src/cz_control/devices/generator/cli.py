"""Guarded diagnostic interface for a TRUMPF TruHeat MF generator."""

from __future__ import annotations

import argparse
from decimal import Decimal
import sys

from .errors import GeneratorError
from .model import OperatingState, RegulationMode
from .ramp import RampProgress, ramp_power_setpoint
from .serial_generator import (
    GeneratorSerialSettings,
    SerialTruHeatGenerator,
    discover_generator_ports,
)
from .simulated import SimulatedTruHeatGenerator
from .protocol import (
    READ_ACTUAL_POWER,
    READ_OPERATING_STATE,
    READ_REGULATION_MODE,
    READ_SETPOINT,
    READ_STATUS_1,
    READ_STATUS_2,
    encode_frame,
    response_function,
    xor_checksum,
)


def _decimal(text: str) -> Decimal:
    try:
        return Decimal(text)
    except Exception as error:
        raise argparse.ArgumentTypeError(f"invalid decimal value: {text!r}") from error


def _regulation_mode(text: str) -> RegulationMode:
    try:
        return RegulationMode[text.upper()]
    except KeyError as error:
        raise argparse.ArgumentTypeError(
            "regulation mode must be UDC, IDC, or PDC"
        ) from error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Diagnose and safely configure a TRUMPF TruHeat MF generator"
    )
    parser.add_argument("--port", help="serial port; omit to perform read-only discovery")
    parser.add_argument("--timeout", type=float, default=0.5)
    parser.add_argument("--trials", type=int, default=3)
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument(
        "--setpoint-scale",
        type=int,
        choices=(1000, 4095, 10000),
        default=4095,
        help="front-panel RS-232 setpoint range (default: 4095)",
    )

    actions = parser.add_subparsers(dest="action", required=True)
    actions.add_parser("discover", help="find ports answering a read-only generator query")
    actions.add_parser("probe", help="print raw replies to documented read-only queries")
    actions.add_parser("status", help="read mode, setpoint, actual power, status, and faults")

    set_mode = actions.add_parser(
        "set-mode",
        help="change regulation mode only while OFF with zero nominal setpoint",
    )
    set_mode.add_argument("mode", type=_regulation_mode, metavar="{UDC,IDC,PDC}")

    ramp = actions.add_parser("ramp", help="ramp the stored PDC setpoint")
    ramp.add_argument("target", type=_decimal, help="target power percentage")
    ramp.add_argument("slope", type=_decimal, help="positive percentage points per hour")
    ramp.add_argument(
        "--interval",
        type=float,
        default=5.0,
        help="update interval in seconds (default: 5)",
    )
    ramp.add_argument(
        "--max-power",
        type=_decimal,
        required=True,
        help="explicit software maximum in percent",
    )
    return parser


def main() -> None:
    args = build_parser().parse_args()
    if args.action == "discover":
        _discover()
        return

    port = "SIMULATED" if args.simulate else _resolve_port(args.port, args.timeout)
    writes_enabled = args.action == "ramp"
    mode_changes_enabled = args.action == "set-mode"
    maximum = args.max_power if writes_enabled else None
    generator = (
        SimulatedTruHeatGenerator(
            setpoint_scale=args.setpoint_scale,
            max_power_percent=maximum if maximum is not None else 100,
        )
        if args.simulate
        else SerialTruHeatGenerator(
            GeneratorSerialSettings(
                port=port,
                timeout_seconds=args.timeout,
                trials=args.trials,
                setpoint_scale=args.setpoint_scale,
                writes_enabled=writes_enabled,
                mode_changes_enabled=mode_changes_enabled,
                max_power_percent=maximum,
            )
        )
    )

    try:
        if args.action == "probe":
            if args.simulate:
                raise ValueError("raw probing requires a physical serial port")
            _probe(generator)
        elif args.action == "status":
            _print_status(generator, port)
        elif args.action == "set-mode":
            _run_set_mode(
                generator,
                port=port,
                requested=args.mode,
                simulated=args.simulate,
            )
        else:
            _run_ramp(
                generator,
                port=port,
                target=args.target,
                slope=args.slope,
                interval=args.interval,
                maximum=args.max_power,
                simulated=args.simulate,
            )
    except (GeneratorError, OSError, ValueError) as error:
        print(f"Generator error: {error}", file=sys.stderr)
        raise SystemExit(1) from error
    finally:
        generator.close()


def _discover() -> None:
    matches = discover_generator_ports()
    if not matches:
        print("No generator response found.")
        raise SystemExit(1)
    for port in matches:
        print(port)


def _resolve_port(port: str | None, timeout: float) -> str:
    if port is not None:
        return port
    matches = discover_generator_ports(timeout_seconds=timeout)
    if len(matches) == 1:
        print(f"Automatically identified generator on {matches[0]}")
        return matches[0]
    if not matches:
        raise ValueError("No generator found; specify --port after checking the connection")
    raise ValueError(
        "More than one generator-like port found; specify --port explicitly: "
        + ", ".join(matches)
    )


def _probe(generator: object) -> None:
    queries = (
        ("nominal setpoint", READ_SETPOINT),
        ("regulation mode", READ_REGULATION_MODE),
        ("operating state", READ_OPERATING_STATE),
        ("status 1", READ_STATUS_1),
        ("status 2", READ_STATUS_2),
        ("actual PDC", READ_ACTUAL_POWER),
    )
    print("Read-only raw generator probe; no state-changing command will be sent.")
    for label, function in queries:
        request = encode_frame(function)
        try:
            response = generator.read_raw_response(function)  # type: ignore[attr-defined]
        except GeneratorError as error:
            print(
                f"{label:18} request={request.hex(' ').upper()}  ERROR: {error}"
            )
            generator.close()  # type: ignore[attr-defined]
            continue

        expected_function = response_function(function)
        checksum_ok = len(response) == 5 and response[-1] == xor_checksum(response[:4])
        function_ok = len(response) == 5 and response[1] == expected_function
        print(
            f"{label:18} request={request.hex(' ').upper()}  "
            f"reply={response.hex(' ').upper()}  "
            f"checksum={'OK' if checksum_ok else 'BAD'}  "
            f"function={'OK' if function_ok else 'BAD'}"
        )
        # Reopen for every query so one unusual reply cannot misalign the next.
        generator.close()  # type: ignore[attr-defined]


def _print_status(generator: object, port: str) -> None:
    mode = generator.read_regulation_mode()  # type: ignore[attr-defined]
    operating_state = generator.read_operating_state()  # type: ignore[attr-defined]
    setpoint = generator.read_power_setpoint_percent()  # type: ignore[attr-defined]
    actual = generator.read_actual_power_percent()  # type: ignore[attr-defined]
    status = generator.read_status()  # type: ignore[attr-defined]
    faults = generator.read_fault_summary()  # type: ignore[attr-defined]
    remote = status.remote_control_mode
    remote_label = remote.name if remote is not None else f"UNKNOWN({status.remote_control_code})"
    active = status.active_regulator_mode
    if operating_state is OperatingState.OFF:
        active_label = "N/A (generator OFF)"
    else:
        active_label = (
            active.name if active is not None else f"OTHER({status.active_regulator_code})"
        )
    print(f"Port: {port}")
    print(f"Selected regulation mode: {mode.name}")
    print(f"Active/intervening regulator: {active_label}")
    print(f"Operating state: {operating_state.name}")
    print(
        f"Nominal setpoint ({mode.name}): {setpoint.percent:.6f}% "
        f"(raw {setpoint.raw})"
    )
    print(f"Actual power: {actual.percent:.1f}% (raw {actual.raw})")
    print(
        f"Status: remote={remote_label}, ready={status.circuit_ready}, "
        f"switching_on={status.switching_on}, contactor_on={status.contactor_on}, "
        f"limit_or_energy_alarm={status.has_limit_or_energy_alarm}"
    )
    print(
        f"Faults: count={faults.count}, function={faults.function_number}, "
        f"number={faults.fault_number}"
    )


def _run_set_mode(
    generator: object,
    *,
    port: str,
    requested: RegulationMode,
    simulated: bool,
) -> None:
    current = generator.read_regulation_mode()  # type: ignore[attr-defined]
    operating_state = generator.read_operating_state()  # type: ignore[attr-defined]
    status = generator.read_status()  # type: ignore[attr-defined]
    nominal = generator.read_power_setpoint_percent()  # type: ignore[attr-defined]

    print(f"Device: {port}")
    print(f"Current regulation mode: {current.name}")
    print(f"Requested regulation mode: {requested.name}")
    print(f"Operating state: {operating_state.name} (must be OFF)")
    print(f"Nominal setpoint: {nominal.percent:.6f}% (raw {nominal.raw}; must be 0)")
    print(
        f"Output state: switching_on={status.switching_on}, "
        f"contactor_on={status.contactor_on} (both must be False)"
    )
    print("This command does not turn the generator on or release switching.")

    if current is requested:
        print("No change needed; the requested mode is already selected.")
        return

    phrase = f"CHANGE MODE TO {requested.name}"
    if not simulated:
        answer = input(f"Type exactly {phrase!r} to continue: ")
        if answer != phrase:
            print("Cancelled; regulation mode was not changed.")
            return

    confirmed = generator.set_regulation_mode(requested)  # type: ignore[attr-defined]
    print(f"Mode change complete. Readback confirms: {confirmed.name}")


def _run_ramp(
    generator: object,
    *,
    port: str,
    target: Decimal,
    slope: Decimal,
    interval: float,
    maximum: Decimal,
    simulated: bool,
) -> None:
    if slope <= 0:
        raise ValueError("slope must be positive")
    if interval <= 0:
        raise ValueError("interval must be positive")
    current = generator.read_power_setpoint_percent()  # type: ignore[attr-defined]
    quantized_target = generator.validate_power_setpoint_percent(target)  # type: ignore[attr-defined]
    mode = generator.read_regulation_mode()  # type: ignore[attr-defined]
    status = generator.read_status()  # type: ignore[attr-defined]
    duration_hours = abs(quantized_target - current.percent) / slope

    print(f"Device: {port}")
    print(f"Regulation mode: {mode.name} (must be PDC)")
    print(f"Current confirmed setpoint: {current.percent:.6f}%")
    print(f"Requested target: {target}%")
    print(f"Quantized target: {quantized_target:.6f}%")
    print(f"Slope: {slope} percentage points/hour")
    print(f"Estimated duration: {duration_hours * Decimal('60'):.3f} minutes")
    print(f"Configured software maximum: {maximum}%")
    print(
        f"Output state: switching_on={status.switching_on}, "
        f"contactor_on={status.contactor_on}"
    )
    print("This program changes only the stored setpoint; it cannot enable output.")

    phrase = f"RAMP TO {target}%"
    if not simulated:
        answer = input(f"Type exactly {phrase!r} to continue: ")
        if answer != phrase:
            print("Cancelled; no setpoint was changed.")
            return

    last_printed_raw: int | None = None

    def show(progress: RampProgress) -> None:
        nonlocal last_printed_raw
        if progress.reading.raw != last_printed_raw or progress.complete:
            print(
                f"{progress.elapsed_seconds:9.1f}s  "
                f"confirmed={progress.reading.percent:.6f}%  "
                f"raw={progress.reading.raw}"
            )
            last_printed_raw = progress.reading.raw

    try:
        final = ramp_power_setpoint(
            generator,  # type: ignore[arg-type]
            quantized_target,
            slope,
            update_interval_seconds=interval,
            on_progress=show,
        )
    except KeyboardInterrupt:
        current = generator.read_power_setpoint_percent()  # type: ignore[attr-defined]
        print(
            "\nRamp interrupted. No further updates will be sent; "
            f"last confirmed setpoint is {current.percent:.6f}%."
        )
        return
    print(f"Ramp complete. Confirmed setpoint: {final.percent:.6f}%")
