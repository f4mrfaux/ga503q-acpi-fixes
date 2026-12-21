# Validation

Machine: ASUS ROG Zephyrus G15 GA503QR, BIOS 418, kernel 7.3.9 (OGC build),
`CONFIG_ACPI_TABLE_UPGRADE=y`.

## Done

- **Static analysis:** BIOS images 412, 416 and 418 (SHA-256 checked against ASUS) all
  contain the collision. AMD's XHCI SSDT body is identical in all three and in the live
  tables.
- **Builder:** the output differs from the firmware DSDT in exactly 4 bytes (checksum,
  OEM revision, 2× `_`→`X`). Running the builder on its own output is refused.
- **acpiexec:** loads with zero errors. `XHC0/XHC1._S0W` = 4. The only namespace diffs are
  the intended ones (see README).
- **Guard fingerprint:** identical within one boot and across a reboot without the override
  (`516c8794…` on both boots). The firmware-patched DSDT was also byte-identical across
  that reboot.

## Pending (on hardware)

1. Boot with the override:
   - `Table Upgrade: override [DSDT-ALASKA-A M I ]` is logged;
   - no `_S0W` errors;
   - the guard reports "fingerprint unchanged";
   - USB keyboard, Bluetooth and fingerprint reader all work.
2. s2idle with the override:
   - wake from the internal keyboard, a Bluetooth device and the lid;
   - `/sys/power/suspend_stats/last_hw_sleep` and battery drain compared with the same
     test before the override.
3. Guard trip test: change the stored fingerprint, reboot, and confirm the override is
   disarmed and the system boots on the firmware DSDT.
