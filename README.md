# GA503Q `XHC0._S0W` / `XHC1._S0W` AE_ALREADY_EXISTS: what it is, and why it is harmless

Every boot on an ASUS ROG Zephyrus G15 GA503QR logs:

```
ACPI BIOS Error (bug): Failure creating named object [\_SB.PCI0.GP17.XHC0._S0W], AE_ALREADY_EXISTS (.../dswload2-326)
ACPI Error: AE_ALREADY_EXISTS, During name lookup/catalog (.../psobject-220)
ACPI BIOS Error (bug): Failure creating named object [\_SB.PCI0.GP17.XHC1._S0W], AE_ALREADY_EXISTS (.../dswload2-326)
ACPI Error: AE_ALREADY_EXISTS, During name lookup/catalog (.../psobject-220)
```

People chasing suspend or hibernate problems on this laptop keep finding this message
and wondering if it is the cause. This repo answers that.

**Short version:** the error is cosmetic. It does not change what the USB controllers do,
and it is not a sleep/hibernate bug. If you want it gone anyway, there is a per-machine
DSDT override builder with a safety guard below. Read the caveats first.

## Scope

- Verified on a **GA503QR**, BIOS **412, 416 and 418** (418 is the newest ASUS release
  as of December 2026). The images were downloaded from ASUS and checked against the
  SHA-256 sums ASUS publishes. Live tables come from a GA503QR running 418.
- Other GA503Q variants (QM/QS/QE) are likely the same but were not checked. Run
  `check_s0w.py` on yours.
- Related kernel bug: https://bugzilla.kernel.org/show_bug.cgi?id=215760

## What collides

Two tables define the same method for both Cezanne xHCI controllers:

**ASUS DSDT** (`ALASKA` / `A M I `) — runs first:

```asl
Scope (_SB.PCI0.GP17.XHC0)
{
    Method (_S0W, 0, NotSerialized)  // deepest D-state that can still wake in S0
    {
        Return (0x03)                // D3hot
    }
    ...
}
// identical block for XHC1
```

**AMD SSDT** (`AMD` / `XHCI` in the image, renamed `AmdTable` when it is installed
at boot, 577 bytes):

```asl
Scope (\_SB.PCI0.GP17.XHC0)
{
    Name (D0U0, One)
    Name (D3U0, Zero)
    PowerResource (P0U0, 0x00, 0x0000)
    {
        Method (_STA, 0, NotSerialized) { MSTP (0x3C05)  Return (D0U0) }
        Method (_ON,  0, NotSerialized) { MSTP (0x3C06)  D0U0 = One    }
        Method (_OFF, 0, NotSerialized) { MSTP (0x3C08)  D0U0 = Zero   }
    }
    PowerResource (P3U0, 0x00, 0x0000)
    {
        Method (_STA, 0, NotSerialized) { MSTP (0x3C0A)  Return (D3U0) }
        Method (_ON,  0, NotSerialized) { MSTP (0x3C0B)  D3U0 = One    }
        Method (_OFF, 0, NotSerialized) { MSTP (0x3C0D)  D3U0 = Zero   }
    }
    Name (_PR0, Package (0x01) { P0U0 })
    Name (_PR3, Package (0x01) { P3U0 })
    Method (_S0W, 0, NotSerialized)
    {
        MSTP (0x3C04)
        Return (0x04)                // D3cold  <-- this is the one that fails to load
    }
    Method (_PS0, 0, NotSerialized) { MSTP (0x3C01) }
    Method (_PS3, 0, NotSerialized) { MSTP (0x3C03) }
}
// identical block for XHC1 (P0U1/P3U1, codes 0x3Dxx)
```

The DSDT is loaded first, so ACPICA rejects the SSDT's `_S0W` and logs the error. It keeps
loading the rest of the SSDT, so Linux ends up with AMD's `_PR0`/`_PR3` power resources
and ASUS's `_S0W = 3`. You can see this in sysfs:

