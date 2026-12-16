"""Percentage target validation; legacy count helpers retained for CLI compatibility."""

from decimal import Decimal, InvalidOperation


def counts_to_percent(value, maximum=100) -> Decimal:
    try:
        counts = Decimal(str(value).strip())
        ceiling = Decimal(str(maximum))
    except (InvalidOperation, ValueError) as error:
        raise ValueError("Enter an integer target from 0 to 4095") from error
    if not counts.is_finite() or counts != counts.to_integral_value() or not 0 <= counts <= 4095:
        raise ValueError("Enter an integer target from 0 to 4095")
    percent = counts * Decimal(100) / Decimal(4095)
    if not ceiling.is_finite() or not 0 <= ceiling <= 100 or percent > ceiling:
        raise ValueError(f"Target {int(counts)} counts (≈ {percent:.5f}%) exceeds the {maximum}% power ceiling")
    return percent


def counts_target_preview(value, maximum=100) -> str:
    try:
        percent = counts_to_percent(value)
        ceiling = Decimal(str(maximum))
        return (f"≈ {percent:.5f}% · above {ceiling}% limit" if percent > ceiling else
                f"≈ {percent:.5f}% of rated output")
    except (ValueError, InvalidOperation):
        return "Enter a whole number from 0 to 4095"


def percent_target(value, maximum=100) -> Decimal:
    try:
        value, ceiling = Decimal(str(value).strip()), Decimal(str(maximum))
    except (ValueError, InvalidOperation) as error:
        raise ValueError("Enter a numeric power percentage") from error
    if not value.is_finite() or not ceiling.is_finite() or not 0 <= value <= ceiling <= 100:
        raise ValueError(f"Target must be 0–{maximum}%")
    return value


def target_preview(value, maximum=100) -> str:
    try:
        power = percent_target(value, maximum)
        return f"{power:.3f}% requested power · UDC feedback"
    except ValueError as error:
        return str(error)


def cooling_review_action(sample):
    if sample.operating_state.name != "OFF" or sample.switching_on:
        return "OFF unconfirmed. Check the generator panel."
    if sample.setpoint_percent != 0:
        return "Use Output OFF to zero the setpoint."
    return "After verifying cooling, use Enable output at zero."


def generator_interlock_message(sample):
    """Explain a blocked request from this reading, keeping the original trip on record."""
    if sample.fault_count or sample.fault_number:
        code = f"{sample.fault_function}{sample.fault_number:02d}"
        if not sample.fault_count:
            return f"Conflicting generator readings (fault count 0, code {code}). Check the panel. Ramp blocked."
        cause = " · check power supply cooling flow" if code == "51950" else ""
        if code == "51950" and sample.fault_count == 1:
            return ("Generator reports fault 51950. Check power supply cooling flow, "
                    "then use Error treatment → Reset generator fault.")
        return f"Generator reports fault {code}{cause}. Ramp blocked. Reset it from the Error treatment menu."
    if sample.cooling_review_pending:
        return f"No current fault reported. Previous 51950 requires review. {cooling_review_action(sample)}"
    return sample.output_interlock


def cooling_trip_message(data):
    """Render the saved pre-trip sample without restoring any inputs."""
    count = data["fault"].count
    header = (f"51950 · Generator fault count {count}. Check power supply cooling flow."
              if count else "51950 · Conflicting readings (fault count 0). Verify cooling and the panel.")
    previous = data["previous"]
    if previous is None:
        return f"{header} No recent healthy UDC sample."
    message = (f"{header} Previous sample {data['previous_age_s']:.2f} s earlier"
               f" · UDC request {previous.setpoint_percent:.3f}%"
               f" · actual power {previous.actual_control_power_percent:.3f}%")
    if data["target_percent"] is not None:
        message += (f" · working {data['working_percent']:.3f}%"
                    f" · target {data['target_percent']:.3f}%"
                    f" · {'ramping' if data['ramping'] else 'holding'}")
    return message


def generator_summary(last, state, now, *, configured, display_failed=False):
    """Return shared header text, colour and eligibility for zero-setpoint Enable."""
    from .theme import AMBER, GREEN, MUTED, RED
    if not configured:
        return "Generator · disconnected", MUTED, False
    if state is not None and state.kind == "cooling_trip":
        if not state.payload["fault"].count:
            return "Generator · CHECK 51950", RED, False
        return "Generator · COOLING 51950", RED, False
    if last is None:
        if state is not None and state.kind == "error":
            return "Generator · no feedback", RED, False
        return "Generator · waiting", MUTED, False
    sample = last.payload
    age = now - last.monotonic_s if last.monotonic_s is not None else -1
    elapsed = f"{age:.1f} s" if age >= 0 else "unknown age"
    stale = state is None or state.kind != "reading" or not 0 <= age <= 3
    if display_failed:
        return "Generator · display error", RED, False
    if sample.fault_count or sample.fault_number:
        status = f"FAULT {sample.fault_function}{sample.fault_number:02d}"
        if not sample.fault_count:
            status = f"CHECK {sample.fault_function}{sample.fault_number:02d}"
        elif (sample.fault_function, sample.fault_number) == (519, 50):
            status = "COOLING 51950"
    elif sample.cooling_review_required:
        status = "REVIEW 51950"
    elif sample.output_interlock:
        status = "REVIEW"
    else:
        status = ""
    if stale:
        suffix = f" · {status}" if status else ""
        return f"Generator · STALE{suffix} · {elapsed}", RED, False
    output = sample.operating_state.name
    label = f"Generator {output}"
    # A cleared device fault may still require an explicit, confirmed
    # zero-setpoint enable. The label stays red until the worker confirms it.
    ready = (output == "OFF" and not sample.switching_on and sample.setpoint_percent == 0
             and not sample.fault_count and not sample.fault_number)
    if status:
        return f"{label} · {status} · {elapsed}", RED, ready
    if sample.load_warning or sample.control_note:
        advisory = "LOAD" if sample.load_warning else "LIMIT"
        return f"{label} · {advisory} · {elapsed}", AMBER, False
    return f"{label} · {elapsed}", GREEN if output == "ON" else MUTED, ready
