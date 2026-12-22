# PhishGuard – AI-Powered Phishing Detection and Awareness Chatbot

PhishGuard is a beginner-friendly web app that helps users spot phishing attempts. Paste a suspicious email, SMS/DM, or link, and the chatbot analyzes it, explains warning signs, and suggests safe next steps.

It uses a **FastAPI** backend, **FreeAI (OpenAI-compatible, primary)** with **Google Gemini fallback**, and a **vanilla HTML/CSS/JS** frontend with real-time streaming.

## Features

- Phishing analysis for messages, emails, DMs, and links
- Structured responses: verdict, risk level, indicators, recommended actions, safety tip
- Real-time streaming responses (SSE)
- Provider switch in UI: Auto / FreeAI / Gemini
- Markdown rendering with safe HTML sanitization (DOMPurify)
- Math rendering support (KaTeX) for formatted expressions
- Session-based conversation memory (with configurable history limit)
- Clear chat / new chat, copy replies, stop generating
- Basic rate limiting and request validation
- Health check endpoint

## Tech stack

- **Backend:** Python, FastAPI, Uvicorn, Pydantic, python-dotenv, google-genai, openai SDK
- **Frontend:** HTML5, CSS3, Vanilla JavaScript, Marked.js, DOMPurify, KaTeX
- **LLM providers:** FreeAI (primary) + Google Gemini (fallback)

## Project structure

```text
ai-chatbot/
├── backend/
│   ├── __init__.py
│   ├── main.py                 # FastAPI app entry point (CORS, static serving, health)
│   ├── config.py               # Environment/config loading + PhishGuard system prompt
│   ├── routes/
│   │   ├── __init__.py
│   │   └── chat.py             # /chat (SSE streaming) and /clear endpoints
│   ├── services/
│   │   ├── __init__.py
│   │   └── llm_service.py      # FreeAI + Gemini provider integration (streaming)
│   └── requirements.txt
├── frontend/
│   ├── index.html              # Chat UI
│   ├── css/
│   │   └── style.css           # Styles
│   └── js/
│       └── app.js              # Frontend logic + SSE streaming
├── .env                        # Your local secrets/config (DO NOT COMMIT)
├── .env.example                # Example config
├── .gitignore
└── README.md
```

## Setup (Windows PowerShell)

### 1) Check Python

```powershell
python --version
```

Use Python 3.10+ (3.11/3.12 recommended).

### 2) Open the project folder

```powershell
cd "K:\New folder (5)\ai-chatbot"
```

### 3) Create and activate a virtual environment

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

If PowerShell blocks activation:

```powershell
Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass
.\.venv\Scripts\Activate.ps1
```

### 4) Install dependencies

```powershell
pip install -r backend/requirements.txt
```

### 5) Configure environment variables

Open `.env` and set your API key(s):

```env
# Primary (FreeAI)
FREEAI_API_KEY=your_freeai_api_key_here
FREEAI_BASE_URL=https://www.freeai.com/api/v1
FREEAI_MODEL=auto/coding:free

# Fallback (Gemini)
GEMINI_API_KEY=your_gemini_api_key_here
GEMINI_MODEL=gemini-3.5-flash-lite
```

Get a Gemini API key from Google AI Studio: https://aistudio.google.com/apikey

### 6) Run the backend (serves the frontend too)

From the project root:

```powershell
uvicorn backend.main:app --reload
```

### 7) Open the app

Open in your browser:

- App: http://127.0.0.1:8000
- Health check: http://127.0.0.1:8000/health
- API docs (Swagger): http://127.0.0.1:8000/docs

## Linux/macOS commands (quick reference)

```bash
python3 -m venv .venv
source .venv/bin/activate
pip install -r backend/requirements.txt
uvicorn backend.main:app --reload
```

## Docker deployment

Build and run the container from the project root:

```bash
docker build -t phishguard .
docker run --rm -p 8000:8000 --env-file .env phishguard
```

The app is then available at http://localhost:8000. Set `PORT` at runtime if
your container host assigns a different port. The SQLite database is created
inside the container and is lost when that container is replaced.

**Vercel does not deploy Dockerfiles.** Use this Docker image with a container
host such as Render, Railway, or Fly.io. To deploy on Vercel, the app needs a
Vercel-compatible serverless setup instead; its SQLite chat history also needs
a persistent external database because serverless filesystems are ephemeral.

## How provider switching works

- **Auto**: tries FreeAI first, then falls back to Gemini if FreeAI fails before streaming starts.
- **FreeAI**: forces FreeAI only.
- **Gemini**: forces Gemini only.
- The selected provider is saved in the browser (localStorage).

## How conversation memory works

- **Client-side (browser tab):** the frontend keeps the current conversation in JavaScript memory and sends recent history with each request. Refreshing the page clears this memory.
- **Server-side (in-memory):** the backend also keeps a per-session message list in a Python dictionary (keyed by `session_id`) as a lightweight session mechanism.
- **Important:** this memory is **not persistent** and **not production-ready**. It is lost when the server restarts and is not shared across multiple server processes.

## Troubleshooting

- **`GEMINI_API_KEY is missing` / FreeAI key error**: make sure `.env` exists in the project root and contains a real key, then restart the server.
- **`Could not reach the server` in the UI**: confirm the backend is running on `http://127.0.0.1:8000`.
- **`FreeAI returned an empty response`**: PhishGuard retries without streaming and allows a larger output budget if FreeAI sends no text. If it still fails, verify `FREEAI_BASE_URL` and `FREEAI_MODEL` against your provider settings, then try Auto or Gemini.
- **PowerShell activation error**: run `Set-ExecutionPolicy -Scope Process -ExecutionPolicy Bypass` in the same terminal, then activate again.
- **Port already in use**: run on another port, e.g. `uvicorn backend.main:app --reload --port 8001` (and open that port).
- **Rate limit/quota errors (429)**: wait and retry, or check your provider quota/billing.
- **Module not found**: make sure the virtual environment is activated and you ran `pip install -r backend/requirements.txt`.

## Safety note

PhishGuard provides guidance to help you spot phishing, but it **cannot guarantee 100% accuracy**. Do not share passwords, OTPs, or PINs. Always verify suspicious messages through official websites/apps or trusted contact channels.
