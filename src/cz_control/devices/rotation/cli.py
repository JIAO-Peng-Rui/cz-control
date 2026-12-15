"""Temporary operator interface for testing the Maxon rotation controller."""

from __future__ import annotations

import argparse
import shlex
import sys

from .errors import RotationError
from .model import describe_errors
from .serial_motor import RotationSerialSettings, SerialRotationMotor
from .simulated import SimulatedRotationMotor


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Test the Maxon DES rotation controller")
    parser.add_argument("--port", default="/dev/cu.usbserial-2140")
    parser.add_argument("--baud", type=int, default=38400)
    parser.add_argument("--timeout", type=float, default=0.2)
    parser.add_argument("--trials", type=int, default=4)
    parser.add_argument(
        "--max-speed",
        type=int,
        default=100,
        help="absolute software speed limit in rpm (default: 100)",
    )
    parser.add_argument("--simulate", action="store_true")
    parser.add_argument(
        "action",
        choices=("identify", "status", "velocity", "interactive"),
        nargs="?",
        default="interactive",
    )
    return parser


def main() -> None:
    args = build_parser().parse_args()
    motor = (
        SimulatedRotationMotor(max_abs_speed_rpm=args.max_speed)
        if args.simulate
        else SerialRotationMotor(
            RotationSerialSettings(
                port=args.port,
                baudrate=args.baud,
                timeout_seconds=args.timeout,
                trials=args.trials,
                max_abs_speed_rpm=args.max_speed,
            )
        )
    )
    try:
        if args.action == "identify":
            print(motor.identify())
        elif args.action == "status":
            _print_status(motor)
        elif args.action == "velocity":
            _print_velocity(motor)
        else:
            _interactive(motor, simulated=args.simulate, max_speed=args.max_speed)
    except (RotationError, OSError) as error:
        print(f"Rotation controller error: {error}", file=sys.stderr)
        raise SystemExit(1) from error
    finally:
        motor.close()


def _interactive(motor: object, *, simulated: bool, max_speed: int) -> None:
    from .interface import RotationMotor

    controller: RotationMotor = motor  # type: ignore[assignment]
    mode = "SIMULATOR" if simulated else "PHYSICAL DEVICE"
    print(f"Maxon DES rotation test interface — {mode}")
    print(f"Software speed limit: ±{max_speed} rpm")
    print("No movement is commanded on startup. Type 'help' for commands.")
    print(f"Controller: {controller.identify()}")
    _print_status(controller)

    try:
        while True:
            try:
                line = input("rotation> ").strip()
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
                elif command == "status":
                    _require_count(parts, 1)
                    _print_status(controller)
                elif command in {"velocity", "speed"}:
                    _require_count(parts, 1)
                    _print_velocity(controller)
                elif command == "run":
                    _require_count(parts, 2)
                    rpm = _rpm(parts[1])
                    if _confirm_motion(rpm):
                        # Establish a known zero setpoint before enabling.
                        controller.set_speed_rpm(0)
                        controller.enable()
                        controller.set_speed_rpm(rpm)
                        _print_velocity(controller)
                elif command == "ramp":
                    if len(parts) not in (2, 3, 4):
                        raise ValueError("usage: ramp RPM [STEP_RPM] [INTERVAL_SECONDS]")
                    rpm = _rpm(parts[1])
                    step = int(parts[2]) if len(parts) >= 3 else 1
                    interval = float(parts[3]) if len(parts) == 4 else 0.25
                    if _confirm_motion(rpm):
                        controller.enable()
                        ramp = getattr(controller, "ramp_to", None)
                        if ramp is None:
                            raise ValueError("ramping is unavailable for this controller")
                        ramp(rpm, step_rpm=step, interval_seconds=interval)
                        _print_velocity(controller)
                elif command in {"zero", "stop"}:
                    _require_count(parts, 1)
                    controller.set_speed_rpm(0)
                    _print_velocity(controller)
                elif command == "disable":
                    _require_count(parts, 1)
                    controller.safe_stop()
                    _print_status(controller)
                else:
                    print(f"Unknown command: {command!r}. Type 'help'.")
            except (RotationError, OSError, ValueError, TypeError) as error:
                print(f"Command failed: {error}")
    except KeyboardInterrupt:
        print("\nInterrupt received.")
    finally:
        print("Requesting zero speed and disabling controller...")
        try:
            controller.safe_stop()
        except (RotationError, OSError) as error:
            print(
                f"WARNING: automatic stop could not be confirmed: {error}. "
                "Use the physical stop/power control.",
                file=sys.stderr,
            )


def _print_help() -> None:
    print(
        """Commands:
  status                         show enable/error state and velocity
  velocity                       show actual and requested rpm
  run RPM                        zero, enable, then request signed integer RPM
  ramp RPM [STEP] [SECONDS]      increment the setpoint gradually
  zero                           request 0 rpm without disabling
  disable                        request 0 rpm and disable
  quit                           request 0 rpm, disable, and exit

Positive and negative RPM select opposite directions. Motion commands require
confirmation and must remain inside the configured software speed limit."""
    )


def _print_velocity(motor: object) -> None:
    reading = motor.read_velocity()  # type: ignore[attr-defined]
    print(
        f"Velocity: actual={reading.actual_rpm:+d} rpm, "
        f"requested={reading.requested_rpm:+d} rpm"
    )


def _print_status(motor: object) -> None:
    status = motor.read_status()  # type: ignore[attr-defined]
    error_word = motor.read_errors()  # type: ignore[attr-defined]
    labels = describe_errors(error_word)
    print(
        f"Status: software_enabled={status.software_enabled}, "
        f"power_stage_enabled={status.power_stage_enabled}, "
        f"error={'none' if not labels else ', '.join(labels)} "
        f"(status=0x{status.raw:04X}, errors=0x{error_word:04X})"
    )
    _print_velocity(motor)


def _confirm_motion(rpm: int) -> bool:
    answer = input(f"Command {rpm:+d} rpm on the physical shaft? Type YES to continue: ")
    if answer != "YES":
        print("Cancelled.")
        return False
    return True


def _rpm(text: str) -> int:
    value = int(text)
    if str(value) != text.strip().lstrip("+") and text.strip() not in {f"+{value}", str(value)}:
        raise ValueError("RPM must be an integer")
    return value


def _require_count(parts: list[str], count: int) -> None:
    if len(parts) != count:
        raise ValueError("wrong number of arguments")
