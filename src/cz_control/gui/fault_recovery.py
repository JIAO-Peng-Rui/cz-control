"""Bounded automatic reset and restart after an approved generator fault.

Policy and bookkeeping only. Nothing here talks to the generator: the UDC
runtime asks ``next_step`` what is due on each poll, performs the commands in
the generator worker, and reports the outcome back. That keeps the rule
readable in one place and testable without a device.

The rule (approved by the persons in charge, 2026-12-15, bounded 2026-12-16):

* Only fault 519/50 ("51950", power supply cooling flow), and only while it is
  the single pending fault, because a reset clears every pending fault.
* The generator checks its water flow when it receives a reset and keeps the
  fault while flow is too low. A reset that clears therefore marks a false
  alarm; one that does not marks a real water problem.
* If this session had output on, each attempt resets and re-enables. The first
  success ends the retries and the session's previous request is restored.
* After ``attempts`` failures, ``retry_seconds`` apart, recovery stops for that
  fault episode: nothing more is sent, and output stays OFF until the fault has
  cleared and the operator enables again.
* If output was not on, the fault is reset under the same limit and output is
  never switched on.
"""
from dataclasses import dataclass
from decimal import Decimal
from enum import Enum


@dataclass(frozen=True)
class ControlState:
    """What this session was requesting just before output was lost."""
    active: bool                 # a power request was under feedback control
    working: Decimal             # working power request, percent
    target: Decimal              # ramp target, percent
    slope: Decimal               # ramp slope, percent per hour
    request: Decimal | None      # last UDC voltage request seen at the generator, percent


class Step(Enum):
    NONE = "none"            # nothing is due
    WAIT = "wait"            # a restart is pending; the next attempt is not due yet
    RESET = "reset"          # output was not on: reset the fault, never switch ON
    RESTART = "restart"      # confirm OFF, reset if still faulted, enable, restore
    HAND_OVER = "hand over"  # another fault appeared: back to manual review


class FaultRecovery:
    def __init__(self, codes, *, attempts=15, retry_seconds=2.0, link_seconds=10.0):
        self.codes = frozenset(codes)
        self.attempts = int(attempts)
        self.retry_seconds = float(retry_seconds)
        self.link_seconds = float(link_seconds)
        if self.attempts < 1 or self.retry_seconds < 0:
            raise ValueError("Recovery needs at least one attempt and a non-negative retry interval")
        # Polls are not exactly periodic. A quarter interval of slack keeps the
        # attempts on the intended spacing instead of slipping one poll later.
        self._slack = self.retry_seconds / 4
        self.saved = None            # ControlState while a restart is pending
        self.label = ""              # "519/50" of the fault being handled
        self.made = 0                # restart attempts made in this episode
        self.started = 0.0
        self.problem = ""            # why the latest attempt failed
        self.stopped = False         # attempts used up; wait for the fault to clear
        self.count = 0               # successful automatic resets this session
        self.note = ""               # latest outcome, for the log and the recording
        self._due = 0.0
        self._interrupted = None     # (ControlState, time, reason) from the latest trip
        self._idle_made = 0
        self._idle_due = 0.0

    @property
    def retrying(self):
        return self.saved is not None

    def remember(self, state, when, reason):
        """A trip just ended session-owned output; keep what it was doing."""
        self._interrupted = (state, when, reason)

    def cancel(self, why):
        """The operator took over (Enable output or Output OFF)."""
        if self.retrying:
            self.note = f"Automatic recovery cancelled by {why}"
        self.saved = self._interrupted = None

    def next_step(self, faults, now):
        faulted = bool(faults.count or faults.fault_number)
        code = (faults.function_number, faults.fault_number)
        label = f"{code[0]}/{code[1]:02d}"
        approved = faulted and faults.count == 1 and code in self.codes
        if not faulted:
            self._idle_made = 0
            if not self.retrying:
                self.stopped = False          # that episode is over
                return Step.NONE
            # A pending restart continues: an earlier reset has cleared the fault.
        elif not approved:
            if not self.retrying:
                return Step.NONE
            # The reset would clear this other fault too.
            self.saved = self._interrupted = None
            self.label = label
            self.note = f"Automatic recovery stopped by fault {label} (count {faults.count})"
            return Step.HAND_OVER
        elif not self.retrying:
            if self.stopped:
                return Step.NONE
            state = self._state_for(label, now)
            if state is None:
                if now < self._idle_due - self._slack or self._idle_made >= self.attempts:
                    return Step.NONE
                self._idle_due = now + self.retry_seconds
                self._idle_made += 1
                self.label = label
                return Step.RESET
            self.saved, self.label = state, label
            self.made, self.started, self.problem, self._due = 0, now, "", now
        if now < self._due - self._slack:
            return Step.WAIT
        self.made += 1
        self._due = now + self.retry_seconds
        return Step.RESTART

    def _state_for(self, label, now):
        """The trip that belongs to this fault, if it ended session-owned output."""
        if self._interrupted is None:
            return None
        state, when, reason = self._interrupted
        # The stop can be observed one poll before the fault code is.
        same_event = reason.startswith(f"Generator fault {label}") or "stopped unexpectedly" in reason
        return state if same_event and 0 <= now - when <= self.link_seconds else None

    def progress(self):
        text = f"Generator fault {self.label}: automatic reset and restart in progress"
        if not self.made:
            return text
        return text + f" (attempt {self.made} of {self.attempts}" + (
            f"; {self.problem})" if self.problem else ")")

    def failed(self, error):
        """Record a failed attempt. True when the attempts are used up."""
        self.problem = f"last attempt failed: {error}"
        return self.made >= self.attempts

    def stop(self, now, *, cleared):
        """Every attempt failed. Returns the cause for the interlock text."""
        tried = f"{self.made} automatic attempts over {now - self.started:.0f} s"
        if cleared:
            cause = f"Fault {self.label} cleared, but output could not be re-enabled in {tried} ({self.problem})"
        else:
            cause = (f"Generator fault {self.label} (power supply cooling flow) was not cleared by {tried}. "
                     "Check the cooling water")
        self.saved = self._interrupted = None
        self.stopped = True
        self.note = f"{cause}. Automatic recovery stopped; output stays OFF."
        return cause

    def restarted(self, now, restored):
        self.count += 1
        self.note = (f"Fault {self.label} reset and output restarted automatically "
                     f"(attempt {self.made} of {self.attempts}, {now - self.started:.1f} s after detection). "
                     f"{restored}")
        self.saved = self._interrupted = None

    def idle_reset(self, *, cleared):
        if cleared:
            self.count += 1
            self.note = f"Fault {self.label} reset automatically. Output was not on and stays OFF."
