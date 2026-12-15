"""Command-line diagnostic for the physical balance."""

from __future__ import annotations

import argparse
import time

from .serial_balance import SerialBalance, SerialSettings


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description="Test an MT-SICS balance")
    parser.add_argument("--port", default="/dev/cu.usbserial-2110")
    parser.add_argument("--baud", type=int, default=9600)
    parser.add_argument("--data-bits", type=int, choices=(7, 8), default=7)
    parser.add_argument(
        "--xonxoff",
        action=argparse.BooleanOptionalAction,
        default=False,
        help="enable software flow control (default: disabled)",
    )
    subparsers = parser.add_subparsers(dest="action", required=True)
    subparsers.add_parser("identify")
    subparsers.add_parser("stable")
    subparsers.add_parser("immediate")
    tare = subparsers.add_parser("tare")
    tare.add_argument(
        "--confirm",
        action="store_true",
        help="confirm that the balance state should be changed",
    )
    monitor = subparsers.add_parser("monitor")
    monitor.add_argument("--interval", type=float, default=0.5)
    monitor.add_argument("--count", type=int, default=20)
    return parser


def main() -> None:
    parser = build_parser()
    args = parser.parse_args()
    if args.action == "tare" and not args.confirm:
        parser.error("tare changes the balance state; pass --confirm to continue")
    settings = SerialSettings(
        port=args.port,
        baudrate=args.baud,
        data_bits=args.data_bits,
        xonxoff=args.xonxoff,
    )
    with SerialBalance(settings) as balance:
        if args.action == "identify":
            print(balance.identify())
        elif args.action == "stable":
            _print_reading(balance.read_stable())
        elif args.action == "immediate":
            _print_reading(balance.read_immediate())
        elif args.action == "tare":
            result = balance.tare()
            print(
                f"{result.completed_at.isoformat()} "
                f"tare stored: {result.tare_value} {result.unit}"
            )
        elif args.action == "monitor":
            for sequence in range(args.count):
                reading = balance.read_immediate()
                print(f"{sequence:04d} ", end="")
                _print_reading(reading)
                time.sleep(args.interval)


def _print_reading(reading: object) -> None:
    from .model import WeightReading

    assert isinstance(reading, WeightReading)
    print(
        f"{reading.received_at.isoformat()} "
        f"{reading.value} {reading.unit} "
        f"({reading.stability.value})"
    )
