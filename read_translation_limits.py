"""Inspect Lexium limit configuration without motion or configuration writes.

Run with the cz-control conda environment. The installed translation axis was
previously connected over Ethernet at 192.168.33.1:503. A serial connection is
also supported, but its port must be specified explicitly.

Only allowlisted PR queries are sent, directly through the transport. In
particular, do not use TranslationController._execute_checked here: it clears
ER. PR ER itself also clears EF, so this diagnostic deliberately omits it.
PR IS,<line> requires firmware 5.014 or newer (the installed drive reported
5.017). Input 1 is absent on the installed NEMA 17 / 42 mm model.
"""

from __future__ import annotations

import argparse
from dataclasses import dataclass
from datetime import datetime
from decimal import Decimal
import math
import re
import sys
import time
from typing import TextIO

from cz_control.devices.translation.errors import TranslationError
from cz_control.devices.translation.transport import (
    MCodeTransport,
    SerialMCodeSettings,
    SerialMCodeTransport,
    TcpMCodeSettings,
    TcpMCodeTransport,
)


INPUTS = (2, 3, 4)
FUNCTIONS = {
    0: "general purpose", 1: "home", 2: "native positive limit",
    3: "native negative limit", 4: "start stored program", 5: "soft stop",
    6: "pause", 7: "jog positive", 8: "jog negative", 11: "reset",
    12: "capture", 13: "step/direction", 14: "encoder", 15: "step up/down",
}
LIMIT_MODES = {
    1: "directional limits; decelerated stop; special homing behavior",
    2: "limit stops all motion, including homing; decelerated stop",
    3: "limit stops all motion and program execution; decelerated stop",
    4: "directional limits; no deceleration ramp; special homing behavior",
    5: "limit stops all motion, including homing; no deceleration ramp",
    6: "limit stops all motion and program execution; no deceleration ramp",
}
ALLOWED_QUERIES = frozenset({
    "PR PN", "PR VR", "PR EF", "PR P", "PR V", "PR MS", "PR EE",
    "PR AS", "PR LM", "PR VI", "PR VM", "PR D",
    *(f"PR IS,{line}" for line in INPUTS),
    *(f"PR I{line}" for line in INPUTS),
    *(f"PR D{line}" for line in INPUTS),
})


@dataclass(frozen=True)
class InputSetup:
    line: int
    function: int
    active: int


class LimitReader:
    def __init__(self, transport: MCodeTransport, out: TextIO = sys.stdout) -> None:
        self.transport = transport
        self.out = out

    def query(self, command: str) -> str:
        if command not in ALLOWED_QUERIES:
            raise ValueError(f"Query is not allowed by this diagnostic: {command!r}")
        response = self.transport.transact((), command)
        print(f"  {command:<10} -> {response}", file=self.out, flush=True)
        return response

    def integer(self, command: str) -> int:
        response = self.query(command)
        match = re.search(r"(?:^|[=,:?\s])([+-]?\d+)\s*$", response)
        if match is None:
            raise ValueError(f"Unexpected integer response to {command}: {response!r}")
        return int(match.group(1))

    def identify(self) -> None:
        part = self.query("PR PN")
        if not re.search(r"\bLMD[A-Z0-9]+\b", part, re.IGNORECASE):
            raise ValueError("Device did not identify as an LMD controller; stopping queries")
        firmware = self.query("PR VR")
        match = re.search(r"\b(\d+)\.(\d{3})\b", firmware)
        if match is None or (int(match[1]), int(match[2])) < (5, 14):
            raise ValueError(
                "Could not verify firmware >=5.014; not sending input-setup queries"
            )

    def read_inputs(self) -> dict[int, int]:
        states = {line: self.integer(f"PR I{line}") for line in INPUTS}
        if any(value not in (0, 1) for value in states.values()):
            raise ValueError("Unexpected input state; expected logical 0 or 1")
        return states

    def snapshot(self) -> tuple[dict[int, InputSetup], dict[int, int]]:
        self.identify()
        print("\nError flag (ER is deliberately not read):", file=self.out)
        error_flag = self.integer("PR EF")
        print("\nMotion and unit configuration (native motor coordinates):", file=self.out)
        position = self.integer("PR P")
        velocity = self.integer("PR V")
        ms = self.integer("PR MS")
        encoder = self.integer("PR EE")
        hmt = self.integer("PR AS")
        print("\nLimit stop mode and deceleration:", file=self.out)
        mode = self.integer("PR LM")
        for command in ("PR VI", "PR VM", "PR D"):
            self.integer(command)
        print("\nInput assignments and filter times (milliseconds):", file=self.out)
        setups = {}
        for line in INPUTS:
            response = self.query(f"PR IS,{line}")
            match = re.fullmatch(
                r"\s*[>?]?\s*(?:IS\s*=\s*)?(\d+)\s*,\s*(\d+)\s*,\s*([01])\s*",
                response, re.IGNORECASE,
            )
            if match is None or int(match[1]) != line:
                raise ValueError(f"Unrecognized input assignment: {response!r}; no guessing")
            setups[line] = InputSetup(line, int(match[2]), int(match[3]))
            self.integer(f"PR D{line}")
        print("\nCurrent input states:", file=self.out)
        states = self.read_inputs()
        print("\nSummary", file=self.out)
        print(f"  LM={mode}: {LIMIT_MODES.get(mode, 'UNKNOWN MODE')}", file=self.out)
        for line, setup in setups.items():
            print(
                f"  Input {line}: {FUNCTIONS.get(setup.function, 'unknown function')} "
                f"(type {setup.function}), active parameter={setup.active} "
                f"({'HIGH' if setup.active else 'LOW'} setting), state={states[line]}",
                file=self.out,
            )
        if ms == 256 and encoder == 0:
            print(
                f"  Position: {-Decimal(position) / 512000:+.6f} mm; "
                f"velocity: {-Decimal(velocity) * 60 / 512000:+.6f} mm/min "
                "(installed axis conversion: positive up, negative down)",
                file=self.out,
            )
        else:
            print("  Position conversion withheld: expected MS=256 and EE=0.", file=self.out)
        functions = [setup.function for setup in setups.values()]
        if functions.count(2) != 1 or functions.count(3) != 1:
            print("  ATTENTION: expected one native + limit and one native - limit.", file=self.out)
        if hmt == 3:
            print("  ATTENTION: AS=3 is torque mode; limit handling must not be assumed.", file=self.out)
        if error_flag:
            print("  ATTENTION: EF was set. Its error code has NOT been read/acknowledged.", file=self.out)
        if velocity:
            print("  ATTENTION: motor reports motion; do not approach or press its switches.", file=self.out)
        print(
            "  Input readings are controller logical states, not measured voltages.\n"
            "  This report does not certify wiring, switch direction, or stopping distance.\n"
            "  No motion, reset, save, error-clear, or configuration command was sent.",
            file=self.out, flush=True,
        )
        return setups, states


