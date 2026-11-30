#!/usr/bin/env bash
# Install voiceprint system-wide: a uv-managed venv in /opt/voiceprint, the CLI in /usr/local/bin, the PAM
# helper in /usr/local/lib/voiceprint, the test PAM service, and the model. Does NOT touch sudo/login PAM files.
# Run as your normal user; it uses sudo for the system paths. Needs uv (https://docs.astral.sh/uv/).
set -euo pipefail
cd "$(dirname "$(readlink -f "$0")")"
UV=${UV:-$(command -v uv)} || { echo "uv not found" >&2; exit 1; }
# The interpreter goes under /opt too: uv's default managed-Python dir for root is /root/.local/share/uv,
# which other users cannot read ("bad interpreter: Permission denied" for everyone but root).
export UV_PYTHON_INSTALL_DIR=/opt/voiceprint-python
sudo env UV_PYTHON_INSTALL_DIR=$UV_PYTHON_INSTALL_DIR "$UV" venv --quiet --clear --python 3.12 --managed-python /opt/voiceprint
sudo "$UV" pip install --quiet --python /opt/voiceprint/bin/python --reinstall-package voiceprint-pam .
sudo ln -sf /opt/voiceprint/bin/voiceprint /usr/local/bin/voiceprint
sudo install -D -m 0755 pam/pam-voiceprint /usr/local/lib/voiceprint/pam-voiceprint
sudo install -D -m 0644 pam/voiceprint-test /etc/pam.d/voiceprint-test
sudo /usr/local/bin/voiceprint setup
echo "Installed. Next: sudo voiceprint enroll --user $USER, then: voiceprint test --user $USER"
