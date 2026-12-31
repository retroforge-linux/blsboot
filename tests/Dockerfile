# What tests/boot.py runs in: QEMU with U-Boot and edk2, OpenABL 1.4's boot code, and an arm64 kernel. Nothing
# arm64 runs outside QEMU, so any host will do.
FROM debian:trixie AS base
RUN apt-get update && apt-get install -y --no-install-recommends \
      ca-certificates clang cpio device-tree-compiler dosfstools gdisk git gzip lld make mtools python3 \
      qemu-efi-aarch64 qemu-system-arm u-boot-qemu

FROM base AS openabl
RUN git clone -q --depth 1 -b v1.4 https://github.com/OpenHandheldCollective/OpenABL.git /OpenABL \
 && /OpenABL/Scripts/fetch.sh edk2
COPY openabl /build
RUN sh /build/build.sh /OpenABL /openabl.efi

FROM base AS kernel
RUN dpkg --add-architecture arm64 && apt-get update && mkdir /deb && cd /deb \
 && apt-get download busybox-static:arm64 \
      "$(apt-cache depends linux-image-arm64:arm64 | sed -n 's/:arm64$//; s/.*Depends: //p'):arm64" \
 && for deb in *.deb; do dpkg -x "$deb" .; done \
 && mv boot/vmlinuz-* /Image && mv usr/bin/busybox /busybox

FROM base
COPY --from=openabl /openabl.efi /test/
COPY --from=kernel /Image /busybox /test/
