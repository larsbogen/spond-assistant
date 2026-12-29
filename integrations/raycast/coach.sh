#!/bin/bash
# @raycast.schemaVersion 1
# @raycast.title Spond · Treneroversikt
# @raycast.mode fullOutput
# @raycast.packageName Spond
# @raycast.icon ⚽
# @raycast.argument1 { "type": "text", "placeholder": "Gruppealias" }
set -euo pipefail
exec "$(dirname "$0")/../raycast-run" coach "${1:-}"
