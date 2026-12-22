# ASUS GA503Q ACPI firmware bugs on Linux: hibernate rollbacks (`SWAK`) and the `XHC._S0W` error

Two DSDT bugs in the ASUS ROG Zephyrus G15 GA503Q firmware, how they were found, and a
per-machine DSDT override builder with a safety guard.

| Bug | Effect | Fix here |
|---|---|---|
| `_WAK` → `SWAK(4)` notifies the power button during hibernation | Hibernates started by a desktop power manager (KDE PowerDevil, anything that writes `/sys/power/wakeup_count`) roll back after the image is written. On hybrid AMD+NVIDIA laptops the rollback often leaves the display dead. | `--swak` (1 byte) |
| `XHC0/XHC1._S0W` defined by both ASUS and AMD | `ACPI BIOS Error (bug): ... AE_ALREADY_EXISTS` on every boot. **Cosmetic.** | `--xhc` (optional) |

**Status:** both patches are validated offline with ACPICA `acpiexec` against the live
BIOS 418 tables. The `SWAK` root cause is confirmed on hardware (kernel logs below). The
override itself has **not yet been validated on hardware**; see `VALIDATION.md`. If you
only need hibernation to work, the userspace workarounds below avoid a DSDT override.

## Scope

- Verified on a **GA503QR**, BIOS **412, 416 and 418** (418 is the newest ASUS release as
  of December 2026). BIOS images were checked against ASUS's published SHA-256 sums.
- Other GA503Q variants (QM/QS/QE) are likely the same but were not checked.
- Related kernel bug (XHC error): https://bugzilla.kernel.org/show_bug.cgi?id=215760

---

## Bug 1: `SWAK` fakes a power-button wake during hibernation

### Symptom

`systemctl hibernate` works. Hibernating from the desktop (KDE's power menu, lid/idle/
battery actions) writes the image and then aborts:

```
PM: Image saving done
PM: Wakeup pending, aborting suspend
PM: last active wakeup source: PNP0C0C:00
PM: hibernation: Wakeup event detected during hibernation, rolling back.
```

`PNP0C0C:00` is the ACPI power button. Nobody pressed it. Disabling its wakeup
(`/sys/devices/platform/PNP0C0C:00/power/wakeup=disabled`) does not help.

### Cause

1. Before sleeping, PowerDevil (through its KAuth helper
   `org.kde.powerdevil.wakeupsourcehelper.setwakeupcount`) writes
   `/sys/power/wakeup_count`. That turns on the kernel's "abort if any wakeup event
   arrives" check. `systemctl hibernate` does not, which is why it works.
2. In platform hibernation the kernel takes the snapshot and then calls
   `acpi_leave_sleep_state(S4)`, which runs the firmware's `_WAK(4)` so devices work for
   the image write.
3. ASUS's `_WAK` calls `SWAK`, which contains:

   ```asl
   If ((Arg0 == 0x04))
   {
       Notify (\_SB.PWRB, 0x02)      // Device Wake
   }
   ```

4. Linux's ACPI button driver turns that notify into a wakeup event on `PNP0C0C:00`
   (`acpi_pm_wakeup_event`). This path ignores the device's `power/wakeup` setting.
5. After the image is written, `hibernation_platform_enter` sees the pending wakeup and
   rolls back. On this laptop the rollback hits the amdgpu cancelled-hibernate resume path
   and the NVIDIA driver's equivalent, and the display usually stays dead until a hard
   power-off.

s2idle is not affected: `_WAK` only runs for S3/S4. (`SWAK` has a matching `Arg0 == 3`
branch, but this machine has no S3.)

Evidence from one test: with the check armed, PowerDevil hibernate rolled back 2/2 times
with `wakeup47 | PNP0C0C:00` going `0 → 1` across the attempt; `systemctl hibernate` with
the same configuration completed 2/2 times.

### Fixes, least invasive first

1. **Hibernate through systemd only**, or stop the power manager arming the check. On KDE,
   a polkit rule that denies `org.kde.powerdevil.wakeupsourcehelper.setwakeupcount` does
   this. The cost is that a real wake event during sleep entry no longer cancels it.
2. **Defence in depth on AMD:** `amdgpu.debug_mask=0x800` makes the iGPU survive a rolled-
   back hibernate. It does not stop the rollback.
