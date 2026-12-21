#!/usr/bin/env python3
"""Build a per-machine DSDT override that removes the GA503Q XHC0/XHC1 _S0W duplicate.

    sudo cat /sys/firmware/acpi/tables/DSDT > dsdt-firmware.dat
    ./build_override.py dsdt-firmware.dat outdir/

It renames ASUS's two `XHC0._S0W` / `XHC1._S0W` methods to `XS0W` (an unused name,
same length, so no other byte moves), bumps the OEM revision by one so the kernel's
initrd table upgrade accepts it, and fixes the checksum. AMD's SSDT then loads its
own `_S0W` without a collision.

Read the README first: the result is cosmetic, and the override is only valid for the
exact firmware state it was built from. The firmware patches addresses into the DSDT at
boot, so NEVER copy the output to another machine, and rebuild after any BIOS update,
BIOS setting change, or RAM change.

Outputs:
    outdir/DSDT.aml               patched table
    outdir/acpi-override.cpio     uncompressed newc cpio for use as the first initrd
    outdir/source.sha256          hash of the firmware DSDT it was built from
"""
import hashlib
import os
import struct
import sys

ASUS_S0W = bytes.fromhex("14095f53305700a40a03")  # Method(_S0W){Return(3)}
SCOPES = (b"XHC0", b"XHC1")


def die(msg):
    sys.exit(f"error: {msg}")


def patch(dsdt):
    if dsdt[:4] != b"DSDT":
        die("input is not a DSDT")
    length = struct.unpack_from("<I", dsdt, 4)[0]
    if length != len(dsdt):
        die(f"header length {length} != file size {len(dsdt)}")
    if sum(dsdt) & 0xFF:
        die("input checksum is invalid")
    if dsdt[10:16] != b"ALASKA" or dsdt[16:24] != b"A M I \0\0":
        die(f"unexpected OEM {dsdt[10:16]!r}/{dsdt[16:24]!r}; this is for ASUS GA503Q only")
    if b"\x14\x09XS0W\x00\xa4\x0a\x03" in dsdt:
        die("input already contains XS0W: it is an override, not the firmware DSDT. "
            "Boot without the override and dump again.")

    sites = []
    i = dsdt.find(ASUS_S0W)
    while i != -1:
        sites.append(i)
        i = dsdt.find(ASUS_S0W, i + 1)
    # Each method must sit directly after its Scope's name string ...GP17XHC0 / XHC1.
    found = sorted(dsdt[i - 4:i] for i in sites)
    if len(sites) != 2 or found != sorted(SCOPES):
        die(f"expected 2 _S0W methods directly in XHC0/XHC1 scopes, found {found}")

    out = bytearray(dsdt)
    for i in sites:
        out[i + 2] = ord("X")  # _S0W -> XS0W
    rev = struct.unpack_from("<I", out, 24)[0]
    struct.pack_into("<I", out, 24, rev + 1)
    out[9] = 0
    out[9] = (-sum(out)) & 0xFF
    assert sum(out) & 0xFF == 0
    return bytes(out), sites, rev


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
    if len(sys.argv) != 3:
        sys.exit(__doc__)
    src, outdir = sys.argv[1], sys.argv[2]
    with open(src, "rb") as f:
        dsdt = f.read()
    new, sites, rev = patch(dsdt)

    os.makedirs(outdir, exist_ok=True)
    with open(os.path.join(outdir, "DSDT.aml"), "wb") as f:
        f.write(new)
    cpio = newc_cpio([
        ("kernel", None),
        ("kernel/firmware", None),
        ("kernel/firmware/acpi", None),
        ("kernel/firmware/acpi/DSDT.aml", new),
    ])
    with open(os.path.join(outdir, "acpi-override.cpio"), "wb") as f:
        f.write(cpio)
    with open(os.path.join(outdir, "source.sha256"), "w") as f:
        f.write(hashlib.sha256(dsdt).hexdigest() + "  firmware-DSDT\n")

    print(f"patched _S0W -> XS0W at offsets {', '.join(hex(s) for s in sites)}")
    print(f"OEM revision 0x{rev:08x} -> 0x{rev + 1:08x}")
    print(f"wrote {outdir}/DSDT.aml, acpi-override.cpio, source.sha256")


if __name__ == "__main__":
    main()
