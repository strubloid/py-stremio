# py-stremio dashboard

The dashboard uses Vite for development and serves the API from the same Python
environment as the CLI.

## Development

From the repository root, activate the project's virtual environment and install the
optional API dependencies and frontend dependencies if needed:

```bash
python -m pip install -e '.[api]'
npm --prefix ui/react install
npm run dev
```

`npm run dev` starts `py-stremio-api` first, waits for the configured API port, then starts Vite.
The API reloads when Python files change, so schema and metadata updates are picked up
without leaving the dashboard on an older backend process.
Set `PY_STREMIO_API_PORT` and `PY_STREMIO_FRONTEND_PORT` in the repository-root `.env`
to reserve the dashboard ports (defaults `8765` and `5173`). `npm run dev:web` runs only
Vite when an API process is already running.

From the repository root, background startup works on Windows and other platforms:

```bash
npm run start-backend
npm run start-frontend
npm run stop-frontend
npm run stop-backend
# Or stop both:
npm run stop
```

Each background service has its own process record and log under `ui/react/.runtime/`. Stop commands
target only the process started by the corresponding start command, including its child
process tree on Windows. A port collision is surfaced in that service's log; choose a free
port in the root `.env` and restart it. Set `PY_STREMIO_API_BIN` when the API executable is
outside the project environment or `PATH`.

For visible troubleshooting output, run `npm run start-b` and `npm run start-f` from the
repository root in separate terminals. These foreground commands enable backend debug logs
and Vite debug output; press Ctrl+C in each terminal to stop its process.

## Build and checks

```bash
npm run lint
npm run build
```