3. **Remove the notify from the DSDT** with `--swak` (below). This changes the constant in
   `If (Arg0 == 0x04)` to `0xFF`, so the branch never runs. One byte, nothing moves.
   The real power-button path (`Notify (PWRB, 0x80)` from an SSDT `_EVT` handler) is
   untouched.

---

## Bug 2: `XHC0._S0W` / `XHC1._S0W` AE_ALREADY_EXISTS (cosmetic)

```
ACPI BIOS Error (bug): Failure creating named object [\_SB.PCI0.GP17.XHC0._S0W], AE_ALREADY_EXISTS (.../dswload2-326)
ACPI Error: AE_ALREADY_EXISTS, During name lookup/catalog (.../psobject-220)
ACPI BIOS Error (bug): Failure creating named object [\_SB.PCI0.GP17.XHC1._S0W], AE_ALREADY_EXISTS (.../dswload2-326)
ACPI Error: AE_ALREADY_EXISTS, During name lookup/catalog (.../psobject-220)
```

People chasing sleep problems on this laptop keep finding this message. **It is not the
cause.**

### What collides

**ASUS DSDT** (`ALASKA` / `A M I `), loaded first:

```asl
Scope (_SB.PCI0.GP17.XHC0)
{
    Method (_S0W, 0, NotSerialized)  // deepest D-state that can still wake in S0
    {
        Return (0x03)                // D3hot
    }
}
// identical block for XHC1
```

**AMD SSDT** (`AMD` / `XHCI` in the image, renamed `AmdTable` at boot, 577 bytes):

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

ACPICA rejects the SSDT's `_S0W` and keeps loading the rest, so Linux ends up with AMD's
`_PR0`/`_PR3` and ASUS's `_S0W = 3`.

### Why it does not matter

`MSTP` (another AMD SSDT) calls `M000`, which writes a debug code to I/O port 0x80, the
POST-code port. That is all:

```asl
Method (MSTP, 1, Serialized)
{
    Local0 = (Arg0 - 0x0C00)
    M000 (Local0)
}
```

- `P0Ux` / `P3Ux` `_ON` / `_OFF` only flip `D0Ux` / `D3Ux`, plain `Name`s nothing else reads.
- `_PS0` / `_PS3` only write a POST code.
- No method in the table touches a register, GPIO, or SMU mailbox.

AMD's "D3cold" path for these controllers is a stub. `_S0W` returning 3 or 4 only changes
what Linux records, not what the hardware does. `--xhc` exists for people who want a clean
boot log; it renames ASUS's two methods to `XS0W` so AMD's load without a collision.

### Reproduce

```sh
sudo cp -r /sys/firmware/acpi/tables ./tables && sudo chown -R "$USER" ./tables
./check_s0w.py ./tables

# or a BIOS image (ASUS EZ-Flash zip; tables inside are LZMA-compressed)
unzip GA503QRAS418.zip && unblob -e out GA503QRAS.418 && ./check_s0w.py out
```

| Source           | DSDT `_S0W`→3 methods | AMD XHCI SSDT `_S0W` | AMD SSDT body sha256 (first 16) |
|------------------|-----------------------|----------------------|---------------------------------|
| BIOS 412 image   | 2                     | yes                  | `490b7e86d44180d1`              |
| BIOS 416 image   | 2                     | yes                  | `490b7e86d44180d1`              |
| BIOS 418 image   | 2                     | yes                  | `490b7e86d44180d1`              |
| Live, BIOS 418   | 2                     | yes (`AmdTable`)     | `490b7e86d44180d1`              |

---

## The DSDT override

### Why the DSDT, and why per machine

Both fixes have to go in the DSDT. 14 of the 15 SSDTs on this machine share the header
`AMD`/`AmdTable`, and the kernel's initrd table upgrade matches overrides by signature +
OEM ID + OEM table ID only, so an SSDT override would replace the wrong table.

The firmware patches the DSDT at boot: comparing the BIOS 418 image's DSDT with the live
one shows 98 changed bytes, including the GNVS base, the RAMW region and TPM/PPI addresses.
So:

- **Never** copy a built `DSDT.aml` or cpio to another machine. No binaries are published here.
- A built override goes stale after a BIOS update, BIOS setting change, or RAM change. ASUS
  has shipped the same DSDT OEM revision (`0x01072009`) from BIOS 410 to 418 while the
  contents changed, so the kernel will not notice.

### What the builder does

