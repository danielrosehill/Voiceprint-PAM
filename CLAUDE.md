# Voiceprint-PAM

Public, generic. Release tier: **small** (tags `v1.0`, `v1.1`, ...). Read README.md.

- One module, `voiceprint_pam/cli.py`; PAM glue in `pam/`; `install.sh` installs to /opt/voiceprint + /usr/local.
- Never commit voiceprints, audio or anyone's personal details. User data lives in /etc/voiceprint on the machine.
- Any failure in `verify` must exit non-zero quickly: PAM then falls back to the password. Never block login.
- Test with the `voiceprint-test` PAM service (pamtester), not by editing /etc/pam.d/sudo or login files.
