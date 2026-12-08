import subprocess
import serial.tools.list_ports
import sys
import io
import contextlib
import json
import os
import re
import time
import threading
import shutil
from datetime import datetime, timedelta
import webbrowser
import urllib.parse
from pynput import keyboard
import meshtastic
import argparse
import platform
import asyncio
from bleak import BleakScanner
from bt_info import scan_bluetooth_devices, display_devices, get_user_selection, run_meshtastic_info

from pyfiglet import Figlet

from meshtastic.serial_interface import SerialInterface
from K3ANO_NewNodes.meshtastic_utils import (
    find_meshtastic_port,
    get_nodes_info,
    load_existing_nodes,
    load_traceroute_log_nodes,
    issue_traceroute,
    save_node,
    sendMsg,
    update_welcome_message,
    load_settings,
)
from colorama import init, Fore, Style

init()
############################################################################################################
# the magic sauce: https://www.perplexity.ai/search/why-does-past-here-throw-a-fil-q_Y1jRibQyy8mJfmMHjcsA  #
############################################################################################################
yourInviteString = "https://discord.gg/cpDFj345"  # Update this or you'll be sending MY NAME to everyone!
welcomeMsg = f"Welcome to the mesh! Join us on the AustinMesh discord chat: {yourInviteString}"
NODE_FILE = os.path.join(os.path.dirname(__file__), "K3ANO_NewNodes", "nodes.txt")
LOG_FILE = os.path.join(os.path.dirname(__file__), "K3ANO_NewNodes", "traceroute_log.txt")
sleepSeconds = 60
port = ""
python_executable = sys.executable
input_active = True
countdown_active = True
remaining_time = 0
current_window_title = ""

PYGETWINDOW_AVAILABLE = False
XLIB_AVAILABLE = False
WINSOUND_AVAILABLE = False

if platform.system() == "Windows":
    try:
        import pygetwindow as gw
        PYGETWINDOW_AVAILABLE = True
    except ImportError:
        pass
    try:
        import winsound
        WINSOUND_AVAILABLE = True
    except ImportError:
        pass
elif platform.system() == "Linux":
    try:
        from Xlib import X, display, Xatom, error
        import Xlib.protocol.event
        XLIB_AVAILABLE = True
    except ImportError:
        pass

if platform.system() == "Windows":
    import win32gui


def parse_arguments():
    parser = argparse.ArgumentParser(description="Radio connection setup")

    parser.add_argument(
        "--p",
        nargs=2,
        metavar=("type", "value"),
        help="Port connection type and value. Ex --p c COM9 OR --p c /dev/ttyACM0 or --p i 192.168.1.87",
    )
    parser.add_argument("--m", action="store_true", help="Use message from settings.json file")
    parser.add_argument("--v", action="store_true", help="Enable verbose output (full debug and node scan logs)")
    parser.add_argument(
        "--nn",
        action="store_true",
        help="Output only new nodes found since this run began, including traceroute status",
    )
    parser.add_argument("--q", action="store_true", help="Quiet mode: run without audible new-node beeps")

    args = parser.parse_args()

    parsed_port = None
    verbose = bool(args.v)
    useSettingsMsg = bool(args.m)
    showNewNodes = bool(args.nn)
    quiet = bool(args.q)

    if args.p:
        connection_type, connection_value = args.p
        if connection_type == "i":
            parsed_port = f"--host {connection_value}"
        elif connection_type == "c":
            parsed_port = connection_value
        else:
            print(f"Invalid connection type: {connection_type}")
            sys.exit(1)

    return parsed_port, verbose, useSettingsMsg, showNewNodes, quiet


def vprint(verbose, *args, **kwargs):
    """Print only when --v is enabled."""
    if verbose:
        print(*args, **kwargs)


def run_with_verbosity(verbose, func, *args, **kwargs):
    """Suppress utility stdout unless --v is enabled."""
    if verbose:
        return func(*args, **kwargs)
    with contextlib.redirect_stdout(io.StringIO()):
        return func(*args, **kwargs)


def play_new_node_beep(quiet=False):
    """Play an audible triple-beep ('deet deet deet') unless --q is set."""
    if quiet:
        return

    def _beep_worker():
        try:
            if WINSOUND_AVAILABLE:
                for i in range(3):
                    winsound.Beep(1400, 85)
                    if i < 2:
                        time.sleep(0.05)
            else:
                for i in range(3):
                    sys.stdout.write("\a")
                    sys.stdout.flush()
                    if i < 2:
                        time.sleep(0.12)
        except Exception:
            pass

    threading.Thread(target=_beep_worker, daemon=True).start()


def get_python_command():
    if sys.executable:
        return sys.executable
    version_info = sys.version_info
    python_command = "python3" if version_info.major == 3 else "python"
    if shutil.which(python_command) is None:
        alternative = "python" if python_command == "python3" else "python3"
        python_command = alternative if shutil.which(alternative) is not None else "python"
    return python_command


