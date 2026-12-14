#!/bin/sh
# SPDX-License-Identifier: GPL-2.0-only
# One-line installer for Scarlett CLI on macOS and Linux:
#
#   curl -fsSL https://raw.githubusercontent.com/JAMEZJB/ScarlettCLI/main/install.sh | sh
#
# Downloads the latest standalone release for this computer, checks it against the release's SHA256SUMS,
# and installs it to /usr/local/lib/scarlettcli with the command at /usr/local/bin/scarlettcli (the same
# places as the macOS .pkg). It asks for your password only if /usr/local needs it. To remove it again:
#
#   curl -fsSL https://raw.githubusercontent.com/JAMEZJB/ScarlettCLI/main/install.sh | sh -s -- --uninstall
#
# SCARLETTCLI_PREFIX changes /usr/local. SCARLETTCLI_ASSETS=<folder> installs from local files instead of
# downloading (used to test this script).
set -eu

# Everything is inside main(), called on the last line: if a `curl | sh` download stops part way, the
# shell has only read a function definition, and nothing runs.
main() {
    REPO="JAMEZJB/ScarlettCLI"
    BASE="https://github.com/$REPO/releases/latest/download"
    PREFIX="${SCARLETTCLI_PREFIX:-/usr/local}"
    LIBDIR="$PREFIX/lib/scarlettcli"
    BINLINK="$PREFIX/bin/scarlettcli"

    say() { printf '%s\n' "$*"; }
    fail() { printf 'scarlettcli install: %s\n' "$*" >&2; exit 1; }

    # Run a command, with sudo only when the prefix is not writable by this user.
    as_needed() {
        if [ -w "$PREFIX" ] || { [ ! -e "$PREFIX" ] && [ -w "$(dirname "$PREFIX")" ]; }; then
            "$@"
        else
            command -v sudo >/dev/null 2>&1 || fail "$PREFIX is not writable and sudo is not available"
            sudo "$@"
        fi
    }

    if [ "${1:-}" = "--uninstall" ]; then
        as_needed rm -f "$BINLINK"
        as_needed rm -rf "$LIBDIR"
        say "Scarlett CLI removed from $PREFIX. Your saved presets and backups were left where they are."
        exit 0
    fi

    case "$(uname -s)" in
        Darwin) ASSET="scarlettcli-macos-universal2.tar.gz" ;;
        Linux)
            case "$(uname -m)" in
                x86_64 | amd64) ASSET="scarlettcli-linux-x86_64.tar.gz" ;;
                *) fail "there is no download for $(uname -m) Linux yet; see the README to run it from a checkout" ;;
            esac
            ;;
        *) fail "this script is for macOS and Linux; on Windows use install.ps1" ;;
    esac

    WORK=$(mktemp -d "${TMPDIR:-/tmp}/scarlettcli.XXXXXX")
    trap 'rm -rf "$WORK"' EXIT INT TERM

    if [ -n "${SCARLETTCLI_ASSETS:-}" ]; then
        cp "$SCARLETTCLI_ASSETS/$ASSET" "$SCARLETTCLI_ASSETS/SHA256SUMS" "$WORK/"
    else
        say "Downloading $ASSET ..."
        curl -fsSL -o "$WORK/$ASSET" "$BASE/$ASSET" || fail "could not download $BASE/$ASSET"
        curl -fsSL -o "$WORK/SHA256SUMS" "$BASE/SHA256SUMS" || fail "could not download $BASE/SHA256SUMS"
    fi

    expected=$(awk -v f="$ASSET" '$2 == f || $2 == "*" f { print $1 }' "$WORK/SHA256SUMS")
    [ -n "$expected" ] || fail "$ASSET is not listed in SHA256SUMS"
    if command -v sha256sum >/dev/null 2>&1; then
        actual=$(sha256sum "$WORK/$ASSET" | awk '{ print $1 }')
    else
        actual=$(shasum -a 256 "$WORK/$ASSET" | awk '{ print $1 }')
    fi
    [ "$expected" = "$actual" ] || fail "checksum mismatch for $ASSET: the download is damaged or not the published file"

    mkdir "$WORK/unpacked"
    tar -xzf "$WORK/$ASSET" -C "$WORK/unpacked"
    [ -x "$WORK/unpacked/scarlettcli/scarlettcli" ] || fail "the download does not contain scarlettcli/scarlettcli"

    say "Installing to $LIBDIR ..."
    as_needed mkdir -p "$PREFIX/lib" "$PREFIX/bin"
    as_needed rm -rf "$LIBDIR"
    as_needed cp -R "$WORK/unpacked/scarlettcli" "$LIBDIR"
    as_needed ln -sf "$LIBDIR/scarlettcli" "$BINLINK"

    say "Installed: $("$BINLINK" --version)"
    case ":$PATH:" in
        *":$PREFIX/bin:"*) say "Run 'scarlettcli doctor' to check it can see the Scarlett." ;;
        *) say "$PREFIX/bin is not on your PATH; run it as $BINLINK, or add $PREFIX/bin to PATH." ;;
    esac
    if [ "$(uname -s)" = Linux ]; then
        say "On Linux, two one-off steps as root are needed first (USB access, and switching off the kernel's own"
        say "Scarlett mixer driver); 'scarlettcli doctor' prints them, and the README explains them."
    fi
    say "Focusrite Control 2 must be closed while scarlettcli runs."
}

main "$@"