```
$ ls /sys/bus/pci/devices/0000:07:00.3/firmware_node/   # XHC0 (bus number may differ)
power_resources_D0  power_resources_D3hot  ...
```

## Why it does not matter

Look at what the power resources actually do. `MSTP` is defined in another AMD SSDT:

```asl
Method (MSTP, 1, Serialized)
{
    Local0 = (Arg0 - 0x0C00)
    M000 (Local0)
}

Method (M000, 1, Serialized)
{
    Name (M285, Buffer (0x04) { 0x01, 0x03, 0x80, 0x00 })  // enabled, dword, port 0x0080
    ...
    Local0 = (Arg0 + 0xB0000C00)
    ...
    OperationRegion (VARM, SystemIO, Local1, 0x04)        // Local1 = 0x80
    ...
    VARR = Local0                                         // write POST code
}
```

`M000` writes a debug code to I/O port 0x80 (the POST-code port). That is all.

So:

- `P0Ux` / `P3Ux` `_ON` / `_OFF` only flip `D0Ux` / `D3Ux`. Those are plain `Name`s that
  nothing else in the DSDT or any SSDT reads.
- `_PS0` / `_PS3` only write a POST code.
- No method in this table touches a register, GPIO, or SMU mailbox.

AMD's "D3cold" path for these controllers is a stub. Whether `_S0W` returns 3 or 4 only
changes which state Linux *records*, not what the hardware does. The controller still
goes to D3hot through PCI PM in both cases, and the platform firmware does whatever real
power gating it does on its own during s0i3.

If you removed ASUS's `_S0W` so AMD's `Return (0x04)` won, Linux would treat the
controllers as having lost power on every resume. That is more risk for no gain.

## Removing the error anyway (optional, cosmetic)

If you want a clean boot log, the collision can be removed with a DSDT override built on
your own machine. This repo has the tooling. It changes no hardware behavior (see above).
It only removes the error and makes the tables consistent with AMD's reference code.

### Why the DSDT and not AMD's SSDT

Keeping ASUS's `_S0W` and dropping AMD's would be the more conservative edit, but it can't
be done safely. 14 of the 15 SSDTs on this machine share the header `AMD`/`AmdTable`, and
the kernel's initrd table upgrade matches overrides by signature + OEM ID + OEM table ID
only. An SSDT override would replace whichever `AmdTable` SSDT the kernel meets first
(a 29 KB table here), not the XHCI one. The DSDT header is unique.

### What the patch does

`build_override.py` takes the **live** firmware DSDT and:

- finds exactly two `Method (_S0W) { Return (3) }` bodies, each directly inside the
  `XHC0` / `XHC1` scope, and refuses to continue if it finds anything else;
- renames each to `XS0W`, a one-byte change that leaves every other byte where it was;
- bumps the OEM revision by one (the kernel only accepts a higher revision) and fixes the
  checksum;
- writes `DSDT.aml` and an uncompressed `acpi-override.cpio` with
  `kernel/firmware/acpi/DSDT.aml`, to load as an early initrd.

The result differs from the firmware DSDT in exactly 4 bytes. AMD's SSDT then loads its own
`_S0W` without a collision.

### Why it must be built per machine, and the guard

The firmware patches the DSDT at boot. Comparing the DSDT in the BIOS 418 image to the
live one shows 98 bytes changed. They include physical addresses such as the GNVS
`OperationRegion` base, the RAMW region, and TPM/PPI addresses, plus setup-dependent
flags. So:

- **Never** copy a built `DSDT.aml` / cpio to another machine. No binaries are published here.
- A built override goes stale if the firmware's layout changes: BIOS update, BIOS setting
  change, or RAM change. ASUS has shipped the same DSDT OEM revision (`0x01072009`) on
  every BIOS from 410 to 418 while the contents changed, so the kernel will not notice.