def positive_seconds(value: str) -> float:
    result = float(value)
    if not math.isfinite(result) or result < 0.2:
        raise argparse.ArgumentTypeError("must be finite and >=0.2 seconds")
    return result


def build_parser() -> argparse.ArgumentParser:
    parser = argparse.ArgumentParser(description=__doc__)
    endpoint = parser.add_mutually_exclusive_group()
    endpoint.add_argument("--host", help="Ethernet address (default: 192.168.33.1)")
    endpoint.add_argument("--serial", help="explicit RS-422/485 port, e.g. COM5")
    parser.add_argument("--tcp-port", type=int, default=503)
    parser.add_argument("--baud", type=int, default=9600)
    parser.add_argument("--timeout", type=positive_seconds, default=2.0)
    parser.add_argument("--watch", action="store_true", help="repeat input readings; Ctrl+C exits")
    parser.add_argument("--interval", type=positive_seconds, default=0.5)
    return parser


def main(argv: list[str] | None = None) -> int:
    args = build_parser().parse_args(argv)
    if not 1 <= args.tcp_port <= 65535 or args.baud <= 0:
        raise SystemExit("TCP port must be 1..65535; baud must be positive")
    if args.serial:
        transport = SerialMCodeTransport(SerialMCodeSettings(args.serial, args.baud, args.timeout))
    else:
        transport = TcpMCodeTransport(TcpMCodeSettings(args.host or "192.168.33.1", args.tcp_port, args.timeout))
    reader = LimitReader(transport)
    print(f"Translation limit diagnostic -- {transport.description}")
    print("Close CZ Control/LabVIEW first. Keep the axis stationary; this tool cannot stop it.")
    print("Only allowlisted PR requests are sent. ER/AL are omitted to preserve fault evidence.")
    try:
        _, previous = reader.snapshot()
        if args.watch:
            print("\nWatching inputs. Only operate safely accessible switches while stationary.")
            print("Ctrl+C ends monitoring; no stop or other motor command is sent on exit.")
            while True:
                time.sleep(args.interval)
                print(f"\n{datetime.now().astimezone().isoformat(timespec='seconds')}")
                velocity = reader.integer("PR V")
                if velocity:
                    print("Motor reports motion. Ending switch monitoring without sending commands.")
                    return 1
                states = reader.read_inputs()
                for line in INPUTS:
                    if states[line] != previous[line]:
                        print(f"  CHANGED: input {line}: {previous[line]} -> {states[line]}", flush=True)
                previous = states
        return 0
    except KeyboardInterrupt:
        print("\nMonitoring ended; connection closed without changing the motor.")
        return 0
    except (TranslationError, OSError, ValueError) as error:
        print(f"Diagnostic stopped: {error}", file=sys.stderr)
        return 1
    finally:
        transport.close()


if __name__ == "__main__":
    raise SystemExit(main())
