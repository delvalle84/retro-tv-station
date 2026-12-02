"""Retro TV Station: a clock-driven television station."""

# A release is this number, tagged v0.1.0 on GitHub. Stations offer it when it's higher than their own.
__version__ = "0.1.0"
# Raise when a release needs install.sh run again (new system packages, boot options or service file), because the
# dashboard's Update button can only replace the station's own files.
SETUP = 1
