"""GPDL mouse measurement with integrated SelfLatencyCheck and XLAT CSV output.

Required Arduino firmware:
    The GPDL SelfLatencyCheck Arduino sketch which answers every 'L' command
    with the byte 'E'. The same sketch also supports 'H' to release the
    electrically actuated mouse button.

Output files per run:
    mouse_test_data_<timestamp>.csv       XLAT-compatible raw mouse data
    mouse_test_data_<timestamp>.json      mouse data + linked SelfLatencyCheck
    method_test_data_<timestamp>.csv      XLAT-compatible SelfLatencyCheck data
    method_test_data_<timestamp>.json     full SelfLatencyCheck result

No SelfLatencyCheck value is subtracted from the mouse measurements.
"""

import csv
import json
import platform
import random
import threading
import time
from pathlib import Path

import numpy as np
import serial
from serial.tools import list_ports
from colorama import Fore, Style
from pynput import mouse
from tqdm import tqdm

# ---------------------------------------------------------------------------
# Configuration
# ---------------------------------------------------------------------------
VERSION = "3.0.9.7-mouse-xlat-selfcheck"
SELF_CHECK_VERSION = "3.0.9.3-MethodTest-compatible"

MOUSE_REPEAT = 1000
SELF_CHECK_REPEAT = 2000
BAUD_RATE = 115200
BUTTON_PIN = 2
DOWN_COMMAND = b"L"
UP_COMMAND = b"H"
SELF_CHECK_ACK = b"E"

# Timeouts are safety guards; the original SelfLatencyCheck waits for an ACK
# without a timeout. The measurement itself still uses the original timing
# boundaries and filtering.
SELF_CHECK_ACK_TIMEOUT_MS = 150
MOUSE_EVENT_TIMEOUT_MS = 400
MOUSE_ACK_TIMEOUT_MS = 150

WAIT_MIN_MS = 200
WAIT_RANDOM_MS = 200

# ---------------------------------------------------------------------------
# Global mouse listener
# ---------------------------------------------------------------------------
mouse_event_time_ns = None
mouse_event_lock = threading.Lock()


def on_click(x, y, button, pressed):
    """Store the timestamp at which pynput receives a left-button press."""
    global mouse_event_time_ns
    if pressed and button == mouse.Button.left:
        with mouse_event_lock:
            if mouse_event_time_ns is None:
                mouse_event_time_ns = time.perf_counter_ns()


def clear_mouse_event():
    global mouse_event_time_ns
    with mouse_event_lock:
        mouse_event_time_ns = None


def read_mouse_event_time():
    global mouse_event_time_ns
    with mouse_event_lock:
        event_time = mouse_event_time_ns
        mouse_event_time_ns = None
    return event_time


def sleep_ms(milliseconds):
    time.sleep(max(0.0, milliseconds / 1000.0))


def connect_to_arduino():
    ports = list(list_ports.comports())
    if not ports:
        raise RuntimeError("Kein serieller Port gefunden. Ist der Arduino angeschlossen?")

    print("\nVerfügbare serielle Ports:")
    for i, port_info in enumerate(ports, start=1):
        print(f"{i} - {port_info.description} ({port_info.device})")

    if len(ports) == 1:
        selected = ports[0]
        print(f"\nEin Port gefunden, wird verwendet: {selected.device}")
    else:
        while True:
            choice = input("Nummer des GPDL-Arduino eingeben: ").strip()
            try:
                selected = ports[int(choice) - 1]
                break
            except (ValueError, IndexError):
                print("Ungültige Auswahl. Bitte eine angezeigte Nummer eingeben.")

    # Opening the serial port can reset an Arduino Micro. Give it time to boot.
    ser = serial.Serial(selected.device, BAUD_RATE, timeout=0.05, write_timeout=1)
    print(Fore.GREEN + f"Verbunden mit {selected.device}" + Style.RESET_ALL)
    time.sleep(2.0)
    ser.reset_input_buffer()
    return ser, selected.device


