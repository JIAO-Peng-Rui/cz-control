"""Guarded interactive diagnostic for the furnace translation axis."""

from __future__ import annotations

import argparse
from decimal import Decimal, InvalidOperation
import shlex
import sys
import time

from serial.tools import list_ports

from .controller import TranslationController, TranslationSafetySettings
from .errors import TranslationError
from .interface import TranslationAxis
from .limit_safety import GuardedTranslationAxis
from .model import MotionProfile, describe_error, quantize_position_mm
from .simulated import SimulatedTranslationController
from .transport import (
    SerialMCodeSettings,
    SerialMCodeTransport,
    TcpMCodeSettings,
    TcpMCodeTransport,
)


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Test the Lexium translation controller")
    endpoint = parser.add_mutually_exclusive_group()
    endpoint.add_argument("--host", help="direct MCode/TCP controller IP or hostname")
    endpoint.add_argument("--serial", dest="serial_port", help="RS-422/485 serial port")
    endpoint.add_argument("--simulate", action="store_true")
    parser.add_argument("--tcp-port", type=int, default=503)
    parser.add_argument("--baud", type=int, default=9600)
    parser.add_argument("--timeout", type=float, default=1.0)
    parser.add_argument("--min-position", type=_decimal_argument)
    parser.add_argument("--max-position", type=_decimal_argument)
    parser.add_argument(
        "--max-jog-seconds", type=_decimal_argument, default=Decimal("5")
    )
    parser.add_argument(
        "--position-speed",
        type=_decimal_argument,
        default=Decimal("100"),
        help="default absolute-move speed in mm/min (default: 100)",
    )
    parser.add_argument(
        "action", choices=("ports", "status", "interactive"), nargs="?", default="interactive"
    )
    return parser


def main() -> None:
    args = build_parser().parse_args()
    if args.action == "ports":
        _print_ports()
        return
    if args.max_jog_seconds <= 0:
        raise SystemExit("--max-jog-seconds must be positive")
    if args.position_speed <= 0 or args.position_speed > MotionProfile.SETUP.maximum_speed:
        raise SystemExit("--position-speed must be >0 and <=120 mm/min")
    axis = _build_axis(args)
    try:
        if args.action == "status":
            _print_status(axis)
        else:
            _interactive(axis, args=args)
    except (TranslationError, OSError) as error:
        print(f"Translation controller error: {error}", file=sys.stderr)
        raise SystemExit(1) from error
    finally:
        axis.close()


def _build_axis(args: argparse.Namespace) -> TranslationAxis:
    if args.simulate:
        return SimulatedTranslationController()
    if args.host:
        transport = TcpMCodeTransport(TcpMCodeSettings(args.host, args.tcp_port, args.timeout))
    elif args.serial_port:
        transport = SerialMCodeTransport(
            SerialMCodeSettings(args.serial_port, args.baud, args.timeout)
        )
    else:
        raise SystemExit(
            "Choose --host IP for direct Ethernet, --serial PORT for an RS-422/485 "
            "adapter, or --simulate. Run 'cz-translation ports' to list serial ports."
        )
    axis = TranslationController(
        transport,
        TranslationSafetySettings(args.min_position, args.max_position),
    )
    return GuardedTranslationAxis(axis, writes_enabled=args.action == "interactive")


def _interactive(axis: TranslationAxis, *, args: argparse.Namespace) -> None:
    print(
        "Lexium translation-axis test — "
        + ("SIMULATOR" if args.simulate else "PHYSICAL DEVICE")
    )
    print("Startup requests no motion or reference change; a detected limit may request a stop.")
    _print_status(axis)
    armed: MotionProfile | None = None
    try:
        while True:
            try:
                line = input("translation> ").strip()
            except EOFError:
                print()
                break
            if not line:
                continue
            try:
                parts = shlex.split(line)
                command = parts[0].lower()
                if command in {"quit", "exit", "q"}:
                    break
                if command == "help":
                    _print_help()
                elif command in {"status", "read"}:
                    _require(parts, 1)
                    _print_status(axis)
                elif command == "stop":
                    _require(parts, 1)
                    axis.stop()
                    armed = None
                    print("Stop requested; motion is disarmed.")
                elif command == "arm":
                    _require(parts, 2)
                    profile = MotionProfile(parts[1].lower())
                    phrase = f"ARM {profile.value.upper()}"
                    answer = input(f"Type {phrase} to enable {profile.value} test motion: ")
                    if answer == phrase:
                        axis.verify_configuration()
                        armed = profile
                        print(
                            f"Armed {profile.value}: maximum {profile.maximum_speed} "
                            f"{profile.unit}."
                        )
                    else:
                        print("Cancelled.")
                elif command == "jog":
                    if len(parts) != 4:
                        raise ValueError("usage: jog up|down SPEED SECONDS")
                    if armed is None:
                        raise ValueError("motion is disarmed; use 'arm growth' first")
                    direction = {"up": 1, "down": -1}.get(parts[1].lower())
                    if direction is None:
                        raise ValueError("direction must be up or down")
                    speed = _number(parts[2])
                    seconds = _number(parts[3])
                    if seconds <= 0 or seconds > args.max_jog_seconds:
                        raise ValueError(
                            f"jog duration must be >0 and <= {args.max_jog_seconds} seconds"
                        )
                    answer = input(
                        f"Jog {parts[1].lower()} at {speed} {armed.unit} for "
                        f"{seconds} s? Type MOVE: "
                    )
                    if answer != "MOVE":
                        print("Cancelled.")
                        continue
                    try:
                        reading = axis.start_velocity(direction * speed, profile=armed)
                        print(
                            f"Moving at {reading.microsteps_per_second:+d} microsteps/s; "
                            "press Ctrl+C for an early stop."
                        )
                        time.sleep(float(seconds))
                    finally:
                        axis.stop()
                    armed = None
                    print("Bounded jog complete; stopped and disarmed.")
                    _print_status(axis)
                elif command == "move":
                    if len(parts) not in (2, 3):
                        raise ValueError("usage: move TARGET_MM [SPEED_MM_PER_MIN]")
                    if armed is not MotionProfile.SETUP:
                        raise ValueError("absolute moves require 'arm setup'")
                    if args.min_position is None or args.max_position is None:
                        raise ValueError(
                            "restart with --min-position and --max-position before "
                            "using absolute moves"
                        )
                    target = _number(parts[1])
                    speed = _number(parts[2]) if len(parts) == 3 else args.position_speed
                    position_command = quantize_position_mm(target)
                    speed_command = MotionProfile.SETUP.quantize_speed(speed)
                    if not args.min_position <= position_command.actual_mm <= args.max_position:
                        raise ValueError(
                            f"quantized target {position_command.actual_mm} mm is outside "
                            f"[{args.min_position}, {args.max_position}] mm"
                        )
                    current = axis.read_position()
                    print(
                        "Requested target: "
                        f"{position_command.requested_mm} mm; controller target: "
                        f"{position_command.microsteps:+d} microsteps = "
                        f"{position_command.actual_mm} mm; rounding error: "
                        f"{position_command.error_mm:+.12f} mm"
                    )
                    print(
                        f"Requested speed: {speed_command.requested} {speed_command.unit}; "
                        f"controller speed: {speed_command.microsteps_per_second} "
                        f"microsteps/s = {speed_command.actual} {speed_command.unit}; "
                        f"rounding error: {speed_command.error:+.12f} {speed_command.unit}"
                    )
                    answer = input(
                        f"Move from {current.mm} mm to {position_command.actual_mm} mm? "
                        "Type MOVE TO POSITION: "
                    )
                    if answer != "MOVE TO POSITION":
                        print("Cancelled.")
                        continue
                    axis.verify_configuration()
                    axis.move_to_mm(
                        position_command.actual_mm,
                        speed_command.actual,
                        profile=MotionProfile.SETUP,
                    )
                    armed = None
                    print("Absolute move accepted; disarmed. Use 'status' to monitor it.")
                elif command == "reference":
                    if len(parts) not in (1, 2):
                        raise ValueError("usage: reference [MM]")
                    value = _number(parts[1]) if len(parts) == 2 else Decimal(0)
                    answer = input(
                        f"Set the current physical position counter to {value} mm? "
                        "Type SET REFERENCE: "
                    )
                    if answer == "SET REFERENCE":
                        axis.set_reference_mm(value)
                        print("Reference updated.")
                        _print_status(axis)
                    else:
                        print("Cancelled.")
                else:
                    print(f"Unknown command {command!r}; type 'help'.")
            except (TranslationError, ValueError, InvalidOperation) as error:
                print(f"Command failed: {error}")
    except KeyboardInterrupt:
        print("\nInterrupt received.")
    finally:
        print("Requesting translation stop...")
        try:
            axis.stop()
        except (TranslationError, OSError) as error:
            print(
                f"WARNING: stop could not be confirmed: {error}. Use the physical stop.",
                file=sys.stderr,
            )


