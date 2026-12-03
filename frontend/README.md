# DocMind Next.js Frontend

Next.js application (`App Router`, TypeScript, Tailwind CSS) paired with the FastAPI HTTP adapter ([`api/main.py`](../api/main.py)) over the core Python backend (`src/knowledge_assistant`).

## Architecture & Routes

- `/` — Authenticated document workspace (PDF selection, local preview without API calls, provider consent, Chroma indexing, grounded Q&A with physical page citations, chat clear/export, session reset, and Supabase-backed saved workspaces)
- `/login`, `/signup`, `/forgot-password`, `/reset-password` — Account authentication and email OTP password recovery backed by Supabase Auth REST
- API client & session handling: [`lib/api.ts`](lib/api.ts), [`lib/auth-context.tsx`](lib/auth-context.tsx) (`sessionStorage` token verified against `/api/auth/me` on startup)

## Local Setup

1. **Install backend API dependencies** from the repository root (keeps Streamlit deployment locks separate):

   ```powershell
   .\.venv\Scripts\python.exe -m pip install -r requirements-api.txt
   ```

2. **Install frontend dependencies**:

   ```powershell
   cd frontend
   npm install
   ```

3. **Run FastAPI backend and Next.js dev server**:

   ```powershell
   # Terminal 1 (repository root)
   .\.venv\Scripts\python.exe -m uvicorn api.main:app --host 127.0.0.1 --port 8000

   # Terminal 2 (frontend/)
   npm run dev
   ```

   Open `http://127.0.0.1:3000`.

## Environment Variables

- **Frontend (`frontend/`)**:
  - `NEXT_PUBLIC_API_URL` (optional; defaults to `http://<hostname>:8000/api` in the browser or `http://127.0.0.1:8000/api` on the server)
- **FastAPI Backend (root environment or `.streamlit/secrets.toml`)**:
  - `SUPABASE_URL`, `SUPABASE_PUBLISHABLE_KEY`
  - `AI_PROVIDER` (`openai` or `gemini`), plus corresponding `OPENAI_*` or `GEMINI_*` keys and models
  - `ALLOWED_ORIGINS` (optional comma-separated CORS origins; defaults to `http://127.0.0.1:3000,http://localhost:3000`)

## Verification Commands

```powershell
# From repository root (all offline Python + FastAPI tests)
.\.venv\Scripts\python.exe -m pytest -q

# From frontend/
npm run lint
npx tsc --noEmit
npm run build
```