def write_xlat_csv(path, delays_us):
    """Write XLAT-compatible rows: index;sample_us;running_mean_us;running_std_us."""
    with path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.writer(csv_file, delimiter=";", lineterminator="\n")
        values = []
        for index, value_us in enumerate(delays_us, start=1):
            values.append(float(value_us))
            running_mean = float(np.mean(values))
            running_std = float(np.std(values, ddof=0))
            writer.writerow([
                index,
                int(round(value_us)),
                int(running_mean),
                int(round(running_std)),
            ])


def write_method_csv(path, delays_ms):
    """Save SelfLatencyCheck samples in the same four-column XLAT structure.

    The SelfLatencyCheck measures milliseconds; convert to microseconds so the
    CSV has the same unit and column meaning as the XLAT mouse data.
    """
    delays_us = [float(value_ms) * 1000.0 for value_ms in delays_ms]
    write_xlat_csv(path, delays_us)


def wait_for_expected_ack(ser, timeout_ms):
    """Wait for and consume exactly one Arduino 'E' acknowledgement."""
    deadline = time.perf_counter() + timeout_ms / 1000.0
    while ser.in_waiting == 0:
        if time.perf_counter() >= deadline:
            return False, None
        time.sleep(0.0005)

    response = ser.read(1)
    return response == SELF_CHECK_ACK, response


def filter_method_outliers(values):
    """Reproduce the original SelfLatencyCheck quantile trimming."""
    if not values:
        raise RuntimeError("SelfLatencyCheck hat keine gültigen Messwerte geliefert.")
    sorted_values = sorted(values)
    lower_index = int(len(sorted_values) * 0.02)
    upper_index = int(len(sorted_values) * 0.995)
    return sorted_values[lower_index:upper_index + 1]


