#!/bin/bash
# Double-click me in Finder to install the Fusion toolkit add-ins.
cd "$(dirname "$0")" || exit 1
python3 install.py "$@"
echo
read -r -p "Done. Press Return to close this window."
