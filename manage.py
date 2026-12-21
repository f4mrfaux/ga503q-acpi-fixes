#!/usr/bin/env python3
"""Install, check, and remove the GA503Q DSDT override. Run as root.

    manage.py install     build from the live firmware DSDT, install, regenerate grub.cfg
    manage.py guard       boot-time check (run by ga503q-acpi-guard.service)
    manage.py status
    manage.py uninstall   remove override + guard, regenerate grub.cfg

The override bakes in addresses the firmware patches into the DSDT at boot. The guard
fingerprints everything those patches depend on that Linux can still read once the
override is active: every other ACPI table, the firmware memory map, and the BIOS
version/date. On a mismatch it disarms the override (replaces it with an empty cpio,
so the boot entry stays valid) and logs an error. Then reboot and run `install` again.

It cannot catch a change before the first boot after it, e.g. a RAM swap or a BIOS
setting change while powered off. Run `uninstall` before flashing a BIOS or changing
RAM, and re-run `install` afterwards.
"""
import glob
import hashlib
import os
import re
import shutil
import subprocess
import sys
import syslog

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import build_override  # noqa: E402

TABLES = "/sys/firmware/acpi/tables"
STATE = "/var/lib/ga503q-acpi"
BOOT_CPIO = "/boot/acpi-override-ga503q.cpio"
GRUB_DEFAULT = "/etc/default/grub"
GRUB_KEY = "GRUB_EARLY_INITRD_LINUX_CUSTOM"
UNIT = "/etc/systemd/system/ga503q-acpi-guard.service"
UNIT_TEXT = """[Unit]
Description=Disarm the GA503Q DSDT override if the firmware state changed
After=local-fs.target

[Service]
Type=oneshot
ExecStart=/usr/local/lib/ga503q-acpi/manage.py guard

[Install]
WantedBy=multi-user.target
"""


def log(msg, err=False):
    print(msg, file=sys.stderr if err else sys.stdout)
    syslog.syslog(syslog.LOG_ERR if err else syslog.LOG_INFO, msg)


def read(path):
    with open(path, "rb") as f:
        return f.read()


def fingerprint():
    h = hashlib.sha256()
    for p in sorted(glob.glob(f"{TABLES}/*")) + sorted(glob.glob(f"{TABLES}/dynamic/*")):
        if os.path.isfile(p) and os.path.basename(p) != "DSDT":
            h.update(p.encode() + b"\0" + read(p))
    for p in sorted(glob.glob("/sys/firmware/memmap/*/*")):
        h.update(p.encode() + b"\0" + read(p))
    for k in ("bios_vendor", "bios_version", "bios_date", "board_name"):
        h.update(read(f"/sys/class/dmi/id/{k}"))
    return h.hexdigest()


def override_active():
    return b"\x14\x09XS0W" in read(f"{TABLES}/DSDT")


def grub_set(value):
    text = read(GRUB_DEFAULT).decode()
    line = f'{GRUB_KEY}="{value}"'
    if re.search(rf"^#?\s*{GRUB_KEY}=.*$", text, re.M):
        new = re.sub(rf"^#?\s*{GRUB_KEY}=.*$", line, text, count=1, flags=re.M)
    else:
        new = text.rstrip("\n") + "\n" + line + "\n"
    if new != text:
        shutil.copy2(GRUB_DEFAULT, f"{STATE}/grub.default.bak")
        with open(GRUB_DEFAULT, "w") as f:
            f.write(new)
    subprocess.run(["grub-mkconfig", "-o", "/boot/grub/grub.cfg"], check=True)


def install():
    if override_active():
        sys.exit("override is already active; boot without it (uninstall + reboot) to rebuild")
    text = read(GRUB_DEFAULT).decode()
    m = re.search(rf'^{GRUB_KEY}="(.*)"', text, re.M)
    if m and m.group(1) not in ("", os.path.basename(BOOT_CPIO)):
        sys.exit(f"{GRUB_KEY} already set to {m.group(1)!r}; refusing to overwrite it")

    os.makedirs(STATE, exist_ok=True)
    firmware = read(f"{TABLES}/DSDT")
    new, sites, rev = build_override.patch(firmware)
    with open(f"{STATE}/dsdt-firmware.dat", "wb") as f:
        f.write(firmware)
    with open(f"{STATE}/DSDT.aml", "wb") as f:
        f.write(new)
    cpio = build_override.newc_cpio([
        ("kernel", None), ("kernel/firmware", None), ("kernel/firmware/acpi", None),
        ("kernel/firmware/acpi/DSDT.aml", new)])
    tmp = BOOT_CPIO + ".new"
    with open(tmp, "wb") as f:
        f.write(cpio)
    os.replace(tmp, BOOT_CPIO)
    with open(f"{STATE}/fingerprint", "w") as f:
        f.write(fingerprint() + "\n")

    with open(UNIT, "w") as f:
        f.write(UNIT_TEXT)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "ga503q-acpi-guard.service"], check=True)
    grub_set(os.path.basename(BOOT_CPIO))
    log(f"installed: _S0W->XS0W at {[hex(s) for s in sites]}, "
        f"rev 0x{rev:08x}->0x{rev + 1:08x}. Reboot to apply.")


def disarm(reason):
    with open(BOOT_CPIO + ".new", "wb") as f:
        f.write(build_override.newc_cpio([]))
    os.replace(BOOT_CPIO + ".new", BOOT_CPIO)
    log(f"ga503q-acpi: override DISARMED ({reason}). Reboot, then run "
        f"'manage.py install' to rebuild it for the current firmware.", err=True)


def guard():
    if not os.path.exists(f"{STATE}/fingerprint") or not os.path.exists(BOOT_CPIO):
        return
    saved = read(f"{STATE}/fingerprint").decode().strip()
    if saved != fingerprint():
        disarm("firmware tables, memory map or BIOS changed since install")
        return
    if override_active():
        if read(f"{TABLES}/DSDT") != read(f"{STATE}/DSDT.aml"):
            disarm("active DSDT does not match the one installed")
        else:
            log("ga503q-acpi: override active and firmware fingerprint unchanged")


def status():
    print("override active in running kernel:", override_active())
    print("boot cpio:", BOOT_CPIO if os.path.exists(BOOT_CPIO) else "absent")
    if os.path.exists(f"{STATE}/fingerprint"):
        ok = read(f"{STATE}/fingerprint").decode().strip() == fingerprint()
        print("firmware fingerprint matches install:", ok)


def uninstall():
    subprocess.run(["systemctl", "disable", "ga503q-acpi-guard.service"], check=False)
    for p in (UNIT, BOOT_CPIO, f"{STATE}/fingerprint"):
        if os.path.exists(p):
            os.remove(p)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    grub_set("")
    log("uninstalled. Reboot to load the firmware DSDT again.")


if __name__ == "__main__":
    cmds = {"install": install, "guard": guard, "status": status, "uninstall": uninstall}
    if len(sys.argv) != 2 or sys.argv[1] not in cmds:
        sys.exit(__doc__)
    if os.geteuid() != 0:
        sys.exit("run as root")
    cmds[sys.argv[1]]()
