#!/bin/sh
set -eu

# Usage: cs10e_context.sh pre_workout|post_workout|test
#        cs10e_context.sh           clears it
# Run on the Pi. The CS10E logger writes the context into the context column of every
# measurement recorded in the next 2 hours. The same list is in pi_arboleaf_dashboard.py;
# 'reference' comes from the impedance reference picked on the protein site.
context_path=$HOME/.local/share/norcalisthenics/arboleaf/cs10e-context.txt
if [ $# -eq 0 ]; then
    rm -f "$context_path"
    echo 'context cleared'
    exit 0
fi
case $1 in
    pre_workout|post_workout|test) ;;
    *) echo 'context must be pre_workout, post_workout or test' >&2; exit 2 ;;
esac
printf '%s\n' "$1" > "$context_path"
echo "context: $1 (for 2 hours)"
