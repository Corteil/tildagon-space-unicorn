# Programs the Space Unicorn hexpansion EEPROM (ST M24256E, 256 Kbit / 32 KB)
# with the hexpansion header and a fresh LittleFS partition, ready for the
# resident app to be copied to /hexpansion/app.mpy.
#
# Based on the scripts in the badge-2024-software repo and the GPS hexpansion's
# prepare_eeprom.py.

from machine import I2C
from system.hexpansion.header import HexpansionHeader, write_header
from system.hexpansion.util import (
    detect_eeprom_addr,
    get_hexpansion_block_devices,
    read_hexpansion_header,
)
import vfs
import os


# Set up i2c
port = 2  # <<-- Customise to the port the Space Unicorn is plugged into!
i2c = I2C(port)

# Detect eeprom address (M24256E uses 2-byte addressing; detect handles addr_len)
addr, addr_len = detect_eeprom_addr(i2c)
print(f"Detected eeprom at {hex(addr)} (addr_len={addr_len})")

header = HexpansionHeader(
    manifest_version="2024",
    fs_offset=32,
    eeprom_page_size=64,       # M24256E page = 64 bytes
    eeprom_total_size=32768,   # 256 Kbit = 32 KB
    vid=0x1969,                # Corteil
    pid=0x5355,                # "SU" — Space Unicorn
    unique_id=0,
    friendly_name="Space Unicorn",
)

# Write and read back header
write_header(
    port, header, addr=addr, addr_len=addr_len, page_size=header.eeprom_page_size
)
header = read_hexpansion_header(i2c, addr, set_read_addr=True, addr_len=addr_len)
if header is None:
    raise RuntimeError(f"Failed to read back hexpansion header for hexpansion {port}")

# Get block devices and make a fresh filesystem
try:
    eep, partition = get_hexpansion_block_devices(i2c, header, addr, addr_len=addr_len)
    vfs.VfsLfs2.mkfs(partition)
except Exception as e:
    raise RuntimeError(f"Failed to get block devices for hexpansion {port}: {e}")

mountpoint = "/hexpansion"
try:
    vfs.mount(partition, mountpoint)
except Exception as e:
    raise RuntimeError(f"Failed to mount partition for hexpansion {port}: {e}")

print(f"Mounted hexpansion {port} at {mountpoint}")

# Remove any pre-existing files
for f in os.listdir(mountpoint):
    os.remove(f"{mountpoint}/{f}")

print("EEPROM ready — now copy app.mpy to /hexpansion/app.mpy")
