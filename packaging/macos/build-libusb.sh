#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# Builds a universal (Apple Silicon + Intel) libusb from the release source tarball, for the macOS download.
# Prints the path of the built library. Usage: sh packaging/macos/build-libusb.sh <work folder>
set -eu
VERSION=1.0.30
SHA256=fea36f34f9156400209595e300840767ab1a385ede1dc7ee893015aea9c6dbaf   # matches Homebrew's libusb formula
URL="https://github.com/libusb/libusb/releases/download/v$VERSION/libusb-$VERSION.tar.bz2"
WORK="${1:?work folder}"
mkdir -p "$WORK"
cd "$WORK"
[ -f "libusb-$VERSION.tar.bz2" ] || curl -fsSL -o "libusb-$VERSION.tar.bz2" "$URL" >&2
echo "$SHA256  libusb-$VERSION.tar.bz2" | shasum -a 256 -c - >&2
rm -rf "libusb-$VERSION" install
tar -xjf "libusb-$VERSION.tar.bz2"
cd "libusb-$VERSION"
export MACOSX_DEPLOYMENT_TARGET=11.0
./configure --quiet --prefix="$WORK/install" --disable-static \
    CFLAGS="-arch arm64 -arch x86_64 -O2" LDFLAGS="-arch arm64 -arch x86_64" >&2
make -s -j4 >&2
make -s install >&2
LIB="$WORK/install/lib/libusb-1.0.0.dylib"
# The library names itself by its build path; give it a neutral name so no build folder ends up in the download.
install_name_tool -id "@rpath/libusb-1.0.0.dylib" "$LIB"
codesign --force --sign - "$LIB" >&2
lipo -archs "$LIB" | grep -q 'x86_64' && lipo -archs "$LIB" | grep -q 'arm64' || { echo "not universal: $LIB" >&2; exit 1; }
echo "$LIB"
