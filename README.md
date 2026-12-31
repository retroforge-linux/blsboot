# blsboot

A small UEFI program for arm64 that boots [Boot Loader Specification](https://uapi-group.org/specifications/specs/boot_loader_specification/)
entries. It is for firmware that has no menu of its own and only starts `\EFI\BOOT\BOOTAA64.EFI`, such as
U-Boot and edk2.

It does with the entries what [OpenABL](https://github.com/OpenHandheldCollective/OpenABL) does, with OpenABL's
own code for reading and ranking them, so one disk boots with and without OpenABL.
[RetroForge](https://github.com/retroforge-linux/os-build) puts it on its cards.

## What it does

- Reads `\loader\entries\*.conf` on **every FAT partition** of the disk it was started from, and ranks them as
  one list. An A/B system can keep each slot's entry, kernel, initramfs and devicetrees on that slot's own
  partition. systemd-boot reads only the ESP and one XBOOTLDR partition.
- Starts the entry that `loader.conf` names as the default, else the first with tries left. One that fails to
  start falls through to the next.
- Counts tries in the file name, as systemd-boot does: `os-a+3.conf` becomes `os-a+2-1.conf`. U-Boot's FAT
  driver can't rename, so there it writes the new file and deletes the old one.
- Picks the devicetree: the `.dtb` in `\dtbs` on the entry's partition whose root `model` is the board's. It
  applies the firmware's fix-ups to it (`EFI_DT_FIXUP_PROTOCOL`), and never boots with the firmware's own tree.
- Unpacks a gzip kernel (with [libdeflate](https://github.com/ebiggers/libdeflate)) and passes the initramfs
  to the kernel's EFI stub.

It prints nothing unless something fails.

## Using it

Copy `blsbootaa64.efi` to `\EFI\BOOT\BOOTAA64.EFI` on the ESP. The rest of the disk:

    ESP              \EFI\BOOT\BOOTAA64.EFI
                     \loader\loader.conf         default os-a.conf
    any FAT          \loader\entries\os-a+3.conf
    partition        \vmlinuz  \initramfs.img    the files the entry names
                     \dtbs\*.dtb                 one per board

The kernel needs `CONFIG_EFI_STUB`. The CPU needs the CRC-32 instructions, which are optional in ARMv8.0.

### The device picker

When no `.dtb` has the model the firmware gives, or the firmware gives none, it lists the models of the
`.dtb` files and asks. Volume or arrow keys move, Power or Enter picks. The pick is kept on the ESP in
`\loader\blsboot-device`, with the name the firmware gives the board, so a disk moved to another board is asked
again. To change a pick, hold a volume or arrow key while it starts, or delete that file.

After 30 seconds without a key it boots the match. With no match it starts nothing, and the firmware goes on to
its next boot option.

If the firmware passes no buttons to UEFI programs, write the file by hand. One line is enough:

    model Retroid Pocket 5

### Under OpenABL

OpenABL 1.3 and older boot the entries themselves and never start this. OpenABL 1.4 starts it ahead of the
entries. It then follows OpenABL's *Device model* setting and asks nothing. OpenABL reads that model's
devicetree from the ESP, so put `\dtbs` there too.

### When something goes wrong

An empty file `\loader\blsboot-verbose` on the ESP turns on a log of every step, and a five-second pause before
the kernel starts.

### Not supported

Unified kernel images, entries that start an EFI program, the `devicetree` and `devicetree-overlay` keys, a menu
of entries, the `loader.conf` timeout, and Secure Boot signing.

## Building

Needs clang, lld and make.

    git clone --recurse-submodules https://github.com/retroforge-linux/blsboot
    cd blsboot
    make

That makes `blsbootaa64.efi`. No edk2 or gnu-efi is needed.

## Testing

    make test

This boots the loader in QEMU on U-Boot, edk2 and OpenABL 1.4, from disks with two slots, and checks which slot
and devicetree start, the tries, and the picker. It needs docker or podman and nothing else, on any host. The
first run builds the container too. `tests/run.sh openabl` runs only the cases with that word in their name.

## License

GPL-3.0-or-later, as the OpenABL code it is built with. libdeflate is MIT.
