# Running the app

`backend/scripts/demo_server.py` runs the backend with sample data, its own throwaway database, no sign-in and AI off. Start both in the background:

```bash
cd backend && .venv/bin/python scripts/demo_server.py
cd frontend && VITE_CLERK_PUBLISHABLE_KEY= GRE_API_TARGET=http://localhost:8001 npx vite --port 5174 --strictPort
```

To look at pages, write a short script outside the repository with `playwright-core`, installed in `$BROWSER_DIR/node_modules`, and launch it with `{ channel: 'chrome' }`. Save screenshots in `$BROWSER_DIR` and open them with Read. Measure where you can: `document.documentElement.scrollWidth > innerWidth` finds sideways scrolling better than a screenshot does. The theme is `localStorage.theme`, set to `light` or `dark`.

To check an API route directly, call the demo backend with `curl`. Every request is the same student, `dev-user`, unless you send an `X-Dev-User` header with another name.
