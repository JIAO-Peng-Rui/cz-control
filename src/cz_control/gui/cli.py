"""Command-line launcher for the integrated desktop dashboard."""

from __future__ import annotations

import argparse
import math
import sys
from dataclasses import asdict
from decimal import Decimal, InvalidOperation
from pathlib import Path
from queue import Queue

from cz_control.devices.balance import SerialBalance, SerialSettings, SimulatedBalance
from cz_control.growth_estimation import GrowthSamplingSettings, PLANNED_GROWTH_SAMPLING
from .udc_runtime import UdcGeneratorRuntime
from cz_control.devices.generator import RegulationMode
from cz_control.devices.generator import (
    GeneratorSerialSettings,
    SerialTruHeatGenerator,
    SimulatedTruHeatGenerator,
)
from cz_control.devices.rotation import (
    RotationSerialSettings,
    SerialRotationMotor,
    SimulatedRotationMotor,
)
from cz_control.devices.translation import (
    SimulatedTranslationController,
    TcpMCodeSettings,
    TcpMCodeTransport,
    TranslationController,
    TranslationSafetySettings,
)
from cz_control.devices.translation.limit_safety import GuardedTranslationAxis

from .app import ConnectionSettings
from .apple_shell import AppleControlDashboard as ControlDashboard
from .runtime import (
    DeviceEvent,
    DeviceWorker,
    GeneratorRuntime,
    poll_balance,
    poll_rotation,
    poll_translation,
)
from .settings import load_connection_addresses, load_translation_limits
from .step_insertion import TranslationRuntime
from .backend import SessionBackend, default_recording_directory


def _decimal(value: str) -> Decimal:
    try:
        return Decimal(value)
    except InvalidOperation as error:
        raise argparse.ArgumentTypeError(f"{value!r} is not a number") from error


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(
        description="Integrated CZ furnace monitoring and control dashboard"
    )
    parser.add_argument(
        "--physical",
        action="store_true",
        help="connect to configured instruments instead of using simulators",
    )
    parser.add_argument(
        "--allow-controls",
        action="store_true",
        help="unlock physical commands; the default physical mode is monitor-only",
    )
    parser.add_argument("--generator-port", help="TRUMPF generator serial port")
    parser.add_argument("--balance-port", help="Mettler balance serial port")
    parser.add_argument("--rotation-port", help="Maxon rotation serial port")
    parser.add_argument(
        "--translation-host",
        default=None,
        help="Lexium Ethernet address (default: last confirmed address, otherwise 192.168.33.1)",
    )
    parser.add_argument("--translation-port", type=int, default=None)
    parser.add_argument(
        "--max-power",
        type=_decimal,
        default=Decimal("5"),
        help="hard GUI/driver power ceiling in percent (default: 5)",
    )
    parser.add_argument("--max-voltage", type=_decimal, default=Decimal("5"), help="UDC voltage ceiling (%%)")
    parser.add_argument("--load-warning", type=_decimal, default=Decimal("30"), help="Sustained I/U change from reference (%%)")
    parser.add_argument("--setpoint-scale", type=int, default=4095)
    parser.add_argument("--poll-interval", type=float, default=1.0)
    parser.add_argument("--balance-interval", type=float, default=PLANNED_GROWTH_SAMPLING.sample_period_seconds,
                        help="balance acquisition interval in seconds (default: 0.5, planned 2 readings/s)")
    parser.add_argument("--max-rotation-rpm", type=int, default=100)
    parser.add_argument("--recording-dir",type=Path,help="local directory for per-session SQLite recordings")
    return parser


