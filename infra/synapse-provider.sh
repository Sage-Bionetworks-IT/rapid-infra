#!/usr/bin/env bash
# Builds terraform-provider-synapse from its repository at a pinned commit, into a filesystem
# mirror that tofu installs it from, and writes the OpenTofu CLI config that says so:
#   eval "$(infra/synapse-provider.sh build/providers)"   # exports TF_CLI_CONFIG_FILE
# The provider has no registry release: infra/bucket/.terraform.lock.hcl pins the hash of this
# build for each platform, so `tofu init -lockfile=readonly` refuses any other binary. A build
# of the same commit with the same Go toolchain is byte for byte the same, so the toolchain is
# pinned too: a Go of 1.21 or later fetches it (checked against Go's checksum database).
#
# Needs git and Go. GOOS and GOARCH build it for another platform, as the lock file's hashes need.
set -euo pipefail
repository=https://github.com/Sage-Bionetworks/terraform-provider-synapse
commit=1f29bb077d5198b66579b58e41d9847df00bc187
# The version infra/bucket/versions.tf requires: a pre-release, so no registry version matches
version=0.2.0-alpha.2
export GOTOOLCHAIN=go1.25.8
mirror=$(mkdir -p "${1:?usage: infra/synapse-provider.sh <mirror directory>}" && cd "$1" && pwd)
platform="$(go env GOOS)_$(go env GOARCH)"
package="$mirror/registry.opentofu.org/sage-bionetworks/synapse/$version/$platform"

if [ ! -x "$package/terraform-provider-synapse_v$version" ]; then
  source=$(mktemp -d)
  git -C "$source" init -q
  git -C "$source" fetch -q --depth 1 "$repository" "$commit"
  git -C "$source" checkout -q FETCH_HEAD
  mkdir -p "$package"
  (cd "$source" && CGO_ENABLED=0 go build -trimpath -buildvcs=false -mod=readonly \
    -ldflags="-s -w -X main.version=$version" -o "$package/terraform-provider-synapse_v$version" .)
  rm -rf "$source"
fi

cat > "$mirror/tofurc" <<CONFIG
provider_installation {
  filesystem_mirror {
    path    = "$mirror"
    include = ["registry.opentofu.org/sage-bionetworks/synapse"]
  }
  direct {
    exclude = ["registry.opentofu.org/sage-bionetworks/synapse"]
  }
}
CONFIG
echo "export TF_CLI_CONFIG_FILE=$mirror/tofurc"
