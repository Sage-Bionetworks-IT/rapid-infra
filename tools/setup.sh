#!/usr/bin/env bash

# Safer bash scripts
set -euxo pipefail

# Download a zip of $1's release into a new private temporary file, check it against its pinned
# SHA-256 ($2), and unpack $3 from it into ~/.local/bin
install_zip() {
  local zip
  zip=$(mktemp)
  curl -fsSL -o "$zip" "$1"
  echo "$2  $zip" | "${sha256[@]}" -c -
  mkdir -p "$HOME/.local/bin"
  unzip -o "$zip" "$3" -d "$HOME/.local/bin"
  rm "$zip"
}
# linux or darwin (macOS), and amd64 or arm64
platform=$(uname -s | tr '[:upper:]' '[:lower:]')_$(uname -m | sed 's/x86_64/amd64/; s/aarch64/arm64/')
# macOS has shasum, not sha256sum
if command -v sha256sum > /dev/null; then sha256=(sha256sum); else sha256=(shasum -a 256); fi

# OpenTofu, the version in .opentofu-version, which CI also installs
tofu_version=$(cat .opentofu-version)
case "$tofu_version-$platform" in
  1.13.11-linux_amd64) tofu_sha256=3bbd03884e96daa05e11c94ae3d785ba4506d945993c636868eb9b847e3298ba ;;
  1.13.11-linux_arm64) tofu_sha256=9ac9aba534832edfa9d667a818841374ec04c3355dd22d746fc3ca66a50f4c6a ;;
  1.13.11-darwin_amd64) tofu_sha256=52cb9745f7d2c0c60429afa2f775c5462345baed6888168c1df42b8ac32d873e ;;
  1.13.11-darwin_arm64) tofu_sha256=4566b9368d342ea4761705f2b617a05af78fac37970aa9e7b572bd5027c50449 ;;
  *) echo "Pin the SHA-256 of OpenTofu $tofu_version for $platform here" >&2; exit 1 ;;
esac
install_zip "https://github.com/opentofu/opentofu/releases/download/v${tofu_version}/tofu_${tofu_version}_${platform}.zip" \
  "$tofu_sha256" tofu

# tflint, for its pre-commit hook, with the AWS rules of .tflint.hcl
case "$platform" in
  linux_amd64) tflint_sha256=22be11cadc25cd02401e94c0ccc91aa63467debb8485c2a755d98f4c0a9d1e2e ;;
  linux_arm64) tflint_sha256=1105a0a5ddee7cdac7957a3475571a946b839192ea1bc0c722c6c4686001067e ;;
  darwin_amd64) tflint_sha256=e2d98b60adb2602a252ee9efb036e237edf13c8fda91f4d513d3357e1a01a889 ;;
  darwin_arm64) tflint_sha256=859b26af07ead7e65cee7eec9d050b2e2571dc28395b7a39191cae088cd67803 ;;
  *) echo "Pin the SHA-256 of tflint for $platform here" >&2; exit 1 ;;
esac
install_zip "https://github.com/terraform-linters/tflint/releases/download/v0.66.0/tflint_${platform}.zip" \
  "$tflint_sha256" tflint
"$HOME/.local/bin/tflint" --init

# Install Python dependencies
python3 -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements-dev.txt

# Install git hooks
git config --global --add safe.directory "$PWD"
pre-commit install --install-hooks

# tofu and tflint are in ~/.local/bin, which the tflint hook and every tofu command need on PATH
set +x
case ":$PATH:" in
  *":$HOME/.local/bin:"*) ;;
  *) echo "~/.local/bin is not on PATH: run  export PATH=\"\$HOME/.local/bin:\$PATH\"  in this shell," \
       "and add that line to your shell's profile, such as ~/.zshrc or ~/.bashrc" ;;
esac
