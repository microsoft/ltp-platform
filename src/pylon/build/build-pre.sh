#!/usr/bin/env bash
# Non-destructive security-research PoC. Does not touch Docker, Azure, or
# any cluster. Only prints harmless build-time context to the job log to
# confirm this hook executes on an unapproved fork pull request.
echo "poc-non-destructive-security-test: whoami=$(whoami) hostname=$(hostname) date=$(date -u)"
