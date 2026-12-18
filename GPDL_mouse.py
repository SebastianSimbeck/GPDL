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
VERSION = "3.0.9.6-mouse-xlat-csv"
REPEAT = 200
BAUD_RATE = 115200
BUTTON_PIN = 2
DOWN_COMMAND = "L"
UP_COMMAND = "H"
MAX_RESPONSE_MS = 400
MIN_VALID_DELAY_US = 0
MAX_VALID_DELAY_MS = 150
WAIT_MIN_MS = 200
WAIT_RANDOM_MS = 200

# The SelfLatencyCheck result is deliberately NOT subtracted from the mouse
# measurements. It is a separate method/serial-path check, as in the original
# GPDL repository. The raw mouse measurements are exported unchanged.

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

    ser = serial.Serial(selected.device, BAUD_RATE, timeout=0.1)
    print(Fore.GREEN + f"Verbunden mit {selected.device}" + Style.RESET_ALL)
    return ser


def write_xlat_csv(path, delays_us):
    """Write XLAT-compatible rows: index;sample_us;running_mean_us;running_std_us."""
    with path.open("w", newline="", encoding="utf-8") as csv_file:
        writer = csv.writer(csv_file, delimiter=";", lineterminator="\n")
        values = []
        for index, value_us in enumerate(delays_us, start=1):
            values.append(float(value_us))
            running_mean = float(np.mean(values))
            running_std = float(np.std(values, ddof=0))  # population std, like XLAT
            writer.writerow([
                index,
                int(round(value_us)),
                int(running_mean),       # XLAT-style integer/truncated mean
                int(round(running_std)),
            ])


def main():
    print("\nGPDL Mouse Latency Tester", VERSION)
    print("Messung über globalen Maus-Listener (pynput)")
    print(f"Geplante gültige Messungen: {REPEAT}")
    print("Hinweis: Während des Tests die Maus nicht zusätzlich von Hand klicken.\n")

    listener = mouse.Listener(on_click=on_click)
    listener.start()
    ser = None

    try:
        ser = connect_to_arduino()

        # Configure Arduino output pin, same protocol as the adapted GPDL setup.
        ser.write(f"{BUTTON_PIN}\n".encode("ascii"))
        ser.flush()

        print("\nDer Test startet in 2 Sekunden ...")
        print("Der globale Listener ist aktiv; das Terminal muss nicht fokussiert sein.")
        sleep_ms(2000)

        # Initial press/release to initialize the switch and listener path.
        clear_mouse_event()
        ser.write(DOWN_COMMAND.encode("ascii"))
        ser.flush()
        sleep_ms(100)
        ser.write(UP_COMMAND.encode("ascii"))
        ser.flush()
        sleep_ms(1000)
        clear_mouse_event()

        delays_us = []
        timeouts = 0

        with tqdm(total=REPEAT, desc="Messungen", unit="Klick", ncols=80) as pbar:
            while len(delays_us) < REPEAT:
                clear_mouse_event()

                # Follow the timing order used by GPDL's main measurement loop:
                # issue the down command, then start the host-side timer.
                ser.write(DOWN_COMMAND.encode("ascii"))
                start_ns = time.perf_counter_ns()

                event_ns = None
                while True:
                    event_ns = read_mouse_event_time()
                    if event_ns is not None:
                        break

                    elapsed_ms = (time.perf_counter_ns() - start_ns) / 1_000_000
                    if elapsed_ms > MAX_RESPONSE_MS:
                        break
                    time.sleep(0.001)

                if event_ns is not None:
                    # Important: use the timestamp from the listener callback,
                    # not the later time at which the polling loop notices it.
                    delay_us = (event_ns - start_ns) / 1_000
                    ser.write(UP_COMMAND.encode("ascii"))
                    ser.flush()

                    if MIN_VALID_DELAY_US < delay_us < MAX_VALID_DELAY_MS * 1000:
                        delays_us.append(delay_us)
                        pbar.update(1)
                        pbar.set_postfix_str(f"{delay_us / 1000:.2f} ms")
                    else:
                        # Discard impossible/invalid readings, but retain the
                        # target of REPEAT valid observations.
                        pbar.set_postfix_str("ungültiger Wert verworfen")
                else:
                    timeouts += 1
                    ser.write(UP_COMMAND.encode("ascii"))
                    ser.flush()
                    pbar.set_postfix_str("Timeout – neuer Versuch")
                    sleep_ms(100)
                    continue

                # Randomized pause between individual actuations.
                sleep_ms(WAIT_MIN_MS + random.uniform(0, WAIT_RANDOM_MS))

        if not delays_us:
            raise RuntimeError("Es wurden keine gültigen Messwerte aufgezeichnet.")

        # Timestamped filenames avoid overwriting earlier runs.
        stamp = time.strftime("%Y%m%d_%H%M%S")
        csv_path = Path(f"mouse_test_data_{stamp}.csv")
        json_path = Path(f"mouse_test_data_{stamp}.json")

        write_xlat_csv(csv_path, delays_us)

        delays_ms = np.asarray(delays_us, dtype=float) / 1000.0
        os_info = platform.uname()
        results = {
            "version": VERSION,
            "date": time.strftime("%Y-%m-%d %H:%M:%S"),
            "device": "Mouse",
            "button": "Left",
            "os": platform.system(),
            "os_version": os_info.version,
            "samples": len(delays_us),
            "timeouts": timeouts,
            "minimum_latency_ms": float(np.min(delays_ms)),
            "average_latency_ms": float(np.mean(delays_ms)),
            "maximum_latency_ms": float(np.max(delays_ms)),
            "jitter_population_std_ms": float(np.std(delays_ms, ddof=0)),
            "raw_delays_us": [float(v) for v in delays_us],
            "self_latency_check": {
                "applied_as_correction": False,
                "note": "SelfLatencyCheck is a separate serial/method check; no fixed offset was subtracted.",
            },
            "csv_format": "semicolon-delimited, no header: sample;delay_us;running_mean_us;running_population_std_us",
        }
        json_path.write_text(json.dumps(results, indent=2), encoding="utf-8")

        print("\nTestergebnisse (alle gültigen Messungen, ohne Offset-Abzug und ohne Ausreißerfilter):")
        print(f"Messungen:          {len(delays_us)}")
        print(f"Minimum:            {np.min(delays_ms):.3f} ms")
        print(f"Mittelwert:         {np.mean(delays_ms):.3f} ms")
        print(f"Maximum:            {np.max(delays_ms):.3f} ms")
        print(f"Standardabweichung: {np.std(delays_ms, ddof=0):.3f} ms")
        print(f"Timeouts:           {timeouts}")
        print("\nDateien gespeichert:")
        print(f"CSV:  {csv_path.resolve()}")
        print(f"JSON: {json_path.resolve()}")
        print("\nDie CSV hat dieselbe vier-spaltige Struktur wie deine XLAT-Datei.")

    finally:
        if ser is not None and ser.is_open:
            try:
                ser.write(UP_COMMAND.encode("ascii"))
                ser.flush()
            except Exception:
                pass
            ser.close()
        listener.stop()


if __name__ == "__main__":
    try:
        main()
    except KeyboardInterrupt:
        print("\nMessung durch Benutzer abgebrochen.")
    except Exception as exc:
        print(f"\nFEHLER: {exc}")
        raise
