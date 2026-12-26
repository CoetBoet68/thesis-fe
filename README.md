# IT Meeting Assistant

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

The default service names resolve inside the cluster. For local integration work, point the following variables at isolated services. Use server-side environment variables or a private backend `.env` file. Never put tokens in the Vite bundle, browser storage or Docker build arguments.

| Purpose | Variables |
| --- | --- |
| Service roots | `BERT_BASE_URL`, `MAPPER_BASE_URL`, `API_BASE_URL`, `HISTORY_BASE_URL`, `LLM_BASE_URL` |
| Model authentication | `BERT_API_TOKEN`, `MAPPER_API_TOKEN`, `LLM_API_TOKEN` |
| Service authentication | `API_BASIC_USER`, `API_BASIC_PASSWORD`, `HISTORY_BASIC_USER`, `HISTORY_BASIC_PASSWORD` |
| Integration scope | `JIRA_PROJECT_KEY`, `JIRA_BASE_URL`, `GITHUB_OWNER`, `GCAL_CALENDAR_ID` |
| Additional trusted hostnames | `FRONTEND_ALLOWED_HOSTS` as a comma-separated list without ports |

See [app/config.py](app/config.py) for optional headers and timeouts. Use service roots without route suffixes such as `/infer`. Start with mock data for write operations. Check that canceling a proposed provider write leaves the target unchanged and that approval executes it once.

## Test and package

Run these commands from the repository root with the Python environment active. The backend tests use HTTPX as a test-only dependency.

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

## Using the workspace

For a Jira comment, use `Comment on KAN-123: Ready for review.` with the actual issue key and text. The server extracts one key and the comment after the colon from your request. Check the preview and confirm once. Ambiguous targets and keys outside the configured project are rejected. Debug mode keeps the original prediction for comparison when it differs from the proposed action.

Use the profile button to set a display name for this browser. Everyone with network access to this instance shares the chat history. Use the sidebar to search by title, rename a chat or confirm its deletion. Use Cmd/Ctrl + K for search and Shift + Enter for a line break.

Select a suggestion to preview a read-only query. Sending it unchanged uses the provider directly and saves a snapshot with source links. Editing the text switches to the normal intent, mapping, API and summarisation pipeline. Review the search filters if the results differ from what you expected. Free-text requests can be misclassified. Check the proposed target and details before confirming an external write. A pending action expires after five minutes or on server restart. If a response is interrupted, check the provider before retrying.

The overview shows up to five recent Jira tasks, five open pull requests across thesis-fe and thesis-bert, and five events from the coming week. The GitHub chat shortcut queries thesis-fe. The calendar card uses browser time and saved shortcuts use UTC. Debug mode exposes request timing, model output and editable training examples. Saving an example does not start retraining.
