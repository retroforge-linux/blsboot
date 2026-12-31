#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Builds main.c with an OpenABL source tree, whose Scripts/fetch.sh edk2 has run:
#
#   build.sh <OpenABL tree> <out.efi>
set -eu
here=$(cd "$(dirname "$0")" && pwd) out=$2 obj=$(mktemp -d)
cd "$1"
edk2=$PWD/build/edk2 fdt=$PWD/build/edk2/EmbeddedPkg/Library/FdtLib
printf '#define %s "'"$(cat VERSION)"'"\n' MENU_VERSION ABL_VERSION >"$obj/version.h"

# The flags of OpenABL's Makefile.
flags="-target aarch64-unknown-windows -ffreestanding -fno-stack-protector -fshort-wchar -fno-math-errno -Oz
  -ffunction-sections -fdata-sections -std=gnu11 -w"
for dir in MdePkg/Include MdePkg/Include/AArch64 MdeModulePkg/Include EmbeddedPkg/Include QcomModulePkg/Include; do
  flags="$flags -isystem $edk2/$dir"
done
own="-DOABL_UEFI -include $obj/version.h -IRt/Include -I."

# Every function of libfdt, fdt_x and _fdt_x, as q_fdt_x and q__fdt_x.
cat "$fdt"/fdt.c "$fdt"/fdt_ro.c "$fdt"/fdt_rw.c "$fdt"/fdt_wip.c "$fdt"/libfdt_internal.h \
    "$edk2"/EmbeddedPkg/Include/libfdt.h | grep -oE '\b_?fdt_[a-z_0-9]+\b' | sort -u |
  grep -vE '^fdt_(header|property|node_header|reserve_entry)$' | sed 's/.*/#define & q_&/' >"$obj/names.h"

for c in Base/*.c Core/*.c Efi/*.c Boot/*.c Rt/*.c "$here/main.c"; do
  echo "$own -c $c -o $obj/$(echo "$c" | tr / _).o"
done >"$obj/list"
for c in fdt fdt_ro fdt_rw fdt_wip; do
  echo "-include $edk2/MdePkg/Include/Uefi.h -include $obj/names.h -I$fdt -c $fdt/$c.c -o $obj/lib$c.o"
done >>"$obj/list"
echo "-fno-builtin -c $here/edk2lib.c -o $obj/edk2lib.o" >>"$obj/list"
export flags
xargs -P "$(nproc)" -I{} sh -c 'clang $flags {}' <"$obj/list"
lld-link /entry:efi_main /nodefaultlib /machine:arm64 /opt:ref /subsystem:efi_application "/out:$out" "$obj"/*.o
rm -r "$obj"