`manage.py install` sets up a boot-time guard (`ga503q-acpi-guard.service`). Once the
override is active, Linux cannot read the original DSDT (`/dev/mem` is blocked by
`STRICT_DEVMEM`). The guard therefore fingerprints what the firmware's patching depends on
and Linux can still read: every other ACPI table, `/sys/firmware/memmap`, and the BIOS
version/date. If any of these change, it replaces the override with an empty cpio (the
boot entry stays valid) and logs an error. You then reboot and run `install` again.

**The guard cannot protect the first boot after a change.** Run `manage.py uninstall`
before flashing a BIOS or swapping RAM, and `install` again afterwards. If a boot goes
wrong, press `e` in GRUB and delete `acpi-override-ga503q.cpio` from the `initrd` line.

### Install

GRUB on Arch-style systems (`GRUB_EARLY_INITRD_LINUX_CUSTOM`). Needs a kernel with
`CONFIG_ACPI_TABLE_UPGRADE=y`. Kernel lockdown blocks the table upgrade.

```sh
sudo install -d /usr/local/lib/ga503q-acpi
sudo install -m 755 build_override.py manage.py /usr/local/lib/ga503q-acpi/
sudo /usr/local/lib/ga503q-acpi/manage.py install
# reboot, then:
sudo journalctl -k -b | grep -E "Table Upgrade|_S0W"
sudo /usr/local/lib/ga503q-acpi/manage.py status
```

A good boot shows `ACPI: Table Upgrade: override [DSDT-ALASKA-A M I ]` and no `_S0W`
errors. The kernel also sets the `TAINT_OVERRIDDEN_ACPI_TABLE` taint flag (`A`), which
shows up in any oops report.

### Validation

Offline, with ACPICA `acpiexec` loading the DSDT plus all 15 SSDTs in firmware order:

| Check | Firmware DSDT | Patched DSDT |
|---|---|---|
| Load errors | 2× `AE_ALREADY_EXISTS` | none |
| `\_SB.PCI0.GP17.XHC0._S0W` | 3 (ASUS) | 4 (AMD) |
| `\_SB.PCI0.GP17.XHC1._S0W` | 3 (ASUS) | 4 (AMD) |
| Namespace (3,076 objects) | — | only diff: ASUS `_S0W` → `XS0W` ×2, AMD `_S0W` ×2 added |

On hardware: see `VALIDATION.md`.

## Reproduce it

Live tables:

```sh
sudo cp -r /sys/firmware/acpi/tables ./tables
sudo chown -R "$USER" ./tables
./check_s0w.py ./tables
```

BIOS image (ASUS EZ-Flash `GA503QRAS4xx.zip`; tables inside are LZMA-compressed):

```sh
unzip GA503QRAS418.zip
unblob -e out GA503QRAS.418
./check_s0w.py out
```

Results here:

| Source           | DSDT `_S0W`→3 methods | AMD XHCI SSDT `_S0W` | AMD SSDT body sha256 (first 16) |
|------------------|-----------------------|----------------------|---------------------------------|
| BIOS 412 image   | 2                     | yes                  | `490b7e86d44180d1`              |
| BIOS 416 image   | 2                     | yes                  | `490b7e86d44180d1`              |
| BIOS 418 image   | 2                     | yes                  | `490b7e86d44180d1`              |
| Live, BIOS 418   | 2                     | yes (`AmdTable`)     | `490b7e86d44180d1`              |

To read the AML yourself: `iasl -d` on the DSDT, and on the SSDT whose OEM table ID is
`AmdTable` and that contains `P3U0`. `MSTP` and `M000` live in other AMD SSDTs; grep the
disassembly for `Method (MSTP` and `Method (M000`.

## What this does not cover

- Windows' handling of the duplicate was not examined.
- The "no hardware effect" conclusion rests on the AML: the code path never touches the
  hardware. See `VALIDATION.md` for what was tested on a real machine.
- If your GA503Q has `XHC0/XHC1` power resources that do more than write POST codes, the
  conclusion does not carry over. Check before relying on it.

## License

`check_s0w.py`, `build_override.py`, `manage.py` and this write-up: MIT. ASL excerpts are short quotations from the
ASUS/AMD firmware for the purpose of analysis.
