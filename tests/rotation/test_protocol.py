from cz_control.devices.rotation.protocol import crc16_ccitt, encode_frame_tail


def test_crc_matches_maxon_read_version_example() -> None:
    assert crc16_ccitt((0x1A, 0x00, 0x00, 0x00)) == 0x730C


def test_encode_set_velocity_one_rpm() -> None:
    assert encode_frame_tail(0x21, (1,)) == bytes.fromhex("00 01 00 DB 51")
