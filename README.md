# Weather & News Mail

Running `agent.py` or `main.py` automatically fetches the current weather for
Coimbatore (latitude, longitude and local observation time), gets the latest
India headline and one international headline from World News API, uses OpenAI
to summarize the weather and both headlines, and emails the report with both
clickable links.

## Setup

1. Install dependencies:

   ```powershell
   pip install -r requirements.txt
   ```

2. Create a `.env` file (or add the same keys as GitHub Actions repository secrets):

   ```env
   DEFAULT_SENDER=your_sender@gmail.com
   DEFAULT_RECEIVER=your_receiver@gmail.com
   GMAIL_APP_PASSWORD=xxxx xxxx xxxx xxxx
   WORLD_NEWS_API_KEY=your_world_news_api_key
   OPENAI_API_KEY=your_openai_api_key
   ```

   `GMAIL_APP_PASSWORD` is a Google **App Password**, not your normal Gmail
   password. Create one at <https://myaccount.google.com/apppasswords>.

### GitHub Actions

For scheduled or manually triggered workflow runs, add repository secrets at
**Settings > Secrets and variables > Actions > New repository secret**:

- `GMAIL_APP_PASSWORD`: Gmail App Password for the configured sender.
- `WORLD_NEWS_API_KEY`: World News API key.
- `OPENAI_API_KEY` (optional): OpenAI API key.

The workflow passes these secrets to `main.py` as environment variables. Repository
secrets cannot be created or changed from workflow code and must be provisioned
once in the GitHub repository settings.

## Run

Send the email:

```powershell
python agent.py
```

(or `python main.py`)

Save an HTML preview without sending:

```powershell
python main.py --preview
```

The email contains the current date/time, location, latitude/longitude,
current weather, precautions, Monsoon Guide, AI weather briefing, and the two
latest headlines (India and International) with clickable article links.
