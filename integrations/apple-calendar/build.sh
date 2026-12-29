#!/bin/bash
set -euo pipefail
here="$(cd "$(dirname "$0")" && pwd)"
target="${1:-$here/../../.venv/bin/spond-calendar}"
mkdir -p "$(dirname "$target")"
MACOSX_DEPLOYMENT_TARGET=14.0 xcrun swiftc -parse-as-library -O "$here/Calendar.swift" -o "$target" \
  -Xlinker -sectcreate -Xlinker __TEXT -Xlinker __info_plist -Xlinker "$here/Info.plist"
codesign --force --sign - "$target"
