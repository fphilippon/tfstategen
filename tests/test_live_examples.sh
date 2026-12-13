#!/bin/sh
set -eu
umask 077

usage() {
  echo "Usage: sh tests/test_live_examples.sh {aws|gcp|azure} [--var-file FILE]..." >&2
  exit 1
}

cloud=${1:-}
case "$cloud" in
  aws) expected="Derived aws_s3_bucket.existing" ;;
  gcp) expected="Discovered google_storage_bucket.existing" ;;
  azure) expected="Discovered azurerm_resource_group.existing" ;;
  *) usage ;;
esac
shift

# Accept only input files. Keep the existing resource example and local output fixed.
remaining=$#
while [ "$remaining" -gt 0 ]; do
  [ "$remaining" -ge 2 ] && [ "$1" = "--var-file" ] && [ -f "$2" ] || usage
  var_file=$(CDPATH= cd -- "$(dirname -- "$2")" && pwd)/$(basename -- "$2")
  shift 2
  set -- "$@" --var-file "$var_file"
  remaining=$((remaining - 2))
done

repo=$(CDPATH= cd -- "$(dirname -- "$0")/.." && pwd)
work=$(mktemp -d)
trap 'rm -rf "$work"' EXIT
cp "$repo/examples/$cloud/main.tf" "$repo/examples/$cloud/.terraform.lock.hcl" "$work/"

cd "$repo"
output=$(python3 -m tfstategen recover --config-dir "$work" --verify "$@")
printf '%s\n' "$output"
printf '%s\n' "$output" | grep -Fq "$expected -> "
printf 'PASS %s live recovery\n' "$cloud"
