from glob import glob
import serial

# Read current nominal value. This does not modify or enable the generator.
QUERY = bytes.fromhex("00 C3 00 00 C3")

ports = sorted(glob("/dev/cu.usbserial-*"))

if not ports:
    raise SystemExit("No USB serial ports found.")

for port in ports:
    print(f"\nTesting {port}")

    try:
        with serial.Serial(
            port=port,
            baudrate=9600,
            bytesize=serial.EIGHTBITS,
            parity=serial.PARITY_NONE,
            stopbits=serial.STOPBITS_ONE,
            timeout=0.75,
            write_timeout=0.75,
            xonxoff=False,
            rtscts=False,
            dsrdtr=False,
        ) as connection:
            connection.reset_input_buffer()
            connection.write(QUERY)
            connection.flush()
            reply = connection.read(5)

    except Exception as error:
        print(f"  Error: {error}")
        continue

    if not reply:
        print("  No reply")
        continue

    print(f"  Received: {reply.hex(' ').upper()}")

    if len(reply) != 5:
        print(f"  Incomplete reply: expected 5 bytes, received {len(reply)}")
        continue

    address, function, high, low, received_checksum = reply
    calculated_checksum = address ^ function ^ high ^ low

    print(
        f"  Checksum: received {received_checksum:02X}, "
        f"calculated {calculated_checksum:02X}"
    )

    if address == 0x00 and function == 0x43:
        raw_setpoint = (high << 8) | low
        print("  *** GENERATOR RESPONSE FOUND ***")
        print(f"  Raw setpoint: {raw_setpoint}")

        if received_checksum == calculated_checksum:
            print("  Frame is valid.")
        else:
            print("  Generator-like response, but checksum is inconsistent.")

    elif address == 0x00 and function == 0x15:
        print("  Possible generator NAK response.")
    else:
        print("  Not a recognized generator response.")