"""Accepted limit defaults, optional commissioning, and physical motion guard.

All methods run on the translation worker, never on Tk's thread. Normal motion
cannot opt out of this guard, including calibration and Step waypoints. The
motor's own IS/LM functions remain the primary response to a physical switch.
"""

from dataclasses import asdict, dataclass, replace
from datetime import datetime, timezone
from decimal import Decimal
import json
from pathlib import Path
import re
import time

from cz_control.application_paths import configuration_directory
from .controller import TranslationController
from .errors import TranslationControllerError, TranslationSafetyError
from .model import MotionProfile, quantize_position_mm


EXPECTED_INPUTS = ((2, 3, 1), (3, 2, 1))  # upper=native minus; lower=native plus
RECOVERY_SPEED = Decimal("1")
RECOVERY_DISTANCE = Decimal("0.2")


def profile_path() -> Path:
    return configuration_directory() / "translation-hardware-safety.json"


def timestamp() -> str:
    return datetime.now(timezone.utc).isoformat()


@dataclass(frozen=True)
class LimitConfiguration:
    part: str
    serial: str
    firmware: str
    inputs: tuple[tuple[int, int, int], ...]
    mode: int
    axis_mode: int
    resolution: int
    encoder: int

    @property
    def correct(self) -> bool:
        return (all(isinstance(value, str) and value for value in (self.part, self.serial, self.firmware))
                and self.part.startswith("LMDCE42")
                and self.inputs == EXPECTED_INPUTS and self.mode == 1
                and self.axis_mode == 0 and self.resolution == 256 and self.encoder == 0)


@dataclass(frozen=True)
class LimitProfile:
    schema: int
    configuration: LimitConfiguration
    commissioned_at: str
    stationary_tests: tuple[str, ...]
    stopping_tests: tuple[str, ...]
    previous_configuration: dict
    basis: str = "tested"
    adopted_at: str = ""

    def __post_init__(self) -> None:
        tested = (self.schema == 1 and self.basis == "tested"
                  and isinstance(self.commissioned_at, str) and bool(self.commissioned_at)
                  and set(self.stationary_tests) == {"upper", "lower"}
                  and set(self.stopping_tests) == {"upper", "lower"})
        accepted = (self.schema == 2 and self.basis == "operator_accepted"
                    and isinstance(self.adopted_at, str) and bool(self.adopted_at)
                    and self.commissioned_at == "" and not self.stationary_tests and not self.stopping_tests)
        if not self.configuration.correct or not (tested or accepted):
            raise ValueError("Incomplete or invalid translation safety profile")


def load_profile(path: Path) -> LimitProfile | None:
    if not path.exists():
        return None
    data = json.loads(path.read_text(encoding="utf-8"))
    config = data.pop("configuration")
    config["inputs"] = tuple(tuple(item) for item in config["inputs"])
    data["stationary_tests"] = tuple(data["stationary_tests"])
    data["stopping_tests"] = tuple(data["stopping_tests"])
    return LimitProfile(configuration=LimitConfiguration(**config), **data)


def save_profile(path: Path, profile: LimitProfile) -> None:
    path.parent.mkdir(parents=True, exist_ok=True)
    temporary = path.with_suffix(".tmp")
    temporary.write_text(json.dumps(asdict(profile), indent=2) + "\n", encoding="utf-8")
    temporary.replace(path)


@dataclass(frozen=True)
class LimitStatus:
    configuration: LimitConfiguration | None = None
    configured: bool = False
    ready: bool = False
    upper: bool = False
    lower: bool = False
    latched: bool = False
    fault_code: int = 0
    reason: str = "Hardware limits not checked"
    stationary_tests: tuple[str, ...] = ()
    stopping_tests: tuple[str, ...] = ()
    test: str = ""
    saved_at: str = ""
    profile_basis: str = ""
    trip_sequence: int = 0
    last_limit: str | None = None

    def allows(self, direction: int) -> bool:
        """Engineering coordinates: up=+1, down=-1."""
        return self.ready and not self.latched and not ((direction > 0 and self.upper) or (direction < 0 and self.lower))


@dataclass
class _Test:
    side: str
    motion: bool
    started: float
    saw_motion: bool = False
    saw_press: bool = False
    pressed_at: float | None = None


