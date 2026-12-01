#!/bin/bash
# Double-click me in Finder to remove the Fusion toolkit add-ins (your parts and PCBs are kept).
cd "$(dirname "$0")" || exit 1
python3 install.py --uninstall
echo
read -r -p "Done. Press Return to close this window."
