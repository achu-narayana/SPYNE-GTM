# Comp AI CRM in GitHub Codespaces (demo)

The CRM ([trycompai/crm](https://github.com/trycompai/crm), MIT, tested on v1.16.0) is too
heavy for a laptop with little free memory. It runs in a free GitHub codespace instead:
2 cores, 8 GB, about 60 hours a month on the free plan.

**Demo data only.** The connector refuses any domain that isn't a reserved test domain
(`.test`, `.example`, `.invalid`, `example.com/net/org`). The CRM's own research agent,
enrichment and mail sync are not used. Telemetry is off.

## Lifecycle
- The codespace stops after **30 minutes** without use. A stopped codespace keeps its files.
- It is **deleted after 3 days stopped**, together with the CRM database. Run the setup
  again if that happens.
- Free hours are used only while it runs. Stop it when you're done:
  `gh codespace stop -c <name>`.

## One-time setup (done on 2026-11-30)
The repo has no devcontainer, and the default image's Docker was not running, so Postgres
comes from apt.

```bash
gh auth refresh -h github.com -s codespace
gh codespace create -R trycompai/crm -b release -m basicLinux32gb \
  --idle-timeout 30m --retention-period 72h -d spyne-gtm-crm
```

Then, inside the codespace (`gh codespace ssh -c <name>`):

```bash
sudo apt-get update && sudo apt-get install -y postgresql && sudo service postgresql start
sudo su - postgres -c "psql -c \"ALTER USER postgres PASSWORD 'postgres';\" && createdb crm && createdb crm_test"
curl -fsSL https://bun.sh/install | bash -s "bun-v1.4.0"
cd /workspaces/crm && cp .env.example .env
# In .env set: BETTER_AUTH_SECRET (openssl rand -base64 32), ALLOWED_SIGN_IN="demo@spyne-gtm.test",
# and add CRM_TELEMETRY_DISABLED=1 and DO_NOT_TRACK=1.
~/.bun/bin/bun install && ~/.bun/bin/bun run db:deploy && ~/.bun/bin/bun run db:seed
```

Sign-in without Google: the CRM's `dev-session` helper creates a local user and prints a
session cookie (refused when `NODE_ENV=production`). That session created the API key
(`POST /rest/api-keys`, 30 days). The key went straight into the laptop's `.env` as
`CRM_API_KEY` and was never printed.

## Every time (after the codespace has stopped)

```bash
# 1. Start the database and the API inside the codespace
gh codespace ssh -c <name> -- 'sudo service postgresql start; cd /workspaces/crm; \
  nohup ~/.bun/bin/bun run dev --filter=api > /tmp/api.log 2>&1 &'
# 2. On the laptop, keep this running in its own terminal (private forward, no public port)
gh codespace ports forward 3001:3001 -c <name>
```

`CRM_BASE_URL=http://localhost:3001/rest` in `.env`. Check the connection:
`gtm crm check` (once the command exists) or the test in `tests/test_crm.py`.

To view the CRM screens, start everything with `bun run dev` (app on port 3000) and forward
both 3000 and 3001.

## API facts the connector relies on (v1.16.0)
| Need | Call |
|---|---|
| Auth | header `x-api-key: crm_...` |
| Find company | `POST /rest/companies/search {"q": domain}` |
| Create company | `POST /rest/companies {"name", "domain"}` |
| Custom values | `PATCH /rest/companies/{id} {"data": {"fields": {...}}}`. A field must be created first with `POST /rest/fields`, and its key comes from the label |
| List fields | `GET /rest/fields?entity=COMPANY` |
| Deal | `POST /rest/deals {"name", "companyId", "ownerId", "stage"}`; `PATCH /rest/deals/{id}/stage` |
| Owner | `POST /rest/workspace/members/search` |
| Note / task | `POST /rest/activities {"type": "NOTE"/"TASK", ...}` |