class GuardedTranslationAxis:
    """Physical axis adapter; every motion rechecks identity, limits and latch."""

    def __init__(self, axis: TranslationController, *, path: Path | None = None,
                 writes_enabled: bool = False, monotonic=time.monotonic,
                 auto_load_defaults: bool = True) -> None:
        self.axis = axis
        self.path = path or profile_path()
        self.writes_enabled = writes_enabled
        self.clock = monotonic
        self.profile = None
        self._profile_error = ""
        self._autoload_pending = auto_load_defaults
        self._autoload_reason = ""
        try:
            self.profile = load_profile(self.path)
        except (OSError, ValueError, TypeError, KeyError) as error:
            self._profile_error = f"Saved safety profile is invalid: {error}"
        self.status = LimitStatus()
        self._candidate: LimitConfiguration | None = None
        self._commissioning = False
        self._previous: dict = {}
        self._stationary: set[str] = set()
        self._stopping: set[str] = set()
        self._test: _Test | None = None
        self._latched = False
        self._fault_code = 0
        self._fault_side: str | None = None
        self._fault_reason = ""
        self._was_ready = False
        self._recovery_direction = 0
        self._trip_sequence = 0
        self._last_limit: str | None = None

    def _query(self, command: str) -> str:
        return self.axis.transport.transact((), command).strip()

    def _integer(self, command: str) -> int:
        return self.axis._parse_integer(command, self._query(command))

    def _identity(self, command: str, label: str) -> str:
        value = self._query(command).lstrip(">? ").strip()
        value = re.sub(rf"^{label}\s*=\s*", "", value, flags=re.IGNORECASE).strip('" ')
        if not value:
            raise TranslationSafetyError(f"Missing controller {label}")
        return value

    def _configuration(self) -> LimitConfiguration:
        part = self._identity("PR PN", "PN")
        if not part.startswith("LMDCE42"):
            raise TranslationSafetyError("Safety setup requires the verified LMDCE42 translation model")
        firmware = self._identity("PR VR", "VR")
        version = re.search(r"\b(\d+)\.(\d{3})\b", firmware)
        if version is None or (int(version[1]), int(version[2])) < (5, 14):
            raise TranslationSafetyError("Cannot verify firmware support for reading input assignments")
        serial = self._identity("PR SN", "SN")
        if serial in {"0", "?"}:
            raise TranslationSafetyError("A unique motor serial number is required")
        inputs = []
        for line in (2, 3):
            response = self._query(f"PR IS,{line}")
            match = re.fullmatch(r"(?:IS\s*=\s*)?(\d+)\s*,\s*(\d+)\s*,\s*([01])", response, re.I)
            if match is None or int(match[1]) != line:
                raise TranslationSafetyError(f"Cannot verify input {line}: {response}")
            inputs.append(tuple(map(int, match.groups())))
        return LimitConfiguration(part, serial, firmware, tuple(inputs), self._integer("PR LM"),
                                  self._integer("PR AS"), self._integer("PR MS"), self._integer("PR EE"))

    def _latch(self, reason: str, *, side: str | None = None, code: int = 0) -> None:
        self._latched = True
        self._fault_reason = reason
        if side:
            self._fault_side = side
        if code and self._fault_code in (0, 83, 84):
            self._fault_code = code

    def _stop(self) -> None:
        if self.writes_enabled:
            self.axis.stop()

    def _record_limit(self, side: str, code: int) -> None:
        self._trip_sequence += 1
        self._last_limit = side
        if self._fault_code in (0, 83, 84):
            self._fault_code, self._fault_side = code, side
        if self._commissioning:
            self._latch(f"{side.title()} limit reached", side=side, code=code)

    def _clear_limit_error(self) -> None:
        """Acknowledge only a freshly read 83/84, never an unrelated fault."""
        if self._latched or self._fault_code not in (83, 84) or not self.writes_enabled:
            return
        code = self._integer("PR ER")
        if code not in (0, 83, 84):
            self._latch(f"Controller error {code}", code=code)
            raise TranslationControllerError(code, "Controller fault during limit release")
        if code:
            pending = self.axis.transport.transact(("ER=0",), "PR EF")
            if self.axis._parse_integer("PR EF", pending):
                fresh = self._integer("PR ER")
                self._latch(f"Controller error {fresh}" if fresh else "Controller error flag remains set", code=fresh)
                raise TranslationControllerError(fresh, "Controller fault during limit release")
        self._fault_code = 0
        self._fault_side = None

    @staticmethod
    def _identity_of(config: LimitConfiguration) -> tuple[str, str, str]:
        return config.part, config.serial, config.firmware

    def _apply_agreed_settings(self, config: LimitConfiguration) -> LimitConfiguration:
        self._require_writes()
        if config.axis_mode != 0 or config.resolution != 256 or config.encoder != 0:
            raise TranslationSafetyError("Expected AS=0, MS=256, EE=0; these are never changed by loading defaults")
        self._stationary_axis()
        if config.inputs != EXPECTED_INPUTS or config.mode != 1:
            self.axis._execute_checked(("IS=2,3,1", "IS=3,2,1", "LM=1"))
        actual = self._configuration()
        if not actual.correct or self._identity_of(actual) != self._identity_of(config):
            raise TranslationSafetyError("Agreed limit settings failed readback; normal motion remains locked")
        return actual

    def _remember_accepted_settings(self, actual: LimitConfiguration, previous: LimitConfiguration) -> None:
        if self.profile is not None and self.profile.configuration == actual:
            return  # Preserve any genuine commissioning/test history.
        profile = LimitProfile(2, actual, "", (), (), asdict(previous),
                               basis="operator_accepted", adopted_at=timestamp())
        save_profile(self.path, profile)
        self.profile = profile

    def _autoload(self, config: LimitConfiguration, upper: int, lower: int, velocity: Decimal) -> LimitConfiguration:
        """One connection-time load, never automatic rewriting after a drift/fault."""
        if self._was_ready:
            self._autoload_pending = False
        if not self._autoload_pending or self._commissioning or self._profile_error:
            return config
        if self.profile is not None and self._identity_of(config) != self._identity_of(self.profile.configuration):
            self._autoload_pending = False
            return config  # A different motor/firmware needs deliberate review.
        if config.axis_mode != 0 or config.resolution != 256 or config.encoder != 0:
            self._autoload_reason = "Unexpected AS/MS/EE; restore the calibrated motor units before motion"
            return config
        if upper or lower or velocity or self._latched or self._fault_code not in (0, 83, 84):
            self._autoload_reason = "Agreed setup waits for a stopped axis, released switches and acknowledged faults"
            return config
        if not config.correct and not self.writes_enabled:
            self._autoload_reason = "Connect with physical controls allowed to load the agreed limit settings"
            return config
        # Consume before writes/readback/save: a failed attempt never retries
        # configuration writes continuously from the polling loop.
        self._autoload_pending = False
        self._clear_limit_error()
        actual = config if config.correct else self._apply_agreed_settings(config)
        self._remember_accepted_settings(actual, config)
        self._autoload_reason = ""
        return actual

    def refresh_limits(self) -> LimitStatus:
        try:
            config = self._configuration()
            upper, lower = self._integer("PR I2"), self._integer("PR I3")
            if upper not in (0, 1) or lower not in (0, 1):
                raise TranslationSafetyError("Invalid switch input feedback")
            velocity = self.axis.read_velocity().mm_per_min
            new_press = (upper and not self.status.upper) or (lower and not self.status.lower)
            if new_press:
                side = "both" if upper and lower else "upper" if upper else "lower"
                self._record_limit(side, 84 if upper else 83)
            # ER may retain an old code after EF was acknowledged by another
            # read. Inspect it too so a released limit cannot poison every
            # subsequent command; unrelated errors remain explicitly latched.
            flag = self._integer("PR EF")
            code = self.axis.read_error()
            if code in (83, 84):
                side = {83: "lower", 84: "upper"}[code]
                if not new_press and self._fault_code != code and not (upper or lower):
                    self._record_limit(side, code)
                elif self._fault_code in (0, 83, 84):
                    self._fault_code, self._fault_side = code, side
                if self._commissioning:
                    self._latch(f"{side.title()} limit reached", side=side, code=code)
            elif code:
                self._latch(f"Controller error {code}", code=code)
            elif flag:
                self._latch("Controller error flag set without a readable error code")
            config = self._autoload(config, upper, lower, velocity)
            expected = self._candidate or (self.profile.configuration if self.profile else None)
            configured = config.correct and expected == config
            reason = ("Assignments verified; finish commissioning tests and save the profile"
                      if self._commissioning else "Agreed settings loaded and verified") if configured else (
                self._profile_error or self._autoload_reason or "No saved safety profile; restore using Tools → Translation safety setup"
                if expected is None else "Controller identity/configuration differs from the safety profile")
            if self._was_ready and not configured:
                self._latch("Safety configuration changed; normal translation locked")
                self._stop()
            if upper or lower:
                if upper and lower:
                    self._latch("Both limits active; review switch signals", side="both")
                toward = (upper and velocity > 0) or (lower and velocity < 0)
                if self._test is None and (toward or upper and lower or
                                            new_press and not velocity):
                    self._stop()
                if not self._latched and configured:
                    reason = "Upper limit · Up blocked" if upper else "Lower limit · Down blocked"
            elif configured and not velocity and not self._commissioning:
                self._clear_limit_error()
            if not velocity:
                self._recovery_direction = 0
            self._advance_test(configured, bool(upper), bool(lower), velocity)
            saved = self.profile is not None and config == self.profile.configuration
            ready = configured and saved and not self._commissioning and not self._latched
            self.status = LimitStatus(
                config, configured, ready, bool(upper), bool(lower), self._latched,
                self._fault_code, self._fault_reason if self._latched else reason,
                tuple(sorted(self._stationary)), tuple(sorted(self._stopping)),
                (f"{'Stopping' if self._test.motion else 'Stationary'} test: {self._test.side}"
                 + (" · motion observed; safely press and HOLD switch now"
                    if self._test.motion and self._test.saw_motion else "")
                 if self._test else ""),
                (self.profile.commissioned_at or self.profile.adopted_at) if self.profile else "",
                self.profile.basis if self.profile else "",
                self._trip_sequence, self._last_limit,
            )
            self._was_ready = ready
            return self.status
        except Exception as error:
            self._feedback_failed(error)
            raise

    def _feedback_failed(self, error: Exception) -> None:
        # A poll can fail on P or V before it ever reaches the limit inputs.
        # Apply the same latch to manual motion, calibration and Step feedback.
        needs_stop = self._was_ready or self._recovery_direction or self._test is not None
        self._candidate = None
        self._test = None
        self._was_ready = False
        # A later timeout must not erase a failed stop from the operator's
        # view while feedback is still unavailable.
        reason = (self._fault_reason if self._latched and "STOP NOT CONFIRMED" in self._fault_reason
                  else f"Safety feedback unavailable: {error}")
        if needs_stop and self.writes_enabled:
            try:
                self.axis.stop()
            except Exception as stop_error:
                reason = f"Safety feedback unavailable: {error}. STOP NOT CONFIRMED: {stop_error}"
        self._latch(reason)
        self.status = replace(self.status, configured=False, ready=False, latched=True,
                              reason=reason, fault_code=self._fault_code, test="",
                              trip_sequence=self._trip_sequence, last_limit=self._last_limit)

    def _advance_test(self, configured: bool, upper: bool, lower: bool, velocity: Decimal) -> None:
        test = self._test
        if test is None:
            return
        now = self.clock()
        pressed, other = (upper, lower) if test.side == "upper" else (lower, upper)
        if not configured or other or self._fault_code not in (0, 83, 84):
            self._test = None
            self._stop()
            raise TranslationSafetyError("Safety test failed: configuration, wrong switch, or controller fault")
        if not test.motion:
            if velocity:
                self._test = None
                self._stop()
                raise TranslationSafetyError("Stationary input test interrupted by motion")
            test.saw_press |= pressed
            if test.saw_press and not pressed:
                self._stationary.add(test.side)
                self._test = None
            return
        if now - test.started > 5 or (test.pressed_at is not None and now - test.pressed_at > 1.5):
            self._test = None
            self._stop()
            self._latch("Stopping test timed out; host stop requested, test NOT passed")
            return
        if velocity:
            if (velocity > 0) != (test.side == "upper"):
                self._test = None
                self._stop()
                raise TranslationSafetyError("Safety test moved in an unexpected direction")
            test.saw_motion = True
        if pressed:
            if test.pressed_at is None:
                test.pressed_at = now
            # Only accept a controller stop after observed motion, while the
            # switch remains held, and before any host stop command is sent.
            if test.saw_motion and not velocity:
                self._stopping.add(test.side)
                self._test = None
                return

    def _stationary_axis(self) -> None:
        if self.axis.read_velocity().mm_per_min:
            raise TranslationSafetyError("Wait for the axis to stop")

    def _require_writes(self) -> None:
        if not self.writes_enabled:
            raise TranslationSafetyError("Reconnect physical with controls unlocked")

    def _bounded_setup_move(self, direction: int) -> None:
        # Commissioning/recovery alone may cross software bounds, like the
        # existing calibration tool. Hardware switches are never bypassed.
        target = quantize_position_mm(self.axis.read_position().mm + direction * RECOVERY_DISTANCE)
        if abs(target.microsteps) >= 2**31:
            raise TranslationSafetyError("Recovery exceeds the motor counter range")
        speed = MotionProfile.SETUP.quantize_speed(RECOVERY_SPEED).microsteps_per_second
        initial, acceleration = self.axis._motion_parameters(speed)
        self.axis._execute_checked((f"VI={initial}", f"VM={speed}", f"A={acceleration}",
                                    f"D={acceleration}", f"MA {-target.microsteps}"))

    def configure_limits(self, *, expected_identity: tuple[str, str, str] | None = None) -> LimitStatus:
        self._require_writes()
        self._autoload_pending = False
        before = self.refresh_limits()
        self._stationary_axis()
        if before.upper or before.lower or self._fault_code:
            raise TranslationSafetyError("Release both switches and acknowledge faults before setup")
        config = before.configuration
        if expected_identity is not None and (config.part, config.serial, config.firmware) != expected_identity:
            raise TranslationSafetyError("Controller identity changed after setup confirmation; read and review again")
        if config.axis_mode != 0 or config.resolution != 256 or config.encoder != 0:
            raise TranslationSafetyError("Expected AS=0, MS=256, EE=0; these are never changed by setup")
        self._candidate = None
        self._commissioning = True
        self._stationary.clear()
        self._stopping.clear()
        self._test = None
        self._previous = asdict(config)
        self.axis._execute_checked(("IS=2,3,1", "IS=3,2,1", "LM=1"))
        actual = self._configuration()
        if not actual.correct or (actual.part, actual.serial, actual.firmware) != (config.part, config.serial, config.firmware):
            raise TranslationSafetyError("Limit configuration readback failed; motion remains locked")
        self._candidate = actual
        self._latched = False
        self._fault_reason = ""
        self._fault_side = None
        return self.refresh_limits()

    def restore_agreed_setup(self, *, expected_identity: tuple[str, str, str] | None = None) -> LimitStatus:
        """Explicit repair path for lost/corrupt profiles or optional test mode."""
        self._require_writes()
        self._autoload_pending = False
        before = self.refresh_limits()
        config = before.configuration
        if expected_identity is not None and self._identity_of(config) != expected_identity:
            raise TranslationSafetyError("Controller identity changed after restore confirmation")
        if before.upper or before.lower or before.latched or self._fault_code or self._test:
            raise TranslationSafetyError("Stop tests, release both switches and acknowledge faults before restoring")
        actual = self._apply_agreed_settings(config)
        self._remember_accepted_settings(actual, config)
        self._candidate = None
        self._commissioning = False
        self._profile_error = ""
        self._autoload_reason = ""
        return self.refresh_limits()

    def begin_limit_test(self, side: str, *, motion: bool = False) -> LimitStatus:
        self._require_writes()
        if side not in {"upper", "lower"}:
            raise TranslationSafetyError("Unknown limit test")
        current = self.refresh_limits()
        self._stationary_axis()
        if not self._candidate or not current.configured or current.latched or current.upper or current.lower or self._test:
            raise TranslationSafetyError("Apply the setup, release/acknowledge switches, and stop any existing test first")
        if motion and self._stationary != {"upper", "lower"}:
            raise TranslationSafetyError("Complete both stationary press-and-release tests first")
        self._test = _Test(side, motion, self.clock())
        if motion:
            try:
                self._bounded_setup_move(1 if side == "upper" else -1)
            except Exception:
                self._test = None
                self._stop()
                raise
        return self.refresh_limits()

    def cancel_limit_test(self) -> LimitStatus:
        self._test = None
        self._stop()  # Also stop a bounded recovery when Stop/Close is clicked.
        return self.refresh_limits()

    def acknowledge_limits(self) -> LimitStatus:
        self._require_writes()
        status = self.refresh_limits()
        self._stationary_axis()
        if status.upper or status.lower:
            raise TranslationSafetyError("Release/retreat from both switches before acknowledgement")
        if self._test:
            raise TranslationSafetyError("Finish/cancel the test before acknowledgement")
        # Explicit acknowledgement is the only path that clears controller ER.
        self.axis.transport.transact(("ER=0",), "PR EF")
        self._latched = False
        self._fault_code = 0
        self._fault_side = None
        self._fault_reason = ""
        return self.refresh_limits()

    def save_limit_setup(self) -> LimitStatus:
        self._require_writes()
        status = self.refresh_limits()
        self._stationary_axis()
        if (not self._candidate or not status.configured or status.latched or status.upper or status.lower
                or self._stationary != {"upper", "lower"} or self._stopping != {"upper", "lower"}
                or self._test):
            raise TranslationSafetyError("Both signal tests and controller stopping tests must pass; release and acknowledge limits first")
        profile = LimitProfile(1, self._candidate, timestamp(), tuple(sorted(self._stationary)),
                               tuple(sorted(self._stopping)), self._previous)
        # S saves ALL working parameters; the GUI explicitly explains this.
        self.axis._execute_checked(("S",))
        if self._configuration() != profile.configuration:
            raise TranslationSafetyError("Motor readback changed after save; local profile was not saved")
        save_profile(self.path, profile)
        self.profile = profile
        self._candidate = None
        self._commissioning = False
        self._profile_error = ""
        return self.refresh_limits()

    def recover_from_limit(self, direction: int) -> LimitStatus:
        self._require_writes()
        status = self.refresh_limits()
        self._stationary_axis()
        if (direction not in (-1, 1) or not status.configured or self._test
                or self._fault_code not in (0, 83, 84)):
            raise TranslationSafetyError("Verified configuration and a limit-only fault are required for recovery")
        if status.upper and status.lower or self._fault_side == "both":
            raise TranslationSafetyError("Both limits active: recovery is locked")
        side = self._fault_side or ("upper" if status.upper else "lower" if status.lower else None)
        if side is None or direction != (-1 if side == "upper" else 1):
            raise TranslationSafetyError("Recovery is allowed only away from the reached limit")
        self.axis.transport.transact(("ER=0",), "PR EF")
        self._fault_code = 0
        # Bounded recovery; repeated requests each require another operator click.
        self._recovery_direction = direction
        try:
            self._bounded_setup_move(direction)
        except Exception as error:
            self._latch(f"Recovery failed: {error}",
                        code=error.code if isinstance(error, TranslationControllerError) else 0)
            self._stop()
            raise
        return status

    def _motion_allowed(self) -> LimitStatus:
        self._require_writes()
        status = self.refresh_limits()
        if not status.ready or self._test:
            raise TranslationSafetyError(status.reason + "; use Tools → Translation safety setup")
        return status

    def _motion(self, method: str, *args, **kwargs):
        status = self._motion_allowed()
        direction = 0
        key = {"move_to_mm": "target_mm", "move_relative_mm": "distance_mm", "start_velocity": "signed_speed"}.get(method)
        if key:
            value = Decimal(str(args[0] if args else kwargs[key]))
            if method == "move_to_mm":
                value -= self.read_position().mm
            direction = 1 if value > 0 else -1 if value < 0 else 0
        if not status.allows(direction):
            raise TranslationSafetyError("Upper limit blocks Up" if direction > 0 else "Lower limit blocks Down")
        if method == "set_reference_mm" and (status.upper or status.lower):
            raise TranslationSafetyError("Move away from the switch before changing the reference")
        if self._fault_code in (83, 84):
            self._stationary_axis()
            self._clear_limit_error()
        try:
            return getattr(self.axis, method)(*args, **kwargs)
        except Exception as error:
            code = error.code if isinstance(error, TranslationControllerError) else 0
            if code in (83, 84) and not self._commissioning:
                self._record_limit({83: "lower", 84: "upper"}[code], code)
            else:
                self._latch(str(error), code=code, side={83: "lower", 84: "upper"}.get(code))
            self._stop()
            raise

    def move_to_mm(self, *args, **kwargs):
        return self._motion("move_to_mm", *args, **kwargs)

    def move_relative_mm(self, *args, **kwargs):
        return self._motion("move_relative_mm", *args, **kwargs)

    def start_velocity(self, *args, **kwargs):
        return self._motion("start_velocity", *args, **kwargs)

    def set_reference_mm(self, *args, **kwargs):
        return self._motion("set_reference_mm", *args, **kwargs)

    def verify_configuration(self):
        self._motion_allowed()
        return self.axis.verify_configuration()

    def read_position(self):
        try:
            return self.axis.read_position()
        except Exception as error:
            self._feedback_failed(error)
            raise

    def read_configuration(self):
        return self.axis.read_configuration()

    def read_velocity(self):
        try:
            return self.axis.read_velocity()
        except Exception as error:
            self._feedback_failed(error)
            raise

    def read_error(self) -> int:
        status = self.refresh_limits()
        # Ordinary limit events have dedicated status/direction fields. They
        # are not a persistent whole-axis fault in normal operation.
        return 0 if status.fault_code in (83, 84) and not status.latched else status.fault_code

    def stop(self) -> None:
        self._test = None
        self._stop()

    def close(self) -> None:
        try:
            if self._test is not None:
                self.stop()
        finally:
            self.axis.close()
