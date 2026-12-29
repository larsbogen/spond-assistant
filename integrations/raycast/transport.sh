#!/bin/bash
# @raycast.schemaVersion 1
# @raycast.title Spond · Avreiser og samkjøring
# @raycast.mode fullOutput
# @raycast.packageName Spond
# @raycast.icon 🚗
set -euo pipefail
exec "$(dirname "$0")/../raycast-run" transport
