#!/bin/sh
# Install the zing-escpos CUPS filter and PPD, and create the print queue.
#
#   ./install.sh                       # install the files only
#   ./install.sh 'usb://...' [queue]   # also create the queue
#
# Run as root for a system install.

set -eu

here=$(cd "$(dirname "$0")" && pwd)
serverbin=$(cups-config --serverbin 2>/dev/null || echo /usr/lib/cups)
filter_dir=$serverbin/filter
queue=${2:-Zing}

if [ "$(id -u)" -ne 0 ]; then
    echo "run as root: sudo $0 $*" >&2
    exit 1
fi

command -v pdftoppm >/dev/null 2>&1 || {
    echo "pdftoppm is required (poppler-utils / poppler)" >&2
    exit 1
}

install -o root -g root -m 755 "$here/zing-escpos" "$filter_dir/zing-escpos"
echo "installed $filter_dir/zing-escpos"

if [ ! -e /etc/zing-escpos.conf ]; then
    install -o root -g root -m 644 "$here/zing-escpos.conf.example" /etc/zing-escpos.conf
    echo "installed /etc/zing-escpos.conf (edit the geometry to match your stock)"
else
    echo "kept existing /etc/zing-escpos.conf"
fi

if [ $# -ge 1 ]; then
    uri=$1
    lpadmin -p "$queue" -E -v "$uri" -P "$here/ZingEscPos.ppd" -o printer-is-shared=true
    echo "created queue '$queue' for $uri"
    echo "check it with: lpstat -p $queue -l"
else
    echo
    echo "no device URI given, so no queue was created. Find it with:"
    echo "    lpinfo -v | grep -i usb"
    echo "then:"
    echo "    lpadmin -p $queue -E -v '<uri>' -P $here/ZingEscPos.ppd -o printer-is-shared=true"
fi
