#!/usr/bin/env bash

# Safer bash scripts
set -euxo pipefail

# Download a zip of $1's release into /tmp, check it against its pinned SHA-256 ($2), and unpack
# $3 from it into ~/.local/bin
install_zip() {
  curl -fsSL -o /tmp/download.zip "$1"
  echo "$2  /tmp/download.zip" | sha256sum -c -
  mkdir -p "$HOME/.local/bin"
  unzip -o /tmp/download.zip "$3" -d "$HOME/.local/bin"
  rm /tmp/download.zip
}
arch=$(dpkg --print-architecture)  # amd64 or arm64

# OpenTofu, the version in .opentofu-version, which CI also installs
tofu_version=$(cat .opentofu-version)
case "$tofu_version-$arch" in
  1.13.11-amd64) tofu_sha256=3bbd03884e96daa05e11c94ae3d785ba4506d945993c636868eb9b847e3298ba ;;
  1.13.11-arm64) tofu_sha256=9ac9aba534832edfa9d667a818841374ec04c3355dd22d746fc3ca66a50f4c6a ;;
  *) echo "Pin the SHA-256 of OpenTofu $tofu_version for $arch here" >&2; exit 1 ;;
esac
install_zip "https://github.com/opentofu/opentofu/releases/download/v${tofu_version}/tofu_${tofu_version}_linux_${arch}.zip" \
  "$tofu_sha256" tofu

# tflint, for its pre-commit hook, with the AWS rules of .tflint.hcl
case "$arch" in
  amd64) tflint_sha256=22be11cadc25cd02401e94c0ccc91aa63467debb8485c2a755d98f4c0a9d1e2e ;;
  arm64) tflint_sha256=1105a0a5ddee7cdac7957a3475571a946b839192ea1bc0c722c6c4686001067e ;;
  *) echo "Pin the SHA-256 of tflint for $arch here" >&2; exit 1 ;;
esac
install_zip "https://github.com/terraform-linters/tflint/releases/download/v0.66.0/tflint_linux_${arch}.zip" \
  "$tflint_sha256" tflint
"$HOME/.local/bin/tflint" --init

# Install Python dependencies
python -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt -r requirements-dev.txt

# Install git hooks
git config --global --add safe.directory "$PWD"
pre-commit install --install-hooks