def run_self_latency_check(ser):
    """Run the official GPDL SelfLatencyCheck method on the connected Arduino.

    Timing follows the repository implementation: timestamp before sending L,
    stop after reading one-byte echo response. It performs 2000 repetitions and
    applies the original 2% / 99.5% quantile trimming for summary statistics.
    """
    print("\n" + "=" * 68)
    print("SELF LATENCY CHECK")
    print("=" * 68)
    print(f"Wiederholungen: {SELF_CHECK_REPEAT}")
    print("Prüfe Arduino-Rückmeldung ('E') ...")

    ser.reset_input_buffer()
    ser.write(f"{BUTTON_PIN}\n".encode("ascii"))
    ser.flush()

    print("Initialisierung – bitte kurz warten ...")
    sleep_ms(2000)  # Original script's startup pause
    sleep_ms(2000)  # Original script's initial calibration pause

    # Original initial press/release calibration.
    ser.write(DOWN_COMMAND)
    ser.flush()
    sleep_ms(100)
    ser.write(UP_COMMAND)
    ser.flush()
    sleep_ms(1000)
    ser.reset_input_buffer()

    delays_ms = []
    max_pause_ms = 33
    timeouts = 0

    with tqdm(total=SELF_CHECK_REPEAT, desc="SelfLatencyCheck", unit="Test", ncols=80) as pbar:
        while len(delays_ms) < SELF_CHECK_REPEAT:
            start = time.perf_counter()
            ser.write(DOWN_COMMAND)

            # Keep the original SelfLatencyCheck timing: no flush() between
            # starting the timer and waiting for the Arduino echo.
            ack_ok, response = wait_for_expected_ack(ser, SELF_CHECK_ACK_TIMEOUT_MS)
            if not ack_ok:
                ser.write(UP_COMMAND)
                ser.flush()
                timeouts += 1
                raise RuntimeError(
                    "SelfLatencyCheck erhielt keine gültige 'E'-Antwort vom Arduino. "
                    "Bitte prüfen, ob der SelfLatencyCheck-Arduino-Sketch geflasht ist "
                    "und BUTTON_PIN = 2 verwendet wird. "
                    f"Letzte Antwort: {response!r}; Timeouts: {timeouts}."
                )

            end = time.perf_counter()
            delay_ms = round((end - start) * 1000.0, 2)

            ser.write(UP_COMMAND)
            ser.flush()

            # The original script accepts delays below 150 ms.
            if delay_ms < 150:
                delays_ms.append(delay_ms)
                pbar.update(1)
                pbar.set_postfix_str(f"{delay_ms:05.2f} ms")

                # Reproduce the original dynamically adjusted pause.
                if delay_ms + 16 > max_pause_ms:
                    max_pause_ms = round(delay_ms + 33)
                    if max_pause_ms > 100:
                        max_pause_ms = 100
                pause_ms = max_pause_ms - delay_ms
                sleep_ms(pause_ms)
            else:
                sleep_ms(100)

    filtered = filter_method_outliers(delays_ms)
    filtered_average = float(np.mean(filtered))
    filtered_average_rounded = round(filtered_average, 2)
    summary = {
        "version": SELF_CHECK_VERSION,
        "method": "METHOD_TEST",
        "repetitions": len(delays_ms),
        "filtered_repetitions": len(filtered),
        "filtered_outliers_removed": len(delays_ms) - len(filtered),
        "minimum_latency_ms": float(min(filtered)),
        "average_latency_ms": filtered_average_rounded,
        "maximum_latency_ms": float(max(filtered)),
        "polling_rate": round(1000.0 / filtered_average, 2),
        "jitter_ms": round(float(np.std(filtered)), 2),
        "filter": {
            "lower_quantile": 0.02,
            "upper_quantile": 0.995,
            "description": "Original SelfLatencyCheck quantile trimming",
        },
        "raw_delays_ms": delays_ms,
        "filtered_delays_ms": filtered,
    }

    print("\nSelfLatencyCheck-Ergebnis (Statistik nach Original-Outlier-Filter):")
    print(f"Minimum:            {summary['minimum_latency_ms']:.2f} ms")
    print(f"Mittelwert:         {summary['average_latency_ms']:.2f} ms")
    print(f"Maximum:            {summary['maximum_latency_ms']:.2f} ms")
    print(f"Jitter:             {summary['jitter_ms']:.2f} ms")
    print(f"Verwendete Werte:   {summary['filtered_repetitions']} / {summary['repetitions']}")
    print("Der Wert wird dokumentiert, aber NICHT von der Mauslatenz abgezogen.")
    return summary