def main() -> None:
    args = build_parser().parse_args()
    if not Decimal("0") < args.max_power <= Decimal("100"):
        raise SystemExit("--max-power must be greater than 0 and at most 100")
    if not args.max_voltage.is_finite() or not 0 < args.max_voltage <= 100:
        raise SystemExit("--max-voltage must be greater than 0 and at most 100")
    if not args.load_warning.is_finite() or not 5 <= args.load_warning <= 200:
        raise SystemExit("--load-warning must be between 5 and 200 percent")
    if not all(math.isfinite(value) and value>0 for value in (args.poll_interval,args.balance_interval)):
        raise SystemExit("polling intervals must be finite and positive")
    try:growth_sampling=GrowthSamplingSettings(sample_period_seconds=args.balance_interval)
    except ValueError as error:raise SystemExit(str(error)) from error
    try:
        minimum_position, maximum_position = load_translation_limits()
    except ValueError as error:
        raise SystemExit(str(error)) from error

    try:
        remembered = load_connection_addresses()
    except ValueError as error:
        print(f"{error}; saved addresses will be ignored.", file=sys.stderr)
        remembered = {}
    initial_settings = ConnectionSettings(
        generator_port=args.generator_port if args.generator_port is not None else remembered.get("generator_port", ""),
        balance_port=args.balance_port if args.balance_port is not None else remembered.get("balance_port", ""),
        rotation_port=args.rotation_port if args.rotation_port is not None else remembered.get("rotation_port", ""),
        translation_host=args.translation_host if args.translation_host is not None else remembered.get("translation_host", "192.168.33.1"),
        translation_port=args.translation_port if args.translation_port is not None else remembered.get("translation_port", 503),
        minimum_position=minimum_position,
        maximum_position=maximum_position,
        maximum_power=args.max_power,
        maximum_voltage=args.max_voltage,
        load_warning_percent=args.load_warning,
        allow_controls=args.allow_controls,
    )
    def event_factory(simulation,settings):
        return SessionBackend(args.recording_dir or default_recording_directory(),simulation=simulation,temporary=simulation,
            growth_sampling=growth_sampling,
            metadata={"connection":asdict(settings),"poll_interval":args.poll_interval,
                      "balance_interval":args.balance_interval,"setpoint_scale":args.setpoint_scale})
    events = Queue(maxsize=512) if args.physical else event_factory(True,initial_settings)
    if isinstance(events,SessionBackend):events.start()

    def build_session(
        simulation: bool,
        settings: ConnectionSettings,
        session_events: Queue[DeviceEvent],
    ) -> tuple[dict[str, DeviceWorker[object]], set[str]]:
        return _build_workers(
            simulation,
            settings,
            session_events,
            poll_interval=args.poll_interval,
            balance_interval=args.balance_interval,
            setpoint_scale=args.setpoint_scale,
            max_rotation_rpm=args.max_rotation_rpm,
        )

    # Physical startup resolves remembered endpoints in the GUI's background
    # session-switch worker, before any monitoring worker opens a device.
    workers, writable = ({}, set()) if args.physical else build_session(True, initial_settings, events)
    app = ControlDashboard(
        workers,
        events,
        simulation=not args.physical,
        controls_enabled=args.allow_controls or not args.physical,
        writable_devices=writable,
        maximum_power_percent=args.max_power,
        session_builder=build_session,
        connection_settings=initial_settings,
        initial_physical=args.physical,
        event_factory=event_factory,
    )
    try:app.mainloop()
    finally:
        final_events=getattr(app,"events",events)
        if isinstance(final_events,SessionBackend):final_events.close()
        if final_events is not events and isinstance(events,SessionBackend):events.close()


