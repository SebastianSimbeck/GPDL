import time
import serial
from serial.tools import list_ports
from colorama import Fore, Back, Style
import json
import requests
import webbrowser
import platform
import numpy as np
import uuid
from tqdm import tqdm
import pygame
from pygame.locals import *
import random
import string

ver = "3.0.9.5"  # Updated version
repeat = 1000
max_pause = 33
stick_treshold = 0.99  # Threshold for detecting valid axis values

# Initialize pygame
pygame.init()

# Create window for mouse input detection
pygame.display.set_mode((500, 150))
pygame.display.set_caption("GPDL Mouse Latency Tester")

# Print welcome messages
print(f" ")
print(f" ")
print("   ██████╗ ██████╗ ██████╗ " + Fore.LIGHTRED_EX + "██╗     " + Fore.RESET + "")
print("  ██╔════╝ ██╔══██╗██╔══██╗" + Fore.LIGHTRED_EX + "██║     " + Fore.RESET + Fore.LIGHTRED_EX + "    " + "Gamepad Latency Tester" + Fore.RESET + " " + ver)
print("  ██║  ███╗██████╔╝██║  ██║" + Fore.LIGHTRED_EX + "██║     " + Fore.RESET + "    Website: https://gamepadla.com")
print("  ██║   ██║██╔═══╝ ██║  ██║" + Fore.LIGHTRED_EX + "██║     " + Fore.RESET + "    Author: John Punch")
print("  ╚██████╔╝██║     ██████╔╝" + Fore.LIGHTRED_EX + "███████╗" + Fore.RESET + "")
print("   ╚═════╝ ╚═╝     ╚═════╝ " + Fore.LIGHTRED_EX + "╚══════╝" + Fore.RESET + "")
print(f" ")
print(f" ")

# Display credits and links
print(f"Credits:")
print(f"My Reddit page: https://reddit.com/user/JohnnyPunch")
print(f"Support Me: https://ko-fi.com/gamepadla")
print(f"Guide to using GPDL: https://gamepadla.com/gpdl-tester-guide.pdl")
print("\033[33mDon't forget to update the firmware of GPDL device! https://gamepadla.com/updating-gpdl-firmware.pdl\033[0m")
print(f"---")

def connect_to_com_port(port, baud_rate=115200, max_attempts=5):
    attempts = 0
    while attempts < max_attempts:
        try:
            ser = serial.Serial(port, baud_rate)
            print(f"\033[32mSuccessfully connected to {port}\033[0m")
            return ser
        except serial.SerialException as e:
            attempts += 1
            print(f"\033[31mAttempt {attempts}/{max_attempts}: Error opening {port}: {e}\033[0m")
            if attempts < max_attempts:
                print(f"Retrying in 5 seconds...")
                time.sleep(5)
            else:
                print(f"\033[31mFailed to connect after {max_attempts} attempts. Exiting.\033[0m")
                exit(1)

# Short ID Generation
def generate_short_id(length=12):
    characters = string.ascii_letters + string.digits
    return ''.join(random.choice(characters) for _ in range(length))

# List available COM ports
available_ports = [port.device for port in list_ports.comports()]

if not available_ports:
    print(" ")
    print("\033[31mNo COM ports found!\033[0m")
    input("Press Enter to exit...")
    exit(1)

print(" ")
print("Available COM ports:")
for i, port in enumerate(available_ports):
    port_name = list_ports.comports()[i].description
    print(f"{i + 1} - {port_name}")

if len(available_ports) == 1:
    port = available_ports[0]
    print(f"\033[32mOnly one COM port found. Automatically selected: {port}\033[0m")
else:
    port_num = int(input("Enter the COM port number for GPDL: ")) - 1
    try:
        port = available_ports[port_num]
    except IndexError:
        print("\033[31mInvalid COM port number. Exiting.\033[0m")
        time.sleep(5)
        exit()

# Connect to the specified COM port with retry logic
try:
    ser = connect_to_com_port(port)
except Exception as e:
    print(f"\033[31mUnexpected error: {e}\033[0m")
    exit(1)

# Mouse button test configuration

button_pin = 2
down = "L"
up = "H"
method = "STM32-MOUSE"

test_type = "1"

# Send button_pin to Arduino
ser.write(f"{button_pin}\n".encode())

# Inform user and start the test
print("\nThe test will begin in 2 seconds...")
print("\033[33mIf the bar does not progress, try swapping the contacts.\033[0m")
time.sleep(2)

counter = 0
delays = []
prev_button_state = False
invalid_test = False  # Track if the test is invalid

# Function to filter outliers from an array
def filter_outliers(array):
    lower_quantile = 0.02
    upper_quantile = 0.995
    sorted_array = sorted(array)
    lower_index = int(len(sorted_array) * lower_quantile)
    upper_index = int(len(sorted_array) * upper_quantile)
    return sorted_array[lower_index:upper_index + 1]

# Function to read mouse button state
def read_mouse_button():
    for event in pygame.event.get():

        if event.type == pygame.QUIT:
            raise KeyboardInterrupt

        if event.type == pygame.MOUSEBUTTONDOWN:
            if event.button == 1:
                return True

    return False

# # Function to read gamepad stick axis state
# def read_gamepad_axis(joystick):
#     for event in pygame.event.get():
#         if event.type == JOYAXISMOTION and event.joy == joystick.get_id():
#             stick_axes = [joystick.get_axis(i) for i in stick_axes_indices]
#             if any(stick_treshold <= value <= 1 for value in stick_axes) or any(-1 <= value <= -stick_treshold for value in stick_axes):
#                 return True
#     return False