def run_mouse_measurement(ser):
    """Measure mouse click latency using the global pynput listener."""
    print("\n" + "=" * 68)
    print("MOUSE LATENCY MEASUREMENT")
    print("=" * 68)
    print(f"Geplante gültige Messungen: {MOUSE_REPEAT}")
    print("Der globale Listener ist aktiv; das Terminal muss nicht fokussiert sein.")
    print("Während des Tests die Maus nicht zusätzlich von Hand klicken.\n")

    # Remove any remaining SelfLatencyCheck echo bytes before starting.
    ser.reset_input_buffer()
    sleep_ms(500)

    # Initial press/release for the mouse-measurement path.
    ser.write(DOWN_COMMAND)
    ser.flush()
    ack_ok, response = wait_for_expected_ack(ser, MOUSE_ACK_TIMEOUT_MS)
    ser.write(UP_COMMAND)
    ser.flush()
    if not ack_ok:
        raise RuntimeError(
            "Keine 'E'-Bestätigung beim Initialisieren der Mausmessung. "
            f"Antwort: {response!r}."
        )
    sleep_ms(1000)
    ser.reset_input_buffer()

    delays_us = []
    timeouts = 0
    missing_acks = 0

    with tqdm(total=MOUSE_REPEAT, desc="Mausmessungen", unit="Klick", ncols=80) as pbar:
        while len(delays_us) < MOUSE_REPEAT:
            clear_mouse_event()

            # Preserve the adapted GPDL order: send DOWN, then start host timer.
            ser.write(DOWN_COMMAND)
            start_ns = time.perf_counter_ns()

            event_ns = None
            event_deadline = time.perf_counter() + MOUSE_EVENT_TIMEOUT_MS / 1000.0
            while time.perf_counter() < event_deadline:
                event_ns = read_mouse_event_time()
                if event_ns is not None:
                    break
                time.sleep(0.001)

            # The MethodTest firmware emits one 'E' byte for every L command.
            # Consume it after taking the pynput timestamp so it cannot build up
            # in the serial receive buffer. This wait does not change event_ns.
            ack_ok, response = wait_for_expected_ack(ser, MOUSE_ACK_TIMEOUT_MS)

            ser.write(UP_COMMAND)
            ser.flush()

            if not ack_ok:
                missing_acks += 1
                raise RuntimeError(
                    "Arduino-'E'-Bestätigung fehlt während der Mausmessung. "
                    "Messung abgebrochen, damit keine unbestätigten Auslösungen "
                    f"in den Datensatz gelangen. Antwort: {response!r}."
                )

            if event_ns is not None:
                delay_us = (event_ns - start_ns) / 1000.0
                if 0 < delay_us < 150_000:
                    delays_us.append(delay_us)
                    pbar.update(1)
                    pbar.set_postfix_str(f"{delay_us / 1000.0:.2f} ms")
                else:
                    pbar.set_postfix_str("ungültiger Zeitwert verworfen")
            else:
                timeouts += 1
                pbar.set_postfix_str("kein Mausereignis – neuer Versuch")

            sleep_ms(WAIT_MIN_MS + random.uniform(0, WAIT_RANDOM_MS))

    if not delays_us:
        raise RuntimeError("Es wurden keine gültigen Mausmesswerte aufgezeichnet.")
    return delays_us, timeouts, missing_acks