def _build_workers(
    simulation: bool,
    settings: ConnectionSettings,
    events: Queue[DeviceEvent],
    *,
    poll_interval: float,
    balance_interval: float,
    setpoint_scale: int,
    max_rotation_rpm: int,
) -> tuple[dict[str, DeviceWorker[object]], set[str]]:
    workers: dict[str, DeviceWorker[object]] = {}
    writable: set[str] = set()
    if simulation:
        generator = UdcGeneratorRuntime(
            SimulatedTruHeatGenerator(max_power_percent=settings.maximum_power, regulation_mode=RegulationMode.UDC),
            maximum_power=settings.maximum_power, maximum_voltage=settings.maximum_voltage,
            load_warning_percent=settings.load_warning_percent,
        )
        workers["generator"] = DeviceWorker(
            "generator", generator, lambda runtime: runtime.poll(), events,
            interval_seconds=poll_interval,
            shutdown=lambda runtime: runtime.shutdown(),
        )
        workers["balance"] = DeviceWorker(
            "balance", SimulatedBalance("245.000"), poll_balance, events,
            interval_seconds=balance_interval,
        )
        initial_translation = Decimal(0)
        if settings.minimum_position is not None and settings.maximum_position is not None:
            initial_translation = max(settings.minimum_position, min(settings.maximum_position, initial_translation))
        workers["translation"] = DeviceWorker(
            "translation", TranslationRuntime(
                SimulatedTranslationController(initial_position_mm=initial_translation),
                settings.minimum_position, settings.maximum_position,
                feedback_timeout=max(5, poll_interval * 3),
            ), poll_translation, events,
            interval_seconds=poll_interval,
            shutdown=lambda axis: axis.stop(),
        )
        workers["rotation"] = DeviceWorker(
            "rotation", SimulatedRotationMotor(max_abs_speed_rpm=max_rotation_rpm),
            poll_rotation, events, interval_seconds=poll_interval,
            shutdown=lambda motor: motor.safe_stop(),
        )
        writable.update(workers)
    else:
        if settings.generator_port:
            generator_device = SerialTruHeatGenerator(
                GeneratorSerialSettings(
                    port=settings.generator_port,
                    setpoint_scale=setpoint_scale,
                    writes_enabled=settings.allow_controls,
                    mode_changes_enabled=settings.allow_controls,
                    max_voltage_percent=settings.maximum_voltage,
                    output_changes_enabled=settings.allow_controls,
                    max_power_percent=settings.maximum_power,
                )
            )
            workers["generator"] = DeviceWorker(
                "generator", UdcGeneratorRuntime(generator_device,
                    maximum_power=settings.maximum_power,maximum_voltage=settings.maximum_voltage,
                    load_warning_percent=settings.load_warning_percent,
                    recording_health=lambda:getattr(getattr(events,"recorder",None),"status",None).fault if hasattr(events,"recorder") else ""),
                lambda runtime: runtime.poll(), events,
                interval_seconds=poll_interval,
                shutdown=lambda runtime: runtime.shutdown(),
            )
            if settings.allow_controls:
                writable.add("generator")
        if settings.balance_port:
            workers["balance"] = DeviceWorker(
                "balance", SerialBalance(SerialSettings(port=settings.balance_port)),
                poll_balance, events, interval_seconds=balance_interval,
            )
            if settings.allow_controls:
                writable.add("balance")
        if settings.rotation_port:
            workers["rotation"] = DeviceWorker(
                "rotation",
                SerialRotationMotor(
                    RotationSerialSettings(
                        port=settings.rotation_port,
                        max_abs_speed_rpm=max_rotation_rpm,
                    )
                ),
                poll_rotation, events, interval_seconds=poll_interval,
                shutdown=(
                    (lambda motor: motor.safe_stop())
                    if settings.allow_controls else None
                ),
            )
            if settings.allow_controls:
                writable.add("rotation")
        if settings.translation_host:
            axis = TranslationController(
                TcpMCodeTransport(
                    TcpMCodeSettings(
                        settings.translation_host,
                        settings.translation_port,
                        poll_interval,
                    )
                ),
                TranslationSafetySettings(
                    settings.minimum_position,
                    settings.maximum_position,
                    allow_unbounded_positioning=settings.allow_controls,
                ),
            )
            workers["translation"] = DeviceWorker(
                "translation", TranslationRuntime(
                    GuardedTranslationAxis(axis, writes_enabled=settings.allow_controls),
                    settings.minimum_position, settings.maximum_position,
                    feedback_timeout=max(5, poll_interval * 3),
                ), poll_translation, events,
                interval_seconds=poll_interval,
                shutdown=(
                    (lambda controller: controller.stop())
                    if settings.allow_controls
                    else None
                ),
            )
            if settings.allow_controls:
                writable.add("translation")
    return workers, writable


if __name__ == "__main__":
    main()