# Function to sleep for specified milliseconds
def sleep_ms(milliseconds):
    seconds = milliseconds / 1000.0
    if seconds < 0:
        seconds = 0
    time.sleep(seconds)

# Initial button press and release for calibration
sleep_ms(2000)
ser.write(str(down).encode())
sleep_ms(100)
ser.write(str(up).encode())
sleep_ms(1000)
pygame.event.clear()

# Initialize progress bar for the test
with tqdm(total=repeat, ncols=76, bar_format='{l_bar}{bar} | {postfix[0]}', dynamic_ncols=False, postfix=[0]) as pbar:
    while counter < repeat:
        ser.write(str(down).encode())
        
        start = time.perf_counter()
        while True:
            current_time = time.perf_counter()
            elapsed_time = (current_time - start) * 1000
            button_state = read_mouse_button()
            
            if button_state:
                end = time.perf_counter()
                delay = (end - start) * 1000
                ser.write(str(up).encode())

                # if test_type in ['2', '3']:  # Only for stick test
                #     # Get current stick position for detection
                #     stick_position_x = joystick.get_axis(stick_axes_indices[0])  # X axis
                #     stick_position_y = joystick.get_axis(stick_axes_indices[1])  # Y axis

                #     # Round the values for display
                #     stick_position_x_rounded = round(stick_position_x, 2)
                #     stick_position_y_rounded = round(stick_position_y, 2)

                #     # Check if both positive and negative X detected using threshold
                #     if stick_position_x_rounded >= stick_treshold:
                #         positive_x_detected = True
                #     elif stick_position_x_rounded <= -stick_treshold:
                #         negative_x_detected = True

                #     # If both positive and negative X detected, mark test as invalid
                #     if positive_x_detected and negative_x_detected:
                #         invalid_test = True
                #         pbar.bar_format = '{l_bar}{bar} ' + Fore.RED + '| {postfix[0]}' + Fore.RESET  # Change progress bar color to red

                # # Low latency fix
                # if delay < 0.02:
                #     delay = 0.5

                # Record delays within valid range
                if delay < 150:
                    delays.append(delay)
                    
                # Update progress bar for button or stick test
                    pbar.postfix[0] = "{:05.2f} ms".format(delay)

                    pbar.update(1)
                    counter += 1

                # Randomized waiting time between measurements
                wait_ms = 200 + random.uniform(0, 200)
                sleep_ms(wait_ms)
                break

            # Abort if no response within 400 ms
            if elapsed_time > 400:
                ser.write(str(up).encode())
                sleep_ms(100)
                break

            sleep_ms(1)

# Perform statistical analysis on recorded delays
str_of_numbers = ', '.join(map(str, delays))

if not delays:
    print("No valid measurements recorded!")
    ser.close()
    pygame.quit()
    exit(1)

delay_list = filter_outliers(delays)

filteredMin = min(delay_list)
filteredMax = max(delay_list)
filteredAverage = np.mean(delay_list)
filteredAverage_rounded = round(filteredAverage, 2)

polling_rate = round(1000 / filteredAverage, 2)
jitter = np.std(delay_list)
jitter = round(jitter, 2)

# Retrieve OS information
os_name = platform.system()
uname = platform.uname()
os_version = uname.version

# Display test results
print(f" ")
print(f"\033[1mTest results:\033[0m")
# if test_type in ['2', '3']:  # Only for stick tests
#     print("\033[33mWARNING: Tests of stick latency using this method may be inaccurate because GPDL provides programmatic rather than analog stick movement.\033[0m")
#     print(f" ")
# print(f"------------------------------------------")
# print(f"OS:                 {os_name} {os_version}")
# print(f"Input device:       Mouse (Left Button)")
# print(f"Test type:          Mouse Left Button")
# if test_type == '2':
#     print(f"Stick threshold:    {stick_treshold}")
print(f" ")
print(f"Minimal latency:    {filteredMin} ms")
print(f"Average latency:    {filteredAverage_rounded} ms")
print(f"Maximum latency:    {filteredMax} ms")
print(f" ")
print(f"Jitter:             {jitter} ms")
print(f"------------------------------------------")
print(f" ")

# # Check if test is invalid due to both positive and negative X detections
# if invalid_test:
#     print(Fore.RED + "\nWarning: The test detected input on both positive and negative X axes, which indicates improper wiring. The test is not valid." + Fore.RESET)
#     print("\033[31mTest results cannot be submitted to the server.\033[0m")
#     # Prompt user to quit
#     input("Press Enter to exit...")
#     exit(1)

# # Block submission for STICK W/O Resistor test
# if test_type == '2':
#     print(f" ")
#     print("\033[33mWARNING: This test is deprecated and inaccurate due to different stick technologies.\033[0m")
#     print("\033[33mFor accurate stick testing, please use the Prometheus 82 tester.\033[0m")
#     print("\033[31mThese results cannot be submitted to Gamepadla.\033[0m")
#     input("Press Enter to exit...")
#     exit(0)

# Перехід на gamepadla.com (go to gamepadla.com)
# Prepare local mouse test results

data = {
    "version": ver,
    "date": time.strftime("%Y-%m-%d %H:%M:%S"),
    "device": "Mouse",
    "button": "Left",
    "os": os_name,
    "os_version": os_version,
    "samples": len(delays),
    "min_latency_ms": filteredMin,
    "average_latency_ms": filteredAverage_rounded,
    "max_latency_ms": filteredMax,
    "jitter_ms": jitter,
    "raw_delays_ms": delays
}

# Save mouse test data locally
with open('mouse_test_data.json', 'w') as outfile:
    json.dump(data, outfile, indent=4)

print("Mouse test data saved successfully.")

# Close the serial connection
ser.close()

# Prompt user to quit
input("Press Enter to exit...")
exit(0)