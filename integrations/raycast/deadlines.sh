#!/bin/bash
# @raycast.schemaVersion 1
# @raycast.title Spond · Svarfrister
# @raycast.mode fullOutput
# @raycast.packageName Spond
# @raycast.icon ⏳
set -euo pipefail
exec "$(dirname "$0")/../raycast-run" deadlines