def main():
    print("\nGPDL Mouse Latency Tester", VERSION)
    print("Integrierter SelfLatencyCheck + globaler Maus-Listener + XLAT-CSV")
    print("\nVoraussetzung: Auf dem Arduino muss der SelfLatencyCheck-Sketch laufen.")
    print("Dieser Sketch antwortet auf jedes 'L' mit dem Byte 'E'.")

    listener = None
    ser = None
    stamp = time.strftime("%Y%m%d_%H%M%S")
    mouse_csv_path = Path(f"mouse_test_data_{stamp}.csv")
    mouse_json_path = Path(f"mouse_test_data_{stamp}.json")
    method_csv_path = Path(f"method_test_data_{stamp}.csv")
    method_json_path = Path(f"method_test_data_{stamp}.json")

    try:
        ser, serial_port = connect_to_arduino()

        # Run calibration BEFORE starting the global mouse listener so that
        # calibration clicks do not enter the actual mouse-latency sample set.
        self_check = run_self_latency_check(ser)

        # Save SelfLatencyCheck outputs immediately. They are retained even if
        # the subsequent mouse test is interrupted or fails.
        write_method_csv(method_csv_path, self_check["raw_delays_ms"])
        method_result = {
            "version": self_check["version"],
            "date": time.strftime("%Y-%m-%d %H:%M:%S"),
            "min_latency": self_check["minimum_latency_ms"],
            "avg_latency": self_check["average_latency_ms"],
            "max_latency": self_check["maximum_latency_ms"],
            "polling_rate": self_check["polling_rate"],
            "jitter": self_check["jitter_ms"],
            "method": "METHOD_TEST",
            "repetitions": self_check["repetitions"],
            "filtered_repetitions": self_check["filtered_repetitions"],
            "filtered_outliers_removed": self_check["filtered_outliers_removed"],
            "filter": self_check["filter"],
            "raw_delays_ms": self_check["raw_delays_ms"],
            "filtered_delays_ms": self_check["filtered_delays_ms"],
            "csv_file": method_csv_path.name,
            "note": "SelfLatencyCheck result; not subtracted from mouse measurements.",
        }
        method_json_path.write_text(json.dumps(method_result, indent=2), encoding="utf-8")
        print("\nSelfLatencyCheck-Dateien bereits gespeichert:")
        print(f"CSV:  {method_csv_path.resolve()}")
        print(f"JSON: {method_json_path.resolve()}")

        listener = mouse.Listener(on_click=on_click)
        listener.start()
        print("\nGlobaler Maus-Listener gestartet.")
        sleep_ms(1000)

        delays_us, timeouts, missing_acks = run_mouse_measurement(ser)

        # Keep the mouse CSV strictly XLAT-compatible: four columns, no header.
        write_xlat_csv(mouse_csv_path, delays_us)

        delays_ms = np.asarray(delays_us, dtype=float) / 1000.0
        os_info = platform.uname()
        mouse_results = {
            "version": VERSION,
            "date": time.strftime("%Y-%m-%d %H:%M:%S"),
            "device": "Mouse",
            "button": "Left",
            "os": platform.system(),
            "os_version": os_info.version,
            "serial_port": serial_port,
            "samples": len(delays_us),
            "timeouts": timeouts,
            "missing_arduino_acknowledgements": missing_acks,
            "minimum_latency_ms": float(np.min(delays_ms)),
            "average_latency_ms": float(np.mean(delays_ms)),
            "maximum_latency_ms": float(np.max(delays_ms)),
            "jitter_population_std_ms": float(np.std(delays_ms, ddof=0)),
            "raw_delays_us": [float(value) for value in delays_us],
            "self_latency_check": {
                "performed_immediately_before_mouse_test": True,
                "result_json_file": method_json_path.name,
                "result_csv_file": method_csv_path.name,
                "version": self_check["version"],
                "method": "METHOD_TEST",
                "repetitions": self_check["repetitions"],
                "filtered_repetitions": self_check["filtered_repetitions"],
                "minimum_latency_ms": self_check["minimum_latency_ms"],
                "average_latency_ms": self_check["average_latency_ms"],
                "maximum_latency_ms": self_check["maximum_latency_ms"],
                "jitter_ms": self_check["jitter_ms"],
                "filter": self_check["filter"],
                "applied_as_correction": False,
                "reason": (
                    "The value is recorded with the mouse dataset. A subtraction is not applied "
                    "until the transferability to the pynput measurement path has been validated."
                ),
            },
            "csv_format": (
                "semicolon-delimited, no header: sample;delay_us;running_mean_us;"
                "running_population_std_us"
            ),
        }
        mouse_json_path.write_text(json.dumps(mouse_results, indent=2), encoding="utf-8")

        print("\n" + "=" * 68)
        print("FERTIG – MESSERGEBNISSE")
        print("=" * 68)
        print(f"Mausmessungen:      {len(delays_us)}")
        print(f"Minimum:            {np.min(delays_ms):.3f} ms")
        print(f"Mittelwert:         {np.mean(delays_ms):.3f} ms")
        print(f"Maximum:            {np.max(delays_ms):.3f} ms")
        print(f"Standardabweichung: {np.std(delays_ms, ddof=0):.3f} ms")
        print(f"SelfLatencyCheck:   {self_check['average_latency_ms']:.2f} ms")
        print("Korrektur:          keine Subtraktion durchgeführt")
        print("\nGespeicherte Dateien:")
        print(f"Maus-CSV:           {mouse_csv_path.resolve()}")
        print(f"Maus-JSON:          {mouse_json_path.resolve()}")
        print(f"SelfLatency-CSV:    {method_csv_path.resolve()}")
        print(f"SelfLatency-JSON:   {method_json_path.resolve()}")
        print("\nBeide CSV-Dateien verwenden die vier-spaltige XLAT-Struktur.")

    finally:
        if ser is not None and ser.is_open:
            try:
                ser.write(UP_COMMAND)
                ser.flush()
            except Exception:
                pass
            ser.close()
        if listener is not None:
            listener.stop()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nMessung durch Benutzer abgebrochen.")
    except Exception as exc:
        print(f"\nFEHLER: {exc}")
        raise