def get_nodes():
    """Fetch the current node list from the Meshtastic device."""
    try:
        global python_executable
        python_executable = get_python_command()

        command = [python_executable, "-m", "meshtastic", "--port", port, "--info"]
        result = subprocess.run(command, check=True, text=True, capture_output=True)

        nodes = {}
        node_pattern = re.compile(r'\"!(\w+)\":\s*{')

        for line in result.stdout.splitlines():
            match = node_pattern.search(line)
            if match:
                node_id = f"!{match.group(1)}"
                nodes[node_id] = {}
        return nodes.keys()

    except subprocess.CalledProcessError as e:
        print(f"Error fetching nodes: {e.stderr}")
        return []


def get_clickable_path(file_name):
    cwd = os.getcwd()
    full_path = os.path.join(cwd, file_name)
    return urllib.parse.urljoin("file:", urllib.request.pathname2url(full_path))


sleeping = True


def get_color_code(value, max_value):
    colors = [Fore.RED, Fore.YELLOW, Fore.YELLOW, Fore.GREEN, Fore.CYAN, Fore.BLUE, Fore.MAGENTA]
    index = min(int(value / max_value * (len(colors) - 1)), len(colors) - 1)
    return colors[index]


def countdown_display(duration):
    global countdown_active
    start_time = time.time()
    max_remaining = duration
    while countdown_active and time.time() - start_time < duration:
        remaining = int(duration - (time.time() - start_time))
        print(f"\r{' ' * 80}", end="", flush=True)
        color = get_color_code(remaining, max_remaining)
        print(
            f"\r{Fore.YELLOW}{Style.BRIGHT}Press {Fore.GREEN}'L'{Fore.YELLOW} for TRACE log, "
            f"{Fore.GREEN}'N'{Fore.YELLOW} for NODES, or {Fore.GREEN}'Q'{Fore.YELLOW} to quit."
            f"{Style.RESET_ALL} Continue in {color}{remaining:3d}{Style.RESET_ALL} seconds",
            end="",
            flush=True,
        )
        time.sleep(0.1)


def get_active_window():
    system = platform.system()
    if system == "Windows":
        if PYGETWINDOW_AVAILABLE:
            return gw.getActiveWindow()
        return None
    elif system == "Linux":
        if XLIB_AVAILABLE:
            d = display.Display()
            root = d.screen().root
            active_window = root.get_full_property(d.intern_atom("_NET_ACTIVE_WINDOW"), X.AnyPropertyType)
            if active_window:
                window = d.create_resource_object("window", active_window.value[0])
                return d, window
        return None
    return None


def set_window_name(display_window, new_name, verbose=False):
    system = platform.system()
    if system == "Windows":
        if PYGETWINDOW_AVAILABLE:
            try:
                hwnd = display_window._hWnd
                original_title = win32gui.GetWindowText(hwnd)
                vprint(verbose, f"Original window title: {original_title}")
                win32gui.SetWindowText(hwnd, new_name)
                time.sleep(0.2)
                updated_title = win32gui.GetWindowText(hwnd)
                vprint(verbose, f"Updated window title: {updated_title}")
                if updated_title == new_name:
                    vprint(verbose, "Window title successfully updated.")
                else:
                    vprint(verbose, "Window title did not update as expected.")
            except AttributeError:
                vprint(verbose, "Error: Unable to set window title. The window object doesn't have a '_hWnd' attribute.")
            except Exception as e:
                vprint(verbose, f"Error setting window title: {str(e)}")
        else:
            vprint(verbose, "pygetwindow is not available. Unable to set window name.")
    elif system == "Linux":
        if isinstance(display_window, str):
            try:
                subprocess.run(["xdotool", "getactivewindow", "set_window", "--name", new_name], check=True)
                vprint(verbose, f"Attempted to set window name to: {new_name}")
            except (subprocess.CalledProcessError, FileNotFoundError) as e:
                vprint(verbose, f"Error using xdotool: {e}")
        elif XLIB_AVAILABLE:
            try:
                if isinstance(display_window, (list, tuple)) and len(display_window) == 2:
                    d, window = display_window
                elif hasattr(display_window, "display") and hasattr(display_window, "window"):
                    d, window = display_window.display, display_window.window
                else:
                    raise ValueError(f"Unsupported display_window structure: {display_window}")

                window.change_property(
                    d.intern_atom("_NET_WM_NAME"),
                    d.intern_atom("UTF8_STRING"),
                    8,
                    new_name.encode("utf-8"),
                )
                d.flush()
                vprint(verbose, f"Attempted to set window name to: {new_name}")
            except Exception as e:
                vprint(verbose, f"Error setting window name: {str(e)}")


