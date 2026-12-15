import serial
import time

PORT = "/dev/cu.usbmodem103"
BAUDRATE = 115200

try:
    with serial.Serial(PORT, BAUDRATE, timeout=2) as ser:
        time.sleep(2)
        ser.reset_input_buffer()

        for command in [b"L", b"H"]:
            ser.write(command)
            ser.flush()

            response = ser.readline().decode(
                "ascii", errors="replace"
            ).strip()

            print(f"Gesendet: {command.decode()}")
            print(f"Empfangen: {response}")

except serial.SerialException as error:
    print(f"Serieller Fehler: {error}")