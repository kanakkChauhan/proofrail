#!/usr/bin/env bash
# Create the local SeaweedFS bucket (default proofrail-dev). Run once after the first `docker compose up`.
# If the bucket already exists the command may print an error; that is harmless.
set -euo pipefail
bucket="${1:-proofrail-dev}"
printf 'lock\ns3.bucket.create -name %s\nunlock\n' "$bucket" \
  | docker compose exec -T seaweedfs weed shell
