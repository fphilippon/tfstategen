#!/bin/sh
set -eu
umask 077

clouds="aws gcp azure"
case "${1:-}" in
  --aws-stack|--smoke)
    if [ "$#" -ne 1 ]; then
      echo "$1 must be used by itself" >&2
      exit 1
    fi
    if [ "$1" = "--aws-stack" ]; then
      clouds="aws"
    fi
    ;;
  --cloud)
    case "${2:-}" in
      aws|gcp|azure) clouds="$2" ;;
      *) echo "--cloud requires aws, gcp, or azure" >&2; exit 1 ;;
    esac
    ;;
esac

repo=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
assets=$(mktemp -d "$repo/.tfstategen-cloud.XXXXXXXX")
trap 'rm -rf "$assets"' EXIT

version=1.14.0
architecture=$(podman info --format '{{.Host.Arch}}')
archive="terraform_${version}_linux_${architecture}.zip"
checksums="terraform_${version}_SHA256SUMS"
release="https://releases.hashicorp.com/terraform/$version"
(
  cd "$assets"
  curl -fsSLO "$release/$archive"
  curl -fsSLO "$release/$checksums"
  awk -v file="$archive" '$2 == file' "$checksums" | shasum -a 256 -c
  unzip -q "$archive" terraform
  openssl req -x509 -newkey rsa:2048 -nodes -days 1 -subj '/CN=tfstategen test' \
    -addext 'subjectAltName=IP:127.0.0.1,DNS:openidconnect.googleapis.com' \
    -keyout mock.key -out mock.crt 2>/dev/null
)

touch "$assets/mirror.rc"
for cloud in $clouds; do
  env -i "PATH=$PATH" "TF_CLI_CONFIG_FILE=$assets/mirror.rc" CHECKPOINT_DISABLE=1 \
    terraform -chdir="$repo/examples/$cloud" providers mirror \
    "-platform=linux_$architecture" "$assets/mirror"
done

image=docker.io/library/python:3.13-slim-bookworm
mkdir "$assets/wheels"
podman run --rm --http-proxy=false \
  -v "$assets/wheels:/wheels:rw" -v "$repo/tests/requirements-cloud.txt:/requirements.txt:ro" \
  "$image" python -m pip download -q --only-binary=:all: --disable-pip-version-check \
  --dest /wheels -r /requirements.txt

podman run --rm --network none --http-proxy=false \
  --add-host openidconnect.googleapis.com:127.0.0.1 \
  -v "$assets:/assets:ro" -v "$repo:/repo:ro" \
  "$image" sh -ec '
    export PYTHONDONTWRITEBYTECODE=1
    python -m pip install -q --no-index --disable-pip-version-check --root-user-action=ignore \
      --find-links=/assets/wheels -r /repo/tests/requirements-cloud.txt
    case "${1:-}" in
      --aws-stack) exec python /repo/tests/aws_stack_recovery.py ;;
      --smoke) exec python /repo/tests/cloud_import_smoke.py ;;
    esac
    python /repo/tests/catalog_recovery.py "$@"
    if [ "$#" -eq 0 ]; then
      python /repo/tests/aws_stack_recovery.py
      python /repo/tests/cloud_import_smoke.py
    fi
  ' sh "$@"
