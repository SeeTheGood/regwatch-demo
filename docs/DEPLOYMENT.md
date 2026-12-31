# Hosting the disposable RegWatch demo

This is an anonymous public exercise, not a service for handling real compliance
data. **Only publish the clean demo export.** Keep the development workspace,
its parent directory and their Git histories private. Docker ignores control the
image build; they do not control what a Git provider or hosting service receives.

## 1. Prepare an export locally

Run from the RegWatch directory with Python 3.12. Choose a new destination
outside any repository. This step neither creates a repository nor uploads files.

```sh
python3.12 deploy/export_demo.py "$HOME/regwatch-demo-export"
cd "$HOME/regwatch-demo-export"
python3.12 -c 'from pathlib import Path; print(*sorted(str(p) for p in Path(".").rglob("*") if p.is_file()), sep="\n")'
```

The [exporter](../deploy/export_demo.py) checks the literal paths in
[`.dockerignore`](../.dockerignore) against the [Dockerfile](../Dockerfile)
and copies those files plus a short list of deployment and documentation
files. It rejects symlinked sources and will not overwrite an existing export.
The runtime includes only the web application, its direct dependency list,
fictional policies, a six-source registry and the six corresponding feed files.
No environment files, historical output, local profiles, media, tests, alternative
UIs, synthetic feeds or live-source registry belong in the export.

Review the filenames **and contents** before sharing. An allowlist cannot
identify personal information added inside an allowed file. Check source URLs,
text, release permissions and attribution for the public excerpts. Do not copy
a working tree over an old export. Repeat with a fresh directory after changes.

## 2. Check the image locally

Use **the export root** as the build context. No `.env`, credentials, host
mounts, database or persistent disk are needed.

```sh
docker build -t regwatch-demo:local .
docker run --rm --read-only --tmpfs /tmp:mode=1777 \
  -p 127.0.0.1:10000:10000 regwatch-demo:local
```

In another terminal, run `curl -fsS http://127.0.0.1:10000/api/health`.
Expect `status: "ok"` and `demo_mode: true`. A probe without a cookie checks
liveness only. Run the checks below to exercise an actual workflow. Without
Docker, use the [local Python instructions](../README.md#run-locally).

## 3. Publish only after approval

1. With permission to share, put **only the reviewed export** in a standalone
   Git repository with a clean history. The repository can be private. Render
   needs read access; reviewers need only the public web URL.
2. In the Render dashboard, select **New → Blueprint**, connect that repository
   and select its [render.yaml](../render.yaml) at the root. Check the proposed
   changes before applying. Expect **one Free Docker web service**, one instance,
   no disk, no database, no additional services, no secret prompts. Never accept
   a paid replacement. If Free is unavailable or any cost is unacceptable, stop.
3. Verify [Free limits](https://render.com/docs/free) and workspace billing.
   Free compute is not a guarantee of zero cost: bandwidth and build-minute
   overages can be billed where a payment method is present. For a strict
   no-spend deployment use a workspace that cannot incur overage charges.
4. Apply only once publication is authorised. The initial sync can publish the
   service. `autoDeployTrigger: "off"` disables subsequent commit-triggered
   deployments; separately review Blueprint sync settings. Do not override the
   Docker command, add environment groups or attach secrets. Use the HTTPS URL
   supplied by Render. A Free instance can sleep after 15 minutes without
   inbound traffic. Reopening it may require a cold start and a fresh scan.
5. Repeat the checks below over HTTPS before sharing the link. Suspend the
   service if a check fails or when the review period ends.

## What to verify

1. Open two independent browser profiles, not two tabs. In the first, select
   **Start sample scan**. BaFin evidence should open directly. The second
   profile should still have no scan.
2. Follow the [walkthrough](../README.md). **Review & decide** should have
   no default decision. Save an approval with edits and a fictional reason.
   On the receipt, **View decision in audit trail** should show only that
   publication. Expand an event, then select **Show all events**.
3. Open **Review queue**. Check **Scan summary** for eight publications
   from six regulators. The decided case should appear under **Show all
   publications**, not in the pending list. Check **Menu → My tasks**.
4. Scan in the second profile. No decision, task or note should carry over.
   Choose **Menu → Restart demo** in the first. Only its work should reset.
5. On HTTPS, verify the `__Host-regwatch_demo` cookie has `Secure`, `HttpOnly`,
   `SameSite=Lax`, `Path=/` and no `Domain`. Never copy or share its value.

## Operating assumptions

- The image runs unprivileged. Uvicorn binds `0.0.0.0:$PORT` (default `10000`)
  with one worker. Keep **one process and one instance**: graph checkpoints and
  the session registry are process-local. Temporary files require writable
  scratch space. The service must not mount a shared output directory.
- [Render terminates HTTPS](https://render.com/docs/web-services) and forwards
  HTTP to Uvicorn. Serve the page and API on the same public hostname. The
  middleware sets a secure cookie for public hosts even on the internal HTTP
  hop and checks browser POST origins against **HTTPS + Host**. Preserve the
  public `Host` and `Origin` headers; do not add a separate API domain,
  cross-origin embed, shared response cache or wildcard proxy trust.
- `REGWATCH_DEMO=1` selects [isolated sessions](../ui/demo.py).
  `REGWATCH_USE_LLM=0` keeps hosted reasoning off. The demo explicitly uses
  the offline reasoner and bundled files. Dependency installation requires
  network access at build time. This configuration is not a network firewall.
- A cookie identifies a session, not a person. Tabs sharing that cookie share
  work. The server fixes the reviewer label to **John Johnson** and restricts
  owners to sample roles, that reviewer or unassigned. Notes are limited to
  2,000 characters. Use **fictional data only**: notes enter the temporary audit
  record, and the host may retain operational logs or request metadata.
- A successful `POST /api/run` replaces the visitor's sample. The idle limit
  is 30 minutes; a running event stream does not extend it. Restarts, redeploys
  and sleep can end sessions earlier. There is no durable recovery or login.
- The demo allows 32 session slots, three concurrent scans across visitors and
  three event streams per visitor. These limits do not guarantee capacity or
  prevent abuse. Avoid extra tabs and retry later if the demo is busy.
- Do not expose the non-demo workspace. Real use would require authenticated
  identities, role-based authorisation, durable and independently protected
  records, retention controls and oversight of automated exclusions.
