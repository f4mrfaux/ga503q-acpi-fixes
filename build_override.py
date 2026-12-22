#!/usr/bin/env python3
"""Build a per-machine DSDT override for ASUS GA503Q firmware bugs.

    sudo cat /sys/firmware/acpi/tables/DSDT > dsdt-firmware.dat
    ./build_override.py --swak dsdt-firmware.dat outdir/
    ./build_override.py --xhc  dsdt-firmware.dat outdir/
    ./build_override.py --swak --xhc dsdt-firmware.dat outdir/

Patches (each one is a same-length byte edit, so no other byte moves):

  --swak  `SWAK` (called from `_WAK`) does `If (Arg0 == 4) { Notify (\\_SB.PWRB, 0x02) }`.
          Linux runs `_WAK(4)` right after taking the hibernation snapshot, so this
          fake power-button wake lands during the image write. If anything armed
          /sys/power/wakeup_count (PowerDevil does before every sleep), the kernel
          then rolls the hibernate back. The patch changes the constant 4 to 0xFF so
          the branch never runs.
  --xhc   renames ASUS's `XHC0._S0W` / `XHC1._S0W` to `XS0W` so AMD's SSDT can
          define its own without the AE_ALREADY_EXISTS collision. Cosmetic.

It then bumps the OEM revision by one (the kernel's initrd table upgrade only accepts
a higher revision) and fixes the checksum.

The firmware patches addresses into the DSDT at boot, so the output is only valid for
the exact firmware state it was built from. NEVER copy it to another machine, and
rebuild after any BIOS update, BIOS setting change, or RAM change.

Outputs:
    outdir/DSDT.aml               patched table
    outdir/acpi-override.cpio     uncompressed newc cpio for use as the first initrd
    outdir/source.sha256          hash of the firmware DSDT it was built from
"""
import argparse
import hashlib
import os
import struct
import sys

# XHC: Method (_S0W, 0, NotSerialized) { Return (0x03) }, directly in Scope XHC0 / XHC1
ASUS_S0W = bytes.fromhex("14095f53305700a40a03")
XHC_PATCHED = bytes.fromhex("140958533057 00a40a03".replace(" ", ""))
SCOPES = (b"XHC0", b"XHC1")

# SWAK: If ((Arg0 == 0x04)) { Notify (\_SB.PWRB, 0x02) }
#   A0 12 = IfOp, PkgLength; 93 68 0A 04 = LEqual (Arg0, 4); 86 ... 0A 02 = Notify
SWAK_S4 = bytes.fromhex("a0129368" "0a04" "865c2e5f53425f50575242" "0a02")
SWAK_PATCHED = SWAK_S4.replace(b"\x0a\x04\x86", b"\x0a\xff\x86")
SWAK_CONST = 5  # offset of the 0x04 inside SWAK_S4


def die(msg):
    sys.exit(f"error: {msg}")


def check_header(dsdt):
    if dsdt[:4] != b"DSDT":
        die("input is not a DSDT")
    length = struct.unpack_from("<I", dsdt, 4)[0]
    if length != len(dsdt):
        die(f"header length {length} != file size {len(dsdt)}")
    if sum(dsdt) & 0xFF:
        die("input checksum is invalid")
    if dsdt[10:16] != b"ALASKA" or dsdt[16:24] != b"A M I \0\0":
        die(f"unexpected OEM {dsdt[10:16]!r}/{dsdt[16:24]!r}; this is for ASUS GA503Q only")
    if XHC_PATCHED in dsdt or SWAK_PATCHED in dsdt:
        die("input is already patched: it is an override, not the firmware DSDT. "
            "Boot without the override and dump again.")


