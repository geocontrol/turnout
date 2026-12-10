#!/bin/sh
# Install a built Turnout .deb into a clean Debian container and run
# tests/test_packaged.py against it, as an ordinary user.
#
#   tools/test_packaged_deb.sh dist/turnout_0.1.0-1~debian-bookworm_amd64.deb [image]
#
# The image defaults to debian:bookworm; use the one the .deb was built for.
# Needs Docker. With Docker Desktop, the repo must be under a shared folder
# (your home folder is shared by default).
set -eu

deb=${1:?usage: $0 path/to/turnout.deb [image]}
image=${2:-debian:bookworm}
root=$(cd "$(dirname "$0")/.." && pwd)
deb_dir=$(cd "$(dirname "$deb")" && pwd)
deb_name=$(basename "$deb")

docker run --rm \
  -v "$deb_dir:/dist:ro" \
  -v "$root/tests:/src:ro" \
  "$image" sh -euc "
    apt-get update -qq >/dev/null
    apt-get install -y -qq /dist/$deb_name python3-pytest python3-httpx >/dev/null
    useradd -m organiser
    cp /src/test_packaged.py /home/organiser/
    chown organiser /home/organiser/test_packaged.py
    su organiser -c 'cd ~ && TURNOUT_PACKAGED_APP=/usr/bin/turnout \
      python3 -m pytest -v -p no:cacheprovider test_packaged.py'
  "
