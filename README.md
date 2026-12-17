# Universal AI Terminal Assistant

A lightweight Flask web API powered by Google's Gemini API (`google-genai` SDK) designed for direct use from any Linux terminal with `curl`.

Ask a question -> copy the returned command block -> paste it into Bash -> get actual output.

## Features

- **Zero client setup**: Only `curl` and internet access required; no login, tokens, or client software.
- **Single-copy-paste execution**: Practical programming, Linux, Bash, OS/process, and multithreading queries return complete Bash command blocks with quoted heredocs (`cat > file <<'EOF'`), existing-file overwrite protection, compilation checks (`&&`), and safe cleanup.
- **Automatic response mode selection**:
  - Practical coding, Linux, shell, OS, and pthreads -> strict command-only blocks (no Markdown fences or filler prose).
  - Output tracing -> predicted output(s), explicitly calling out `vfork()` undefined behavior where applicable.
  - Theory, math, and general-purpose questions -> concise UTF-8 plain-text answers.
- **Configurable Gemini model**: Uses `gemini-3.5-flash-lite` (with optional `gemini-3.7-flash` fallback on transient overload/timeout) via `GEMINI_MODEL`.
- **Security & abuse protection**: Server-side API key only, per-IP rate limiting (`Flask-Limiter` with `ProxyFix`), global daily request cap, input length caps, output truncation & unclosed-heredoc detection, timeouts, and `Cache-Control: no-store`.

## Project Structure

```text
universal-ai/
├── app.py
├── config.py
├── prompts.py
├── requirements.txt
├── render.yaml
├── .env.example
├── .gitignore
├── README.md
└── tests/
    ├── test_api.py
    └── test_formatting.py
```

## Local Setup

1. Create and activate a virtual environment:

```bash
python3 -m venv .venv
source .venv/bin/activate
```

On Windows PowerShell:

```powershell
python -m venv .venv
.\.venv\Scripts\Activate.ps1
```

2. Install dependencies:

```bash
pip install -r requirements.txt
```

3. Configure environment variables securely (never commit `.env`):

```bash
cp .env.example .env
# Edit .env and set GEMINI_API_KEY=<your-google-ai-studio-key>
```

4. Run locally:

```bash
python app.py
```

Or with Gunicorn on Linux/macOS:

```bash
gunicorn --bind 0.0.0.0:10000 --timeout 120 app:app
```

5. Run tests:

```bash
pytest -v
```

## API Endpoints

- `GET /` — Returns `Universal AI is running!` (`text/plain; charset=utf-8`).
- `GET /health` — Returns service health JSON without calling Gemini (`200 OK`).
- `GET /ask?q=...` — Returns UTF-8 plain text response for the URL-encoded query `q`.

### Usage Examples

Linux / macOS (Bash):

```bash
curl -G "https://universal-ai-0ngd.onrender.com/ask" --data-urlencode "q=Write a C program using fork to create a child process"
curl -G "https://universal-ai-0ngd.onrender.com/ask" --data-urlencode "q=Write a shell script to check whether a number is even or odd"
curl -G "https://universal-ai-0ngd.onrender.com/ask" --data-urlencode "q=Create a directory hierarchy DPOS_Regdno/DPOSass1/dir1"
```

Windows PowerShell (`curl` is an alias for `Invoke-WebRequest`, so use `curl.exe`):

```powershell
curl.exe -G "https://universal-ai-0ngd.onrender.com/ask" --data-urlencode "q=Write a C program using fork"
```

## Environment Variables

| Variable | Default | Description |
| --- | --- | --- |
| `GEMINI_API_KEY` | *(required)* | Google AI Studio / Gemini API key stored securely on server |
| `GEMINI_MODEL` | `gemini-3.5-flash-lite` | Gemini model identifier |
| `GEMINI_FALLBACK_MODEL` | `gemini-3.7-flash` | Optional free-tier Flash fallback used on `503` overload or timeout |
| `MAX_INPUT_LENGTH` | `12000` | Maximum allowed length of `q` in characters |
| `MAX_OUTPUT_TOKENS` | `8192` | Maximum output tokens per Gemini request |
| `RATE_LIMIT_PER_MINUTE` | `10` | Per-IP requests allowed per minute on `/ask` |
| `RATE_LIMIT_PER_DAY` | `100` | Per-IP requests allowed per day on `/ask` |
| `GLOBAL_DAILY_REQUEST_LIMIT` | `100` | Global daily request cap across all callers |
| `PORT` | `10000` | HTTP listen port |
| `REQUEST_TIMEOUT_SECONDS` | `60` | Upstream Gemini HTTP request timeout |
| `RATE_LIMIT_STORAGE_URI` | `memory://` | `Flask-Limiter` storage backend (`memory://` or `redis://...`) |
| `TRUSTED_PROXY_COUNT` | `1` | Number of reverse proxies in front of the app (`ProxyFix`) |

## Rate Limiting & Free-Tier Limitations

- **In-memory & ephemeral storage**: By default (`RATE_LIMIT_STORAGE_URI=memory://`), per-IP rate limits live in process memory and reset whenever the server restarts or spins down. The global daily counter uses a local SQLite database in the system temp directory, which also resets if the host recreates an ephemeral container (such as Render's free tier spinning down after 15 minutes of inactivity). For persistent shared rate limiting across restarts or multiple instances, set `RATE_LIMIT_STORAGE_URI` to a managed Redis URL.
- **Gemini API free tier**: Enforces conservative per-project RPM, TPM, and RPD quotas managed in Google AI Studio. This service never switches automatically to paid billing when quota is exhausted; callers receive HTTP `429` instead.
- **Render free tier**: Free web services spin down after 15 minutes of inactivity, so the first request after idle time may take ~30–60 seconds to wake up.

## Deploying to Render

1. Push this repository to GitHub (verify `.env` is not tracked).
2. In the [Render Dashboard](https://dashboard.render.com/), choose **New + -> Blueprint** (or **New Web Service** connected to your GitHub repo).
3. Render automatically detects `render.yaml` with:
   - Build command: `pip install -r requirements.txt`
   - Start command: `gunicorn --bind 0.0.0.0:$PORT --timeout 120 app:app`
   - Health check path: `/health`
   - Plan: `free`
4. When prompted for `GEMINI_API_KEY` (`sync: false` in `render.yaml`), paste your Google AI Studio API key in Render's **Environment Variables** settings.
5. After deployment completes, test your assigned Render URL (currently `https://universal-ai-0ngd.onrender.com`):

```bash
curl -G "https://universal-ai-0ngd.onrender.com/ask" --data-urlencode "q=Write a C program using fork"
```