def update_window_title():
    global current_window_title, input_active
    while input_active:
        current_window_title = get_active_window()
        time.sleep(0.5)


def get_window_title(window):
    if window is None:
        return ""
    system = platform.system()
    if system == "Windows":
        return window.title
    elif system == "Linux":
        d, w = window
        return w.get_wm_name()
    return ""


def handle_user_input(duration):
    global input_active, countdown_active
    input_active = True
    countdown_active = True

    def on_press(key):
        global input_active, countdown_active
        try:
            active_window = get_active_window()
            window_title = get_window_title(active_window)

            if hasattr(key, "char") and key.char is not None:
                if "K3ANO" in window_title:
                    if key.char.lower() == "l":
                        webbrowser.open(get_clickable_path(LOG_FILE))
                        print("\rOpening TRACE log file...", end="", flush=True)
                    elif key.char.lower() == "n":
                        webbrowser.open(get_clickable_path(NODE_FILE))
                        print("\rOpening NODES log file...", end="", flush=True)
                    elif key.char.lower() == "q":
                        print("\rExiting user input handling.", end="", flush=True)
                        input_active = False
                        countdown_active = False
                        return False
        except Exception as e:
            print(f"Error handling key press: {e}")

    listener = keyboard.Listener(on_press=on_press)
    listener.start()

    start_time = time.time()
    while input_active and countdown_active:
        elapsed_time = time.time() - start_time
        if max(0, duration - elapsed_time) == 0:
            break
        time.sleep(0.1)

    countdown_active = False
    listener.stop()


def format_new_node_line(entry):
    """Format a single line summarizing a session new node and its traceroute result."""
    name_parts = []
    if entry.get("long_name"):
        name_parts.append(entry["long_name"])
    if entry.get("short_name") and entry.get("short_name") != entry.get("long_name"):
        name_parts.append(entry["short_name"])
    name_str = f" ({' / '.join(name_parts)})" if name_parts else ""

    if entry.get("traceroute_ok"):
        tr_flag = f"{Fore.GREEN}{Style.BRIGHT}SUCCESS{Style.RESET_ALL}"
    else:
        tr_flag = f"{Fore.RED}{Style.BRIGHT}FAILED{Style.RESET_ALL}"

    return (
        f"  [{entry['detected_at']}] "
        f"{Fore.CYAN}{Style.BRIGHT}{entry['node_id']}{Style.RESET_ALL}{name_str} "
        f"| Traceroute: {tr_flag}"
    )


def display_session_new_nodes(session_new_nodes, session_started_at):
    """Redisplay all new nodes discovered since this run began."""
    print(
        f"\n{Fore.CYAN}{Style.BRIGHT}=== New Nodes Found Since Run Started "
        f"({session_started_at}) [{len(session_new_nodes)} total] ==={Style.RESET_ALL}"
    )
    if not session_new_nodes:
        print("  (No new nodes found yet in this session)")
    else:
        for entry in session_new_nodes:
            print(format_new_node_line(entry))


