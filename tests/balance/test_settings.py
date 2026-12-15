from cz_control.devices.balance import SerialSettings


def test_default_settings_match_working_coolterm_profile() -> None:
    settings = SerialSettings()

    assert settings.port == "/dev/cu.usbserial-2110"
    assert settings.baudrate == 9600
    assert settings.data_bits == 7
    assert settings.parity == "N"
    assert settings.stop_bits == 1
    assert settings.xonxoff is False
    assert settings.timeout_seconds == 2.0
    assert settings.stable_operation_timeout_seconds == 30.0
