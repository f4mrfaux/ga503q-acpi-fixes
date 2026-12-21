#!/usr/bin/env python3
"""Check ACPI tables for the GA503Q XHC0/XHC1 _S0W duplicate definition.

Point it at either:
  - a copy of the live tables:  sudo cp -r /sys/firmware/acpi/tables ./tables
                                sudo chown -R "$USER" ./tables
                                ./check_s0w.py ./tables
  - a directory a BIOS image was extracted into. The ACPI tables inside an
    ASUS EZ-Flash image are LZMA-compressed, so unpack it first, e.g.
    `unblob -e out GA503QRAS.418`.

It searches raw bytes, so it does not need iasl and never executes anything.
"""
import hashlib
import os
import sys

# ASUS DSDT: Method (_S0W, 0, NotSerialized) { Return (0x03) }
#   14 = MethodOp, 09 = PkgLength, "_S0W", 00 = flags, A4 0A 03 = Return (ByteConst 3)
DSDT_S0W_RETURN_3 = bytes.fromhex("14095f53305700a40a03")

# Names that only appear in AMD's XHCI power-resource SSDT.
AMD_XHCI_MARKERS = (b"P0U0", b"P3U0", b"P0U1", b"P3U1")


def iter_files(path):
    if os.path.isfile(path):
        yield path
        return
    for dirpath, _, names in os.walk(path):
        for name in names:
            p = os.path.join(dirpath, name)
            if os.path.isfile(p) and not os.path.islink(p):
                yield p


def find_tables(blob, signature):
    """Yield every plausible ACPI table with the given signature in blob."""
    i = blob.find(signature)
    while i != -1:
        length = int.from_bytes(blob[i + 4:i + 8], "little")
        if 36 < length < 0x100000 and i + length <= len(blob):
            table = blob[i:i + length]
            if sum(table) & 0xFF == 0:  # valid ACPI checksum
                yield table
        i = blob.find(signature, i + 1)


def main():
    if len(sys.argv) != 2:
        sys.exit(__doc__)

    dsdts, ssdts = {}, {}
    for path in iter_files(sys.argv[1]):
        with open(path, "rb") as f:
            blob = f.read()
        for t in find_tables(blob, b"DSDT"):
            dsdts.setdefault(hashlib.sha256(t).hexdigest(), t)
        for t in find_tables(blob, b"SSDT"):
            if all(m in t for m in AMD_XHCI_MARKERS):
                ssdts.setdefault(hashlib.sha256(t).hexdigest(), t)

    if not dsdts:
        sys.exit("no DSDT found (for live tables, copy them with sudo first)")

    asus_hits = 0
    for t in dsdts.values():
        n = t.count(DSDT_S0W_RETURN_3)
        asus_hits = max(asus_hits, n)
        print(f"DSDT  oem={t[10:16].decode(errors='replace')!r} "
              f"table_id={t[16:24].decode(errors='replace').rstrip(chr(0))!r} "
              f"rev=0x{int.from_bytes(t[24:28], 'little'):08x} len={len(t)} "
              f"_S0W-returning-3 methods={n}")

    amd_s0w = False
    for t in ssdts.values():
        has = b"_S0W" in t
        amd_s0w |= has
        print(f"SSDT  oem={t[10:16].decode(errors='replace').rstrip(chr(0))!r} "
              f"table_id={t[16:24].decode(errors='replace').rstrip(chr(0))!r} "
              f"len={len(t)} defines_S0W={has} defines_PR3={b'_PR3' in t} "
              f"body_sha256={hashlib.sha256(t[36:]).hexdigest()[:16]}")

    if asus_hits >= 2 and amd_s0w:
        print("\nRESULT: collision present. DSDT and AMD's XHCI SSDT both define "
              "XHC0/XHC1._S0W; Linux will log AE_ALREADY_EXISTS for both.")
    elif not ssdts:
        print("\nRESULT: AMD XHCI power-resource SSDT not found.")
    else:
        print("\nRESULT: no collision found.")


if __name__ == "__main__":
    main()
