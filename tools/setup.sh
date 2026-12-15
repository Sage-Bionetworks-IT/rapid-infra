#!/usr/bin/env bash

# Safer bash scripts
set -euxo pipefail

# Install the Pulumi CLI, which runs the program in infra/
curl -fsSL https://get.pulumi.com | sh -s -- --version 3.280.0

# Install Python dependencies
python -m venv .venv
source .venv/bin/activate
pip install --upgrade pip
pip install -r requirements.txt -r requirements-dev.txt

# The Pulumi program's own environment (infra/Pulumi.yaml), which infra/deploy.sh also runs
# infra/projects.py in
python -m venv infra/.venv
infra/.venv/bin/pip install -r requirements.txt

# Install git hooks
git config --global --add safe.directory "$PWD"
pre-commit install --install-hooks
