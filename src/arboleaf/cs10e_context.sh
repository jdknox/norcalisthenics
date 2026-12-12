#!/bin/sh
set -eu

# Usage: cs10e_context.sh CONTEXT   e.g. morning, pre-workout, post-workout, rest-day
#        cs10e_context.sh           clears it
# Run on the Pi. The CS10E logger writes CONTEXT into the context column of every measurement
# recorded in the next 2 hours.
context_path=$HOME/.local/share/norcalisthenics/arboleaf/cs10e-context.txt
if [ $# -eq 0 ]; then
    rm -f "$context_path"
    echo 'context cleared'
    exit 0
fi
printf '%s\n' "$*" > "$context_path"
echo "context: $* (for 2 hours)"
