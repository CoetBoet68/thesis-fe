# IT Meeting Assistant

[Reproduce the thesis results](evaluation/README.md)

The React and TypeScript workspace in `ui/` talks to a same-origin FastAPI bridge under `/api`. The bridge in `app/` coordinates chat history, intent classification, mapping, provider requests and language model responses. It streams newline-delimited JSON and keeps upstream credentials on the server.

## Before editing

Open a real Jira KAN issue and link its scheduled work session in Google Calendar. Keep the event attendee list empty unless explicitly requested. Use a topic branch and include the assigned issue key and Jira link in the [pull request](.github/pull_request_template.md). Keep calendar links, personal information and deployment details private.

## Run locally

Use Python 3.12 and Node 24 with npm. From this repository's root, prepare the backend and build the UI.

```sh
python3.12 -m venv .venv
source .venv/bin/activate
python -m pip install -r requirements.txt
npm --prefix ui ci
npm --prefix ui run build
uvicorn main:app --app-dir app --host 127.0.0.1 --port 8501
```

Open [the built app](http://127.0.0.1:8501/). For hot reload, keep Uvicorn running and use `npm --prefix ui run dev` in another terminal. Open the Vite address it prints. Vite proxies `/api` to the backend on port 8501.

### Backend settings

The five internal clients use mutual TLS and verify the exact service names below. For local work, use the test fixtures or isolated services with matching names and a test CA. Store service credentials in the backend environment. Keep them out of the Vite bundle, browser storage and Docker build arguments.

| Purpose | Variables |
| --- | --- |
| History | `HISTORY_BASE_URL` defaults to `https://thesis-history.assistant.svc.cluster.local` |
| Classification | `BERT_BASE_URL` defaults to `https://thesis-bert.assistant.svc.cluster.local` |
| Mapping | `MAPPER_BASE_URL` defaults to `https://thesis-mapper.assistant.svc.cluster.local` |
| Summarisation | `LLM_BASE_URL` defaults to `https://thesis-llm.assistant.svc.cluster.local` |
| Provider API | `API_BASE_URL` defaults to `https://thesis-api.assistant.svc.cluster.local` |
| Model authentication | `BERT_API_TOKEN`, `MAPPER_API_TOKEN`, `LLM_API_TOKEN` |
| Service authentication | `API_BASIC_USER`, `API_BASIC_PASSWORD`, `HISTORY_BASIC_USER`, `HISTORY_BASIC_PASSWORD` |
| Additional trusted hostnames | `FRONTEND_ALLOWED_HOSTS` as a comma-separated list without ports |

Leave each root unset or set it to the exact default, without a trailing slash. Mount the private CA, workspace client certificate and client key read-only as `ca.crt`, `tls.crt` and `tls.key` in `/run/assistant-api-tls`. Each service must present a certificate for its own DNS name and require the workspace client certificate. The bridge rejects plain HTTP, other origins, redirects, absent TLS files and missing service authentication. Models use `X-API-Key`. History and the provider API use Basic authentication. A successful health probe does not establish that the services are reachable.

See [app/config.py](app/config.py) for timeouts. Start with mock data for write operations. Check that canceling a proposed provider write leaves the target unchanged and that approval executes it once.

## Test and package

Run these commands from the repository root with the Python environment active. The backend tests use HTTPX as a test-only dependency. The TLS tests create short-lived certificates and use loopback sockets. To exercise the account tests, install PostgreSQL server tools locally and run the suite as a non-root user.

```sh
python -m pip install httpx
python -B -m unittest discover -s tests -v
npm --prefix ui test
npm --prefix ui run build
docker build -t assistant-app:local .
docker run --rm -p 127.0.0.1:8501:8501 assistant-app:local
```

Use the repository directory as the build context. Review new public assets and include them in [the Docker allowlist](.dockerignore). Keep private settings outside the build context and pass a test profile with `--env-file` at runtime for connected tests.

Stop the local Uvicorn process before starting the container on the same port. Verify `curl -fsS http://127.0.0.1:8501/_stcore/health` returns `ok`, then check the rendered UI. A healthy HTTP response alone does not verify downstream services.

The [Dockerfile](Dockerfile) builds static assets with Node and starts one non-root Python worker. Keep one worker while pending confirmations are in memory. Forward the public host and origin through the proxy and preserve streaming. Restrict access to trusted users at the network boundary. A push to `main` triggers the [image workflow](.github/workflows/build-and-push.yaml). Verify the deployed digest and record the result on the linked Jira ticket.

## Accounts and deployment order

1. Prepare all five HTTPS backends before switching the bridge. Verify that history echoes the authenticated owner header and that foreign chat IDs return 404. Retain the ownership schema during recovery.
2. Provide `AUTH_DATABASE_URL` for a dedicated private PostgreSQL database, `AUTH_OWNER_EMAIL`, `AUTH_OWNER_NAME` and an Argon2id `AUTH_OWNER_PASSWORD_HASH` to bootstrap the owner. The password hash is only used on first creation. These go in server-side configuration. The service fails closed if it cannot load the account database.
3. Configure PostgreSQL verification with `PGSSLMODE=verify-full` and `PGSSLROOTCERT` pointing at the server CA. Use the DNS name on the database certificate in `AUTH_DATABASE_URL` and omit conflicting TLS parameters from the URL. Psycopg inherits these libpq settings for both bootstrap and subsequent sessions.
4. Deploy the bridge with a secure HTTPS origin. Only the health, static and sign-in surfaces are public. The session cookie is Secure, HttpOnly and host-only. Sessions expire after 12 hours. Signing out revokes the current session. A password change revokes prior sessions. Never roll back to the unauthenticated workspace after enabling accounts.
5. To enable Google Identity Services, register a web client with the exact authorised origin, then set the public `GOOGLE_CLIENT_ID` in the server configuration and restart the bridge. No Google client secret is needed for this identity flow. The backend verifies the ID token and binds the subject to a pre-provisioned Gmail or Workspace identity. Google sign-in grants no Calendar access.
6. The owner retains the original history and training controls. Other accounts can manage private chats and summarise their own meeting notes. Each user needs a linked provider and selected resource, including the owner. Verify both roles after updating.

## Personal connections

The API service needs authenticated `/personal/` routes. The workspace and provider API do not use shared provider credentials. Keep every secret in the server environment and back up the account database and encryption key separately. Do not put secret values in Vite variables, log lines or examples.

* Set `OAUTH_PUBLIC_ORIGIN` to the canonical HTTPS origin and `CONNECTIONS_KEY` to a persistent random 32-byte key encoded as padded URL-safe Base64. Loss or replacement of this key prevents decryption. Keep callback query parameters out of proxy logs.
* Register a GitHub App with expiring user tokens, pull request read/write and metadata read. Use `GITHUB_OAUTH_CLIENT_ID`, `GITHUB_OAUTH_CLIENT_SECRET` and `GITHUB_APP_SLUG`. Choose the GitHub account or organization to use. The All repositories installation covers the whole space, including future repositories. A limited installation restricts the available set. The callback path is `/oauth/callback/github`.
* Register an Atlassian OAuth 2.0 integration with Jira issue read/write and user read. Use `JIRA_OAUTH_CLIENT_ID` and `JIRA_OAUTH_CLIENT_SECRET`. The callback path is `/oauth/callback/jira`. Authorise each site explicitly. Remove provider grants from Atlassian Connected apps when disconnecting.
* Enable the Calendar API for the Google web client. Use `GOOGLE_CLIENT_ID` and server-only `GOOGLE_CLIENT_SECRET`. Allow the exact JavaScript origin and callback path `/oauth/callback/calendar`. The consent flow asks for the email identity, calendar list and event access separately from login.
* Open Connections, link an identity and select a target. Validate the destination before confirming a write. Switching or disconnecting invalidates old approvals. Removing an active account leaves the service disconnected. Select a linked account and target to start using it again.
* Account creation stays off. A future restricted pilot requires both `AUTH_REGISTRATION_ENABLED=1` and `AUTH_REGISTRATION_EMAIL_ALLOWLIST` with comma-separated addresses. An allowlist alone cannot verify email ownership. Use controlled testing only until invitation or verification is implemented. Sign-ups are local-only. Keep developer provisioning disabled in deployment.

## Using the workspace

For GitHub, try `List open pull requests`, `List open pull requests in owner/repo`, or `Show owner/repo#5`. For a write, use `Comment on owner/repo#5: Ready for review.` with the correct repository and number. Confirm the linked PR and exact comment in the preview. The API checks that the repository belongs to the installation and the number identifies a pull request.

The GitHub shortcut shows the selected installation's recent open pull requests. In chat, use one of these questions to narrow the results. Each filtered answer names the condition it used. Add `in owner/repo` at the end to search one repository within that installation.

| Request | What the list includes |
| --- | --- |
| Which PRs need review? | Open pull requests that require review before merge |
| Which PRs need my review? | Open pull requests where your GitHub identity was directly asked to review, excluding team-only requests |
| List unreviewed PRs | Open pull requests without any reviews |
| List my open pull requests | Open pull requests you authored |
| Are there any open PRs for me? | Open pull requests assigned to you |

These are separate [GitHub search filters](https://docs.github.com/en/search-github/searching-on-github/searching-issues-and-pull-requests#search-by-pull-request-review-status-and-reviewer). The app checks that the provider API applied the same filter before showing the page, including empty responses. Deploy the API first. Older versions of the API do not confirm a filter, so a filtered read will show an error until the two services agree.

For a Jira comment, use `Comment on KAN-123: Ready for review.` with the actual issue key and text. The server extracts one key and the comment after the colon from your request. Check the preview and confirm once. Ambiguous targets and keys outside the configured project are rejected. Debug mode keeps the original prediction for comparison when it differs from the proposed action.

Use your initials to open account settings, change your password or sign out. Account creation is hidden and disabled by default. Each account sees only its own history. Use the sidebar to search by title, rename a chat or confirm its deletion. Use Cmd/Ctrl + K for search and Shift + Enter for a line break.

Select a suggestion to preview a read-only query. Sending it unchanged uses the provider directly and saves a snapshot with source links. Editing the text switches to the normal intent, mapping, API and summarisation pipeline. Review the search filters if the results differ from what you expected. Free-text requests can be misclassified. Check the proposed target and details before confirming an external write. A pending action expires after five minutes or on server restart. If a response is interrupted, check the provider before retrying.

The overview shows up to five recent Jira tasks, five recently updated open pull requests across the selected GitHub installation, and five events from the coming week. The GitHub chat shortcut covers the same installation. An earlier single-repository selection needs to be replaced in Connections. The calendar card uses browser time and saved shortcuts use UTC. Debug mode exposes request timing, model output and editable training examples. Saving an example does not start retraining.

### Read commands and follow-ups

A request such as `List recent Jira tasks` or `Show meetings for the next seven days` uses the selected overview feed and displays up to five results. GitHub list commands display the returned page. A successful empty list produces a direct reply. The bridge leaves free-form summaries to the model.

Use `Show comments on ABC-123` with an issue from the selected project. The response displays comment previews from Jira. A follow-up such as `List comments on that ticket` is limited to the preceding successful comment read in this chat under the same user, connection revision and Jira destination. Missing or ambiguous references require a new explicit key. The bridge checks an inferred comment read against the key in the user's prompt. Writing a comment still requires the separate confirmation step.

### Jira dispatch

The bridge recognises explicit Jira requests when the classifier suggests an unrelated provider. The trace keeps the original prediction and records any explicit intent used by the mapper. A read cannot become a write. Requests for the newest or oldest comments retain their sort direction. Follow-ups still require the same conversation and connection revision.

Use `Comment on ABC-123: Ready to review.` with a key in the selected project. The confirmation shows the literal comment and destination even if the mapper abstains. A proposed write requires approval. Unsupported requests should be clarified before proceeding.

For a single Jira search result, a request to retain the issue key holds the answer until the key is checked. The bridge restores a missing key and replaces an answer containing another key with the verified key, title and status. This decision appears in the message trace. Other questions continue to stream normally.

`List my Jira tasks` and `Show Jira tasks assigned to me` return up to five recent tasks for the active Jira identity within the selected project. The upstream API must acknowledge the assignment filter. A project-wide response from an older API is rejected before any row is displayed. `List Jira tasks` retains its existing project-wide meaning.

### One Jira issue and a follow-up

Ask "Summarise Jira issue ABC-123 in one sentence" using a key from the active project. Then ask "What's its status?" or "Read the comments on that ticket". A follow-up uses the key from the last successful issue or comment read in this chat, scoped to this user and the unchanged Jira connection. Each request fetches current data. Changing connections, intervening turns, project mismatches, missing acknowledgement from an older API and ambiguous references prevent reuse. A proposed write still needs a destination, content and explicit approval.

## Scoped follow-ups and meeting briefs

Use **Meeting brief** to draft a read-only summary of the latest Jira tasks, open pull requests and upcoming events. Check the prompt and send it. The brief identifies unavailable sources and limits each section to the displayed page. An ambiguous GitHub request offers explicit pull request filters. Selecting one starts a new read using the active account.

After listing Jira tasks or open pull requests, try “Group them by status”, “Show the second one”, then “Read its comments” for a Jira task or “Who opened it?” for a pull request. Selectors operate on the last verified list, in its displayed order. Changing chat, account, connection revision or target invalidates the selection. Follow-ups never infer a destination for a write. A saved training example still requires a separate review before inclusion in a training run.