def xhc_sites(dsdt):
    sites = []
    i = dsdt.find(ASUS_S0W)
    while i != -1:
        sites.append(i)
        i = dsdt.find(ASUS_S0W, i + 1)
    # Each method must sit directly after its Scope's name string ...GP17XHC0 / XHC1.
    found = sorted(dsdt[i - 4:i] for i in sites)
    if len(sites) != 2 or found != sorted(SCOPES):
        die(f"expected 2 _S0W methods directly in XHC0/XHC1 scopes, found {found}")
    return [i + 2 for i in sites]  # the '_' of _S0W


def swak_site(dsdt):
    i = dsdt.find(SWAK_S4)
    if i == -1 or dsdt.find(SWAK_S4, i + 1) != -1:
        die("expected exactly one `If (Arg0 == 4) { Notify (\\_SB.PWRB, 0x02) }` in the DSDT")
    return i + SWAK_CONST


def patch(dsdt, swak=False, xhc=False):
    """Return (patched table, list of (name, offset, old, new), old OEM revision)."""
    if not (swak or xhc):
        die("select at least one patch (--swak, --xhc)")
    check_header(dsdt)
    edits = []
    if swak:
        edits.append(("swak", swak_site(dsdt), 0x04, 0xFF))
    if xhc:
        edits += [("xhc", i, ord("_"), ord("X")) for i in xhc_sites(dsdt)]

    out = bytearray(dsdt)
    for _, off, old, new in edits:
        assert out[off] == old
        out[off] = new
    rev = struct.unpack_from("<I", out, 24)[0]
    struct.pack_into("<I", out, 24, rev + 1)
    out[9] = 0
    out[9] = (-sum(out)) & 0xFF
    assert sum(out) & 0xFF == 0
    return bytes(out), edits, rev


def override_cpio(table):
    return newc_cpio([
        ("kernel", None),
        ("kernel/firmware", None),
        ("kernel/firmware/acpi", None),
        ("kernel/firmware/acpi/DSDT.aml", table),
    ])


def newc_cpio(entries):
    """Minimal uncompressed newc cpio, as the kernel's early initrd parser expects."""
    def hdr(ino, mode, size, name):
        name_b = name.encode() + b"\0"
        h = b"070701" + b"".join(b"%08X" % v for v in (
            ino, mode, 0, 0, 1, 0, size, 0, 0, 0, 0, len(name_b), 0))
        h += name_b
        h += b"\0" * (-len(h) % 4)
        return h

    out = b""
    ino = 1
    for name, data in entries:
        if data is None:
            out += hdr(ino, 0o040755, 0, name)
        else:
            out += hdr(ino, 0o100644, len(data), name) + data + b"\0" * (-len(data) % 4)
        ino += 1
    out += hdr(0, 0, 0, "TRAILER!!!")
    return out + b"\0" * (-len(out) % 512)


def main():
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--swak", action="store_true", help="remove SWAK's _WAK(4) power-button notify")
    ap.add_argument("--xhc", action="store_true", help="remove the XHC0/XHC1 _S0W collision (cosmetic)")
    ap.add_argument("dsdt")
    ap.add_argument("outdir")
    args = ap.parse_args()
    with open(args.dsdt, "rb") as f:
        dsdt = f.read()
    new, edits, rev = patch(dsdt, swak=args.swak, xhc=args.xhc)

    os.makedirs(args.outdir, exist_ok=True)
    with open(os.path.join(args.outdir, "DSDT.aml"), "wb") as f:
        f.write(new)
    with open(os.path.join(args.outdir, "acpi-override.cpio"), "wb") as f:
        f.write(override_cpio(new))
    with open(os.path.join(args.outdir, "source.sha256"), "w") as f:
        f.write(hashlib.sha256(dsdt).hexdigest() + "  firmware-DSDT\n")

    for name, off, old, new_b in edits:
        print(f"{name}: offset {off:#x}  {old:#04x} -> {new_b:#04x}")
    print(f"OEM revision 0x{rev:08x} -> 0x{rev + 1:08x}")
    print(f"wrote {args.outdir}/DSDT.aml, acpi-override.cpio, source.sha256")


if __name__ == "__main__":
    main()
