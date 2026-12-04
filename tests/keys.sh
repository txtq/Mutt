#!/bin/bash
# Fingerprint sign-in (5f, inside the Mac app only): Mutt keeps a key's public half and signs in
# whoever signs a fresh challenge with it. P-256 against the RFC 6979 vectors, then the rules.
exec python3 "$(dirname "$0")/keys.py" "$1"
