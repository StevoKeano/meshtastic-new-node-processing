import subprocess, sys
from bleak import BleakScanner

async def scan_bluetooth_devices(timeout=5.0):
    print('Scanning for Bluetooth Low Energy devices...')
    return await BleakScanner.discover(timeout=timeout)

def display_devices(devices):
    if not devices:
        print('No Bluetooth devices found.')
        return
    for idx, dev in enumerate(devices, start=1):
        print(f'{idx}. {dev.name or "Unknown"} ({dev.address})')

def get_user_selection(devices):
    while True:
        choice = input(f'Select device (1-{len(devices)}): ').strip()
        if choice.isdigit() and 1 <= int(choice) <= len(devices):
            return devices[int(choice) - 1]
        print('Invalid selection.')

def run_meshtastic_info(address):
    res = subprocess.run([sys.executable, '-m', 'meshtastic', '--ble', address, '--info'])
    return res.returncode == 0