def _print_status(axis: TranslationAxis) -> None:
    configuration = axis.read_configuration()
    position = axis.read_position()
    velocity = axis.read_velocity()
    error = axis.read_error()
    print(
        f"Configuration: MS={configuration.microstep_resolution} "
        f"({configuration.microsteps_per_revolution:,} microsteps/rev), "
        f"encoder={'enabled' if configuration.encoder_enabled else 'disabled'}"
    )
    print(
        f"Position: {position.mm:+.6f} mm ({position.microsteps:+d} microsteps); "
        f"velocity: {velocity.mm_per_min:+.6f} mm/min "
        f"({velocity.microsteps_per_second:+d} microsteps/s)"
    )
    print(f"Controller error: {error} — {describe_error(error)}")
    if isinstance(axis, GuardedTranslationAxis):
        status = axis.status
        print(f"Hardware limits: {'VERIFIED' if status.ready else 'LOCKED'} — {status.reason}")
        if status.upper or status.lower:
            print("Blocked direction: " + ("Up and Down" if status.upper and status.lower else "Up" if status.upper else "Down"))
        if not status.ready:
            print("Review settings/faults using CZ Control → Tools → Translation safety setup.")


def _print_help() -> None:
    print(
        """Commands:
  status                         read configuration, position, velocity, and error
  arm growth                     arm slow motion, maximum 1 mm/hour
  arm setup                      arm setup motion, maximum 120 mm/minute
  jog up|down SPEED SECONDS      perform a bounded jog, then automatically stop
  move TARGET_MM [SPEED]         move to a position at SPEED mm/min (default 100)
  stop                           stop immediately and disarm
  reference [MM]                 assign the current position counter (default 0 mm)
  quit                           stop and close the connection

Every motion requires arming and a second typed confirmation. Absolute moves
also require --min-position and --max-position at startup. Arming is consumed
after one motion. Positive position is up; negative position is down."""
    )


def _print_ports() -> None:
    ports = list(list_ports.comports())
    if not ports:
        print("No serial ports found.")
        return
    for port in ports:
        print(f"{port.device}: {port.description} [{port.hwid}]")


def _number(text: str) -> Decimal:
    return Decimal(text)


def _decimal_argument(text: str) -> Decimal:
    try:
        return Decimal(text)
    except InvalidOperation as error:
        raise argparse.ArgumentTypeError(
            f"{text!r} is not a number; enter a value such as -1, 0.5, or 100"
        ) from error


def _require(parts: list[str], count: int) -> None:
    if len(parts) != count:
        raise ValueError("wrong number of arguments")