`build_override.py` takes the **live** firmware DSDT, checks the header (ASUS/AMI OEM,
valid checksum, not already patched), then for each selected patch:

- `--swak`: finds exactly one `If (Arg0 == 4) { Notify (\_SB.PWRB, 0x02) }` and changes the
  `0x04` to `0xFF`;
- `--xhc`: finds exactly two `Method (_S0W) { Return (3) }`, each directly in the `XHC0` /
  `XHC1` scope, and renames them to `XS0W`.

Anything unexpected and it refuses. It then bumps the OEM revision by one (the kernel only
accepts a higher one), fixes the checksum, and writes `DSDT.aml` plus an uncompressed
`acpi-override.cpio` with `kernel/firmware/acpi/DSDT.aml`. All edits are same-length; no
other byte moves.

### The guard

Once the override is active Linux cannot read the original DSDT (`/dev/mem` is blocked by
`STRICT_DEVMEM`). `manage.py` therefore fingerprints, per component, what the firmware's
patching depends on and Linux can still read: each static ACPI table (excluding DSDT, and
FACS/BGRT, which the firmware rewrites every boot), `/sys/firmware/memmap`, and the BIOS
vendor/version/date/board.

- `install` refuses until `snapshot` has been run on **two different boots** with matching
  fingerprints. Do one of them after a full power-off.
- `ga503q-acpi-guard.service` checks every boot. On a mismatch it logs which components
  changed, replaces the override with an empty cpio (the boot entry stays valid) and retires
  the fingerprint, so it trips once.

**The guard cannot protect the first boot after a change.** Run `manage.py uninstall`
before flashing a BIOS or swapping RAM. If a boot goes wrong, press `e` in GRUB and delete
`acpi-override-ga503q.cpio` from the `initrd` line.

### Install

GRUB on Arch-style systems (`GRUB_EARLY_INITRD_LINUX_CUSTOM`), kernel with
`CONFIG_ACPI_TABLE_UPGRADE=y`. Kernel lockdown blocks the table upgrade.

```sh
sudo install -d /usr/local/lib/ga503q-acpi
sudo install -m 755 build_override.py manage.py /usr/local/lib/ga503q-acpi/
sudo /usr/local/lib/ga503q-acpi/manage.py snapshot
# power off fully, boot, then:
sudo /usr/local/lib/ga503q-acpi/manage.py snapshot
sudo /usr/local/lib/ga503q-acpi/manage.py install --swak      # add --xhc if you want it
# reboot, then:
sudo journalctl -k -b | grep -E "Table Upgrade|_S0W"
sudo /usr/local/lib/ga503q-acpi/manage.py status
journalctl -t ga503q-acpi -b
```

A good boot shows `ACPI: Table Upgrade: override [DSDT-ALASKA-A M I ]`. The kernel also sets
the `TAINT_OVERRIDDEN_ACPI_TABLE` flag (`A`), which shows up in any oops report.

Remove with `sudo /usr/local/lib/ga503q-acpi/manage.py uninstall` and reboot.

### Offline validation (acpiexec, DSDT + all 15 SSDTs in firmware order)

| Check | Firmware DSDT | `--swak` | `--xhc` |
|---|---|---|---|
| Load errors | 2× `AE_ALREADY_EXISTS` | same 2 (no new ones) | none |
| `_WAK(4)` | `Notify [PWRB] 0x02` | no notify | `Notify [PWRB] 0x02` |
| `_WAK(3)` | unchanged | unchanged | unchanged |
| `XHC0/XHC1._S0W` | 3 (ASUS) | 3 | 4 (AMD) |
| Bytes changed | — | 3 (constant, OEM rev, checksum) | 4 |

`--swak --xhc` together: 5 bytes changed, zero load errors, no PWRB notify. Hardware
results: `VALIDATION.md`.

## What this does not cover

- Windows' handling of either issue was not examined.
- The "no hardware effect" conclusion for `--xhc` rests on the AML. If your GA503Q's
  `XHC0/XHC1` power resources do more than write POST codes, it does not carry over.
- Other ASUS models may share `SWAK`. Search your disassembled DSDT for
  `Notify (\_SB.PWRB, 0x02)` inside `_WAK`/`SWAK`; the builder only accepts the GA503Q
  header.

## License

MIT for the code and this write-up. ASL excerpts are short quotations from the ASUS/AMD
firmware for the purpose of analysis.
