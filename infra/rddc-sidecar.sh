#!/usr/bin/env bash
# Puts rddc-sidecar, the RDDC model's sidecar validator (https://github.com/Sage-Bionetworks/rddc-sidecar),
# in the folder $1: the static build of release v$version for the Rust target $2, by default this
# machine's, checked against its pinned SHA-256. Prepare runs it on every sidecar
# (src/lambda_prepare/prepare.py), from its bundle's aarch64-unknown-linux-musl build, and the
# tests run this machine's.
set -euo pipefail
version=0.1.0
dir=${1:?usage: infra/rddc-sidecar.sh <folder> [<target>]}
target=${2:-$(uname -m | sed 's/arm64/aarch64/')-$(uname -s | sed 's/Linux/unknown-linux-musl/; s/Darwin/apple-darwin/')}
case $target in
  aarch64-unknown-linux-musl) sha256=0ea28a4ffa1061c57d50d440f2ddd18b93656739f3e9c28ec471cb1ff2415deb ;;
  x86_64-unknown-linux-musl) sha256=56e6f3d1fcbcac2558897554cd737dc6b62f5530675eb949c80ab7bc5400397b ;;
  aarch64-apple-darwin) sha256=4cc15b5036e82536d09a5f48d6d196bfd6bb6cbbadd434d0077d774fcd779826 ;;
  x86_64-apple-darwin) sha256=24150992afb54445c3d77f5addc8f4d356e557d67c4640688b6122c715e2bd0e ;;
  *) echo "rddc-sidecar v$version has no build for $target" >&2; exit 1 ;;
esac
name=rddc-sidecar-v$version-$target
tarball=$(mktemp)
trap 'rm -f "$tarball"' EXIT
curl -fsSL -o "$tarball" "https://github.com/Sage-Bionetworks/rddc-sidecar/releases/download/v$version/$name.tar.gz"
# macOS has shasum, not sha256sum
if command -v sha256sum > /dev/null; then sha256sum=(sha256sum); else sha256sum=(shasum -a 256); fi
echo "$sha256  $tarball" | "${sha256sum[@]}" -c --quiet -
mkdir -p "$dir"
tar -xzf "$tarball" -C "$dir" --strip-components=1 "$name/rddc-sidecar"
