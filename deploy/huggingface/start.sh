#!/bin/sh
# Container start: load the invented demo dealers on a fresh disk, then serve the platform.
set -e
cd /home/user/app
if [ -z "$GTM_APP_PASSWORD" ]; then
  echo "GTM_APP_PASSWORD is not set: add it under Settings > Variables and secrets." >&2
  exit 1
fi
if [ ! -f data/gtm.db ]; then
  echo "First start: loading the demo dealers..." >&2
  gtm leads load data_synthetic/leads.jsonl >/dev/null
  gtm leads score >/dev/null
  gtm groups list >/dev/null
fi
exec gtm serve --host 0.0.0.0 --port 7860
