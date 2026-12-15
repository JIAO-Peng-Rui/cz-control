"""Shared incident rules for live trial recording and streamed review."""

from decimal import Decimal, InvalidOperation

RETREAT_TOLERANCE_MM = Decimal("0.005")


class AlignmentGuard:
    """Track cumulative retreat from the highest validated pull position."""

    def __init__(self, origin=None):
        self.peak = Decimal(str(origin)) if origin is not None else None

    def observe(self, device, kind, data):
        if device == "generator" and kind == "cooling_trip":
            return "generator_fault"
        if not isinstance(data, dict):
            return None
        if kind == "command_requested" and data.get("label") in {"tare", "set reference zero"}:
            return "reference_change"
        if kind != "reading":
            return None
        if device == "generator":
            if data.get("fault_count") or data.get("fault_number") or data.get("output_interlock"):
                return "generator_fault"
        elif device == "translation":
            if (data.get("limit_status") or {}).get("latched"):
                return "hardware_limit_fault"
            if data.get("error_code") or data.get("_quality_error"):
                return "translation_fault"
            try:
                position = Decimal(str(data.get("position_mm")))
            except InvalidOperation:
                return "invalid_position"
            if not position.is_finite():
                return "invalid_position"
            if self.peak is None or position > self.peak:
                self.peak = position
            elif self.peak - position > RETREAT_TOLERANCE_MM:
                return "reverse_motion"
        return None
