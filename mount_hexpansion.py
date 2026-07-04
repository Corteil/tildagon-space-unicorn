# Mounts the Space Unicorn hexpansion EEPROM filesystem at /hexpansion WITHOUT
# reformatting it (unlike prepare_eeprom.py). Use to copy app.mpy onto an
# already-prepared EEPROM:
#
#   mpremote connect COMxx run mount_hexpansion.py + fs cp app.mpy :/hexpansion/app.mpy + fs ls :/hexpansion

from machine import I2C
from system.hexpansion.util import (
    detect_eeprom_addr,
    get_hexpansion_block_devices,
    read_hexpansion_header,
)
import vfs

port = 2  # <<-- Customise to the port the Space Unicorn is plugged into!
i2c = I2C(port)

addr, addr_len = detect_eeprom_addr(i2c)
header = read_hexpansion_header(i2c, addr, set_read_addr=True, addr_len=addr_len)
eep, partition = get_hexpansion_block_devices(i2c, header, addr, addr_len=addr_len)

try:
    vfs.umount("/hexpansion")
except Exception:
    pass
vfs.mount(partition, "/hexpansion")
print("Mounted hexpansion (port {}) at /hexpansion".format(port))