async def main():
    global port, welcomeMsg, NODE_FILE, LOG_FILE, input_active, countdown_active, sleepSeconds

    threading.Thread(target=update_window_title, daemon=True).start()

    port, verbose, useSettingsMsg, showNewNodes, quiet = parse_arguments()
    vprint(verbose, f"Port: {port}")
    vprint(verbose, f"Verbose: {verbose}")
    vprint(verbose, f"Quiet: {quiet}")

    sleep_seconds = sleepSeconds
    session_started_at = datetime.now().strftime("%Y-%m-%d %H:%M:%S")
    session_new_nodes = []

    new_name = "K3ANO: newNodes Welcome to AustinMESH"
    active_window = get_active_window()
    if active_window:
        set_window_name(active_window, new_name, verbose=verbose)
        vprint(verbose, f"Attempted to set window name to: {new_name}")
    else:
        vprint(verbose, "Could not get active window")

    if verbose:
        f = Figlet(font="slant")
        text_k3ano = f.renderText("K 3 A N O")
        text_austinmesh = f.renderText("AUSTINMESH")
        text_org = f.renderText(" . o r g  ")

        print(Fore.RED + Style.DIM + text_k3ano)
        print(Fore.YELLOW + Style.DIM + text_austinmesh)
        print(Fore.YELLOW + Style.DIM + text_org)

    if not useSettingsMsg:
        settings = load_settings()
        welcome_message = settings.get("welcome_message", welcomeMsg)
        print(f"Using:  {welcome_message}")
        change = input("Do you want to change the above welcome message? (y/n): ").strip().lower()
        update_welcome_message(change)
        settings = load_settings()
        welcome_message = settings.get("welcome_message", welcomeMsg)
    else:
        settings = load_settings()
        welcome_message = settings.get("welcome_message", welcomeMsg)
        vprint(verbose, f"Using:  {welcome_message}")

    if not port:
        connection_type = input("Is the Meshtastic device connected via USB (C), IP (I), BT (B)? ").strip().lower()

        if connection_type == "c":
            port = find_meshtastic_port()
        elif connection_type == "i":
            ip_address = input("Enter the IP address of the Meshtastic device: ")
            port = f"--host {ip_address}"
        elif connection_type == "b":
            devices = await scan_bluetooth_devices()
            display_devices(devices)

            if not devices:
                return

            selected_device = get_user_selection(devices)
            print(f"Selected device: Address: {selected_device.address}, Name: {selected_device.name or 'Unknown'}")

            input("Please ensure the device is paired on your computer. Press Enter to continue...")
            time.sleep(2)

            run_meshtastic_info(selected_device.address)
            port = f"--ble {selected_device.address}"
        else:
            print("Invalid input. Please enter 'C' for USB, 'I' for IP, 'B' for Bluetooth.")
            return None

        if port is None:
            print("No Meshtastic device found. Please check the connection.")
            return None

    vprint(verbose, f"Meshtastic device found?: {port}")

    connection_string = (
        f"--host {port[7:]}"
        if port.startswith("--host")
        else f"{port}"
        if port.startswith("--ble")
        else f"--port {port}"
    )
    vprint(verbose, f"connection_string = {connection_string}")

    while True:
        current_time = datetime.now()
        vprint(verbose, f"Current time: {current_time.strftime('%Y-%m-%d %H:%M:%S')}")
        vprint(verbose, f"Current welcome message: {welcome_message}")
        input_active = True

        nodes_info = run_with_verbosity(verbose, get_nodes_info, connection_string)

        if nodes_info is not None:
            existing_nodes = load_existing_nodes()
            traceroute_log_nodes = load_traceroute_log_nodes()

            for node in nodes_info.get("nodes", []):
                node_id = node.get("id")
                last_heard = node.get("lastHeard")
                user = node.get("user")
                deviceMetrics = node.get("deviceMetrics")

                if last_heard:
                    last_heard_time = datetime.fromtimestamp(last_heard)
                    time_since_last_heard = current_time - last_heard_time

                    vprint(
                        verbose,
                        f"{Fore.GREEN}Node {node_id} last heard {time_since_last_heard.total_seconds() / 3600:.2f} hours ago",
                    )
                    if time_since_last_heard <= timedelta(hours=2):
                        if node_id in traceroute_log_nodes:
                            vprint(verbose, f"{Fore.YELLOW}Skipping node {node_id} as it's already in the traceroute log.")
                        elif node_id not in existing_nodes:
                            vprint(verbose, f"New node detected: {node_id}")
                            play_new_node_beep(quiet)
                            traceroute_successful = bool(
                                run_with_verbosity(verbose, issue_traceroute, node_id, connection_string)
                            )
                            timestamp_str = current_time.strftime("%Y-%m-%d %H:%M:%S")
                            save_node(node_id, last_heard, user, deviceMetrics, timestamp_str)
                            run_with_verbosity(verbose, sendMsg, node_id, welcome_message, connection_string)

                            entry = {
                                "node_id": node_id,
                                "long_name": user.get("longName", "") if isinstance(user, dict) else "",
                                "short_name": user.get("shortName", "") if isinstance(user, dict) else "",
                                "detected_at": timestamp_str,
                                "traceroute_ok": traceroute_successful,
                            }
                            session_new_nodes.append(entry)

                            if not verbose and not showNewNodes:
                                print(format_new_node_line(entry))
                    else:
                        vprint(
                            verbose,
                            f"{Fore.WHITE}{Style.BRIGHT} Skipping node {node_id} as it hasn't been heard from in over 2 hours.",
                        )
                else:
                    vprint(verbose, f"{Fore.YELLOW}{Style.BRIGHT}No last heard time available for node {node_id}")
        else:
            print("Failed to retrieve nodes info. Retrying in next iteration.")

        if showNewNodes:
            display_session_new_nodes(session_new_nodes, session_started_at)

        vprint(verbose, f"{Fore.CYAN}{Style.BRIGHT}\033[4mNode file: {get_clickable_path(NODE_FILE)}\033[0m")
        vprint(verbose, f"{Fore.CYAN}{Style.BRIGHT}\033[4mTrace Log file: {get_clickable_path(LOG_FILE)}\033[0m")

        input_active = True
        countdown_active = True
        display_thread = threading.Thread(target=countdown_display, args=(sleep_seconds,), daemon=True)
        display_thread.start()

        handle_user_input(sleep_seconds)

        countdown_active = False
        display_thread.join()
        print()

        vprint(verbose, f"\nSleep time of {sleep_seconds} seconds is up. Continuing with the program.")


if __name__ == "__main__":
    asyncio.run(main())