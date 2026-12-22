#!/usr/bin/env python3
"""Install, check, and remove the GA503Q DSDT override. Run as root.

    manage.py snapshot                  record this boot's firmware fingerprint
    manage.py install --swak [--xhc]    build from the live DSDT, install, regenerate grub.cfg
    manage.py guard                     boot-time check (run by ga503q-acpi-guard.service)
    manage.py status
    manage.py uninstall                 remove override + guard, regenerate grub.cfg

The override bakes in addresses the firmware patches into the DSDT at boot, so it is
only valid while the firmware state it was built from is unchanged. The guard
fingerprints, component by component, what that state depends on and Linux can still
read once the override is active: the static ACPI tables (not the DSDT, and not tables
the firmware or OS rewrite per boot), the firmware memory map, and the BIOS
version/date. On a mismatch it logs which components changed, disarms the override
(replaces it with an empty cpio, so the boot entry stays valid) and retires the
fingerprint, so it trips once. Reboot, snapshot, and install again.

`install` refuses unless `snapshot` has been run on at least two different boots
(including the current one) and they agree. That proves the fingerprint is stable
across reboots before anything depends on it. Include a full power-off between them.

The guard cannot catch a change before the first boot after it (RAM swap or BIOS
setting change while powered off). Run `uninstall` before flashing a BIOS or changing
RAM, and install again afterwards.
"""
import argparse
import glob
import hashlib
import json
import os
import re
import shutil
import subprocess
import sys
import syslog
import time

sys.path.insert(0, os.path.dirname(os.path.realpath(__file__)))
import build_override  # noqa: E402

TABLES = "/sys/firmware/acpi/tables"
# DSDT: replaced by the override. FACS: live NVS (global lock, waking vector).
# BGRT: boot-logo image address/status, set by firmware each boot.
EXCLUDED_TABLES = {"DSDT", "FACS", "BGRT"}
STATE = "/var/lib/ga503q-acpi"
SNAPSHOTS = f"{STATE}/snapshots"
FINGERPRINT = f"{STATE}/fingerprint.json"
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
    syslog.openlog("ga503q-acpi")
    syslog.syslog(syslog.LOG_ERR if err else syslog.LOG_INFO, msg)


def read(path):
    with open(path, "rb") as f:
        return f.read()


def sha(data):
    return hashlib.sha256(data).hexdigest()


def boot_id():
    return read("/proc/sys/kernel/random/boot_id").decode().strip()


def fingerprint():
    """Per-component hashes of the firmware state the DSDT override depends on."""
    comp = {}
    for p in sorted(glob.glob(f"{TABLES}/*")):
        name = os.path.basename(p)
        if os.path.isfile(p) and name not in EXCLUDED_TABLES:
            comp[f"table:{name}"] = sha(read(p))
    memmap = b"".join(read(p) for p in sorted(glob.glob("/sys/firmware/memmap/*/*")))
    comp["memmap"] = sha(memmap)
    for k in ("bios_vendor", "bios_version", "bios_date", "board_name"):
        comp[f"dmi:{k}"] = read(f"/sys/class/dmi/id/{k}").decode().strip()
    return comp


def diff(old, new):
    keys = sorted(set(old) | set(new))
    return [k for k in keys if old.get(k) != new.get(k)]


def save_json(path, obj):
    tmp = path + ".new"
    with open(tmp, "w") as f:
        json.dump(obj, f, indent=1, sort_keys=True)
    os.replace(tmp, path)


def override_active():
    dsdt = read(f"{TABLES}/DSDT")
    return build_override.SWAK_PATCHED in dsdt or build_override.XHC_PATCHED in dsdt


def snapshot():
    os.makedirs(SNAPSHOTS, exist_ok=True)
    snap = {"boot_id": boot_id(), "time": int(time.time()),
            "override_active": override_active(), "components": fingerprint()}
    save_json(f"{SNAPSHOTS}/{snap['boot_id']}.json", snap)
    print(f"snapshot saved for boot {snap['boot_id']} ({len(snap['components'])} components)")
    return snap


def stable_snapshots():
    """Return (agreeing boot ids, disagreeing component names) across all snapshots."""
    current = fingerprint()
    agree, moved = [], set()
    for p in sorted(glob.glob(f"{SNAPSHOTS}/*.json")):
        snap = json.loads(read(p))
        d = diff(snap["components"], current)
        if d:
            moved.update(d)
        else:
            agree.append(snap["boot_id"])
    return agree, sorted(moved)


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


def install(args):
    if override_active():
        sys.exit("an override is already active; uninstall, reboot, then install again")
    text = read(GRUB_DEFAULT).decode()
    m = re.search(rf'^{GRUB_KEY}="(.*)"', text, re.M)
    if m and m.group(1) not in ("", os.path.basename(BOOT_CPIO)):
        sys.exit(f"{GRUB_KEY} already set to {m.group(1)!r}; refusing to overwrite it")

    os.makedirs(STATE, exist_ok=True)
    snapshot()
    agree, moved = stable_snapshots()
    if len(set(agree)) < 2:
        sys.exit(f"need matching snapshots from at least 2 different boots, have {len(agree)} "
                 f"(components that moved between boots: {moved or 'none'}). "
                 f"Reboot (ideally after a full power-off) and run `manage.py snapshot`.")

    firmware = read(f"{TABLES}/DSDT")
    new, edits, rev = build_override.patch(firmware, swak=args.swak, xhc=args.xhc)
    with open(f"{STATE}/dsdt-firmware.dat", "wb") as f:
        f.write(firmware)
    with open(f"{STATE}/DSDT.aml", "wb") as f:
        f.write(new)
    tmp = BOOT_CPIO + ".new"
    with open(tmp, "wb") as f:
        f.write(build_override.override_cpio(new))
    os.replace(tmp, BOOT_CPIO)
    save_json(FINGERPRINT, {"installed": int(time.time()), "boots": agree,
                            "patches": sorted({e[0] for e in edits}),
                            "components": fingerprint()})

    with open(UNIT, "w") as f:
        f.write(UNIT_TEXT)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    subprocess.run(["systemctl", "enable", "ga503q-acpi-guard.service"], check=True)
    grub_set(os.path.basename(BOOT_CPIO))
    log("installed: " + ", ".join(f"{n}@{o:#x} {a:#04x}->{b:#04x}" for n, o, a, b in edits)
        + f"; rev 0x{rev:08x}->0x{rev + 1:08x}. Reboot to apply.")


def disarm(reason, moved=()):
    with open(BOOT_CPIO + ".new", "wb") as f:
        f.write(build_override.newc_cpio([]))
    os.replace(BOOT_CPIO + ".new", BOOT_CPIO)
    if os.path.exists(FINGERPRINT):
        os.replace(FINGERPRINT, f"{STATE}/fingerprint.tripped-{int(time.time())}.json")
    log(f"ga503q-acpi: override DISARMED ({reason}; changed: {', '.join(moved) or '-'}). "
        f"Reboot, run 'manage.py snapshot' on two boots, then 'manage.py install' again.",
        err=True)


def guard():
    if os.path.isdir(SNAPSHOTS):
        snapshot()
    if not os.path.exists(FINGERPRINT) or not os.path.exists(BOOT_CPIO):
        return
    saved = json.loads(read(FINGERPRINT))
    moved = diff(saved["components"], fingerprint())
    if moved:
        disarm("firmware state changed since install", moved)
        return
    if not override_active():
        log("ga503q-acpi: override armed but NOT active in this boot "
            "(check 'journalctl -k | grep \"Table Upgrade\"')", err=True)
    elif read(f"{TABLES}/DSDT") != read(f"{STATE}/DSDT.aml"):
        disarm("active DSDT does not match the one installed")
    else:
        log(f"ga503q-acpi: override active ({', '.join(saved['patches'])}), fingerprint unchanged")


def status():
    print("override active in running kernel:", override_active())
    print("boot cpio:", BOOT_CPIO if os.path.exists(BOOT_CPIO) else "absent")
    if os.path.exists(FINGERPRINT):
        saved = json.loads(read(FINGERPRINT))
        print("patches:", ", ".join(saved["patches"]))
        print("fingerprint changed components:", diff(saved["components"], fingerprint()) or "none")
    agree, moved = stable_snapshots()
    print(f"snapshots matching this boot: {len(agree)}; components that differ in others: "
          f"{moved or 'none'}")


def uninstall():
    subprocess.run(["systemctl", "disable", "ga503q-acpi-guard.service"], check=False)
    for p in (UNIT, BOOT_CPIO, FINGERPRINT):
        if os.path.exists(p):
            os.remove(p)
    subprocess.run(["systemctl", "daemon-reload"], check=True)
    grub_set("")
    log("uninstalled. Reboot to load the firmware DSDT again.")


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    inst = sub.add_parser("install")
    inst.add_argument("--swak", action="store_true", help="remove SWAK's _WAK(4) power-button notify")
    inst.add_argument("--xhc", action="store_true", help="remove the XHC0/XHC1 _S0W collision (cosmetic)")
    for name in ("snapshot", "guard", "status", "uninstall"):
        sub.add_parser(name)
    args = ap.parse_args()
    if os.geteuid() != 0:
        sys.exit("run as root")
    if args.cmd == "install":
        install(args)
    else:
        {"snapshot": snapshot, "guard": guard, "status": status, "uninstall": uninstall}[args.cmd]()


if __name__ == "__main__":
    main()
