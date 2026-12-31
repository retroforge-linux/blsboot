#!/bin/sh
# SPDX-License-Identifier: GPL-3.0-or-later
# Builds the loader in a container and boots it in QEMU there (tests/boot.py). Needs docker or podman.
#
#   tests/run.sh [word...]     every case, or those with one of the words in their name
set -eu
cd "$(dirname "$0")/.."
container=${CONTAINER:-$(command -v docker >/dev/null 2>&1 && echo docker || echo podman)}
"$container" build -q -t blsboot-test tests >/dev/null
# label=disable: on SELinux hosts the container could not read the checkout otherwise.
exec "$container" run --rm --init --security-opt label=disable -v "$PWD:/src:ro" blsboot-test sh -c '
  mkdir /build && cp /src/Makefile /src/*.c /src/*.h /build
  make -s -C /build OPENABL=/src/OpenABL LIBDEFLATE=/src/libdeflate
  exec python3 /src/tests/boot.py /build/blsbootaa64.efi "$@"' sh "$@"
