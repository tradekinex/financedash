# Finance Dash

A personal finance dashboard in a **single HTML file**: world clocks, TradingView charts, watchlist, portfolios with live prices and an optional AI report in PDF, a bonds page (rates, inflation, regime summary), economic calendar, news, heatmaps, screener, exchange hours and an event log.

The interface is available in English, Arabic (right-to-left layout), Chinese, French, German, Hindi, Italian, Japanese, Portuguese, Russian and Spanish. The language follows the browser and can be changed at the bottom of the side menu.

Prices come from a small **local Python API** (`tvdatafeed.py`, FastAPI) that fetches daily candles from TradingView through the open-source [tvdatafeed](https://github.com/rongardF/tvdatafeed) library and keeps them in a SQLite cache.

```
Browser (index.html)  ──HTTP + X-Api-Key──▶  tvdatafeed.py on 127.0.0.1:5239  ──▶  TradingView
                                                    │
                                                    └── local_cache.db (SQLite)
```

> **Disclaimer.** tvdatafeed uses TradingView's data feed in an unofficial way, which may be against TradingView's terms of use and may stop working at any time. This project is for personal use. Nothing in the dashboard is financial advice.

---

## Contents

- [Repository layout](#repository-layout)
- [Requirements](#requirements)
- [1. Install the API](#1-install-the-api)
- [2. Configure the API](#2-configure-the-api)
- [3. Test the API](#3-test-the-api)
- [4. Start the API automatically](#4-start-the-api-automatically)
  - [Windows: scheduled task](#windows-scheduled-task)
  - [macOS: launchd agent](#macos-launchd-agent)
  - [Linux: systemd user service](#linux-systemd-user-service)
- [5. Set up the web page](#5-set-up-the-web-page)
- [6. AI analysis of the portfolios (optional)](#6-ai-analysis-of-the-portfolios-optional)
- [Configuration reference](#configuration-reference)
- [Security](#security)
- [Publishing anonymously](#publishing-anonymously)
- [Updating](#updating)
- [Troubleshooting](#troubleshooting)

---

## Repository layout

```
finance-dash/
├── web/
│   └── index.html            # the whole dashboard (HTML + CSS + JS)
├── api/
│   ├── tvdatafeed.py         # the local price API
│   ├── requirements.txt
│   └── config.example.json   # copy to config.json and edit
├── tools/
│   └── check_publish.py      # run before every push: finds secrets and identifying details
├── LICENSE                   # personal, non-commercial use only
└── README.md
```

`api/config.json`, the SQLite cache and the logs are listed in `.gitignore`: never commit them, since `config.json` holds your access key.

## Requirements

| | Windows | macOS | Linux |
|---|---|---|---|
| Python 3.10 or later | [python.org](https://www.python.org/downloads/) installer, tick **“Add python.exe to PATH”** | `brew install python` or python.org installer | `sudo apt install python3 python3-venv` (Debian/Ubuntu) or `sudo dnf install python3` (Fedora) |
| A modern browser | Chrome, Edge, Firefox | Chrome, Firefox, Safari | Chrome, Firefox |

Internet access is needed to install the packages and, at run time, to reach TradingView.

---

## 1. Install the API

Choose an installation folder. The examples use `C:\FinanceDash` on Windows and `~/finance-dash` on macOS and Linux.

**Windows (PowerShell)**

```powershell
git clone https://github.com/<you>/finance-dash.git C:\FinanceDash   # or unzip the release there
cd C:\FinanceDash\api
py -3 -m venv .venv
.\.venv\Scripts\python.exe -m pip install --upgrade pip
.\.venv\Scripts\python.exe -m pip install -r requirements.txt
```

**macOS / Linux**

```bash
git clone https://github.com/<you>/finance-dash.git ~/finance-dash   # or unzip the release there
cd ~/finance-dash/api
python3 -m venv .venv
.venv/bin/python -m pip install --upgrade pip
.venv/bin/python -m pip install -r requirements.txt
```

The virtual environment (`.venv`) keeps the API's packages separate from the rest of your system.

## 2. Configure the API

1. Copy the example file:
   - Windows: `copy config.example.json config.json`
   - macOS / Linux: `cp config.example.json config.json`
2. Generate a long random access key:
   - Windows: `.\.venv\Scripts\python.exe -c "import secrets; print(secrets.token_urlsafe(32))"`
   - macOS / Linux: `.venv/bin/python -c "import secrets; print(secrets.token_urlsafe(32))"`
3. Open `config.json` and paste the key into `api_key`.
4. If you will use the page from a website (not only as a local file), add its address to `allowed_origins`, for example:
   ```json
   "allowed_origins": ["null", "https://finance-dash.pages.dev"]
   ```
   `"null"` is the origin browsers send for a page opened from disk (`file://`).
5. **TradingView credentials are optional.** Leave `tv_username` / `tv_password` empty to use anonymous mode, which is enough for stocks, indices, currencies, rates and economic indicators. They are only useful for some symbols (CME futures, premium data) that TradingView serves in degraded form to anonymous users.
6. Restrict access to the file, since it contains the key and possibly your TradingView password:
   - macOS / Linux: `chmod 600 config.json`
   - Windows: see [the scheduled task section](#windows-scheduled-task).

Every setting is described in the [configuration reference](#configuration-reference).

## 3. Test the API

Start it in a terminal:

- Windows: `.\.venv\Scripts\python.exe tvdatafeed.py --config config.json`
- macOS / Linux: `.venv/bin/python tvdatafeed.py --config config.json`

In a second terminal:

```bash
curl http://127.0.0.1:5239/tvdatafeedapi/isalive
# {"Success":true,"Errors":[],"Used":false,"Result":true}
```

On Windows PowerShell, use `curl.exe` (or `Invoke-RestMethod`) instead of `curl`.

Try a real request:

```bash
curl "http://127.0.0.1:5239/tvdatafeedapi/history?symbol=AAPL&exchange=NASDAQ&interval=DAY_1&start=2026-01-02%2000:00:00.000%20%2B00:00&end=2026-01-31%2000:00:00.000%20%2B00:00"
```

The first request for a symbol downloads its history and can take a few seconds. Later requests come from the cache. Stop the API with `Ctrl+C` before setting up automatic start.

The API only listens on `127.0.0.1`: it can't be reached from other computers.

## 4. Start the API automatically

The API is a plain Python script: it only needs to be started at boot or log-on, with its folder as the working directory (the SQLite cache `local_cache.db` is created there).

### Windows: scheduled task

Run **PowerShell as administrator**, adjust `$dir` if needed, then:

```powershell
$dir = "C:\FinanceDash\api"
New-Item -ItemType Directory -Force "$dir\logs" | Out-Null

$cmd = "`"$dir\.venv\Scripts\python.exe`" `"$dir\tvdatafeed.py`" --config `"$dir\config.json`" >> `"$dir\logs\api.log`" 2>&1"
$action    = New-ScheduledTaskAction -Execute "cmd.exe" -Argument "/c `"$cmd`"" -WorkingDirectory $dir
$trigger   = New-ScheduledTaskTrigger -AtStartup
$principal = New-ScheduledTaskPrincipal -UserId "SYSTEM" -LogonType ServiceAccount -RunLevel Highest
$settings  = New-ScheduledTaskSettingsSet -AllowStartIfOnBatteries -DontStopIfGoingOnBatteries `
             -ExecutionTimeLimit ([TimeSpan]::Zero) -RestartCount 3 -RestartInterval (New-TimeSpan -Minutes 1)

Register-ScheduledTask -TaskName "TvDataFeed API" -Action $action -Trigger $trigger `
  -Principal $principal -Settings $settings -Description "Finance Dash local price API" -Force
Start-ScheduledTask -TaskName "TvDataFeed API"
```

The task runs as `SYSTEM` at startup, without a console window, and writes its output to `logs\api.log`.

Restrict `config.json` to administrators and `SYSTEM`:

```powershell
icacls "$dir\config.json" /inheritance:r /grant:r "*S-1-5-32-544:F" "*S-1-5-18:F"
```

Useful commands:

```powershell
Get-ScheduledTask -TaskName "TvDataFeed API" | Get-ScheduledTaskInfo   # last result, last run
Stop-ScheduledTask  -TaskName "TvDataFeed API"
Start-ScheduledTask -TaskName "TvDataFeed API"
Get-Content "$dir\logs\api.log" -Tail 50 -Wait                       # follow the log
Unregister-ScheduledTask -TaskName "TvDataFeed API" -Confirm:$false  # remove
```

> If you prefer the task to run under your own account, replace the trigger with `New-ScheduledTaskTrigger -AtLogOn -User $env:USERNAME` and remove `-Principal`. A console window then stays open while you are logged on.

### macOS: launchd agent

```bash
DIR="$HOME/finance-dash/api"
mkdir -p "$DIR/logs" "$HOME/Library/LaunchAgents"
cat > "$HOME/Library/LaunchAgents/com.financedash.tvdatafeed.plist" <<EOF
<?xml version="1.0" encoding="UTF-8"?>
<!DOCTYPE plist PUBLIC "-//Apple//DTD PLIST 1.0//EN" "http://www.apple.com/DTDs/PropertyList-1.0.dtd">
<plist version="1.0">
<dict>
  <key>Label</key><string>com.financedash.tvdatafeed</string>
  <key>ProgramArguments</key>
  <array>
    <string>$DIR/.venv/bin/python</string>
    <string>$DIR/tvdatafeed.py</string>
    <string>--config</string>
    <string>$DIR/config.json</string>
  </array>
  <key>WorkingDirectory</key><string>$DIR</string>
  <key>RunAtLoad</key><true/>
  <key>KeepAlive</key><true/>
  <key>ThrottleInterval</key><integer>30</integer>
  <key>StandardOutPath</key><string>$DIR/logs/api.log</string>
  <key>StandardErrorPath</key><string>$DIR/logs/api.log</string>
</dict>
</plist>
EOF
launchctl bootstrap gui/$(id -u) "$HOME/Library/LaunchAgents/com.financedash.tvdatafeed.plist"
```

The agent starts when you log in and is restarted if it stops.

Useful commands:

```bash
launchctl print gui/$(id -u)/com.financedash.tvdatafeed | head -20       # status
launchctl kickstart -k gui/$(id -u)/com.financedash.tvdatafeed            # restart
tail -f ~/finance-dash/api/logs/api.log                                   # follow the log
launchctl bootout gui/$(id -u)/com.financedash.tvdatafeed                 # stop and unload
```

### Linux: systemd user service

```bash
mkdir -p ~/.config/systemd/user
cat > ~/.config/systemd/user/tvdatafeed.service <<'EOF'
[Unit]
Description=Finance Dash local price API (tvdatafeed)
After=network-online.target

[Service]
WorkingDirectory=%h/finance-dash/api
ExecStart=%h/finance-dash/api/.venv/bin/python %h/finance-dash/api/tvdatafeed.py --config %h/finance-dash/api/config.json
Restart=on-failure
RestartSec=30

[Install]
WantedBy=default.target
EOF
systemctl --user daemon-reload
systemctl --user enable --now tvdatafeed
loginctl enable-linger "$USER"   # start at boot, even before you log in
```

Useful commands:

```bash
systemctl --user status tvdatafeed
systemctl --user restart tvdatafeed
journalctl --user -u tvdatafeed -f       # follow the log
systemctl --user disable --now tvdatafeed
```

> Without systemd, a cron entry works too: `crontab -e`, then
> `@reboot cd $HOME/finance-dash/api && .venv/bin/python tvdatafeed.py --config config.json >> logs/api.log 2>&1`

---

## 5. Set up the web page

### Option A: open the file locally (simplest)

Open `web/index.html` in your browser (double-click it, or drag it onto a browser window). Its origin is `null`, which is allowed by the default `allowed_origins`.

### Option B: host it as a static site

The page is a single static file: any static host works (Cloudflare Pages, GitHub Pages, Netlify, a local web server…). For Cloudflare Pages, upload a zip containing `index.html`.

- Add the site's address to `allowed_origins` in `config.json`, then restart the API.
- The hosted page still calls the API on **your** computer (`http://localhost:5239`): it only works on a computer where the API is running. Chrome and Edge may ask for permission to access devices on your local network: accept it. Some browsers, such as Safari, may block calls from an `https://` site to `http://localhost`; use option A there.
- **Never publish your access key**: leave `key: ""` in the file you upload (see below).

### Connect the page to the API

1. Open the page, go to **Settings > TvDataFeed API**.
2. Paste the `api_key` from `config.json` into the key field and click **Save**. The key is kept in this browser only: it is neither exported with backups nor written into the file.
3. Click **Test**: “The API responds” should appear with a sample price.

The API address and a few advanced options are in the **PRICE API SETTINGS** block at the very top of `index.html` (`url`, `timeoutMs`, currencies by exchange, recognised bond ETFs…). The default address is `http://localhost:5239/tvdatafeedapi`. If you change the port or host, update `url` there; the page's Content-Security-Policy already allows `http://localhost:*` and `http://127.0.0.1:*`.

### First use and reset

- The page may ask for a free [Twelve Data](https://twelvedata.com) key, used only to search for symbols across exchanges. You can skip it.
- All settings (cities, charts, portfolios, assets, alerts, theme, language…) are stored in the browser. **Settings > Settings backup** exports and imports them as a file.
- **CSV** on a portfolio, or **Copy all (CSV)** at the top of the Portfolios page, copies the holdings to the clipboard: tab-separated fields, decimal comma, one total per portfolio, and the overall summary as the last line. Paste it into a spreadsheet.
- **Settings > Opening and closing alerts** notifies you when the exchanges of the cities on your **Clocks** page open or close (on by default, at the exact time). Untick an exchange to silence it, or tick others under **Other exchanges**. Click **Allow notifications** once to receive them outside the page; otherwise they show in the page. The page must stay open.
- **Settings > Full reset** erases everything after a confirmation and reopens the page as on first use.
- **Logs** (side menu) shows every action of the page: API calls with their duration and result, cache hits, refreshes, settings changes and errors. The last 1,000 events are kept in memory only.

## 6. AI analysis of the portfolios (optional)

The **AI analysis** button of the Portfolios page produces a PDF report in a new tab. You use your own API key: each AI provider bills the analyses to your account. A subscription to the Claude or ChatGPT app does not include API use.

1. In **Settings > AI analysis**, enter the key of one or more AIs. The key is checked at once, without generating anything, and the model list is filled with the models it can use.
2. Set your investor profile: horizon, risk tolerance and objective. The defaults are 5 to 10 years, moderate and balanced growth. The horizon set here is the one offered when you start an analysis.
3. On the Portfolios page, click **AI analysis**, choose the AI (only those with a key are listed; remembered for next time), the investment horizon (for this report only) and the portfolios (all ticked by default), then **OK**.

| AI | Default model | Address called |
|---|---|---|
| Claude | `claude-opus-5-6` | `api.anthropic.com` |
| ChatGPT | `gpt-6.3-astra` | `api.openai.com` |
| Gemini | `gemini-3.8-flash` | `generativelanguage.googleapis.com` |
| Grok | `grok-4.7` | `api.x.ai` |
| DeepSeek | `deepseek-v4-pro` | `api.deepseek.com` |

**How it works.** Finance Dash computes the weights, concentration, performance, volatility, largest loss, beta, correlations and shares of risk. The AI supplies the rest (sector, region, ETF make-up, fundamentals, opinions and advice) as JSON whose structure is imposed (`AI_SCHEMA` in `index.html`). The page checks this JSON, fills any gap with “Not provided by the AI” and builds the PDF, so every report has the same sections: summary, overall analysis, one chapter per portfolio, one sheet per asset, method and limits. One analysis makes one request per group of 8 assets (12 with Gemini), plus one for the analysis itself.

**Gemini without a paid plan.** A free Gemini key can be used, but the models are often overloaded (“This model is currently experiencing high demand”) and each one has its own request limits. Finance Dash sends its requests one by one, tries again after a few seconds, then switches to the next free model: `gemini-3.8-flash`, `gemini-3.6-flash`, `gemini-3.5-flash-lite`, `gemini-3.1-flash-lite` (`backup` in `AI_PROV`). The report names the model that really answered. With the free tier, Google may use what is sent to improve its products.

The report opens in a new tab, with a menu to go to a section and a **Download the PDF** button. The file is named `FinanceDashAnalyse-YYYY-MM-DD-HH-MM-SS.pdf`. To print it, download it first.

If an analysis fails, the asset sheets already received are kept for one hour while the page stays open: the next attempt with the same AI resumes from there.

**What is sent.** Names of portfolios and assets, tickers, currencies, weights and performance in %, the investor profile, and the last known indicators of the Bonds page. Amounts, quantities, prices and purchase dates are never sent. The names you type for assets outside portfolios are sent as they are.

**Limits.** No web search is made, neither by the page nor by the AI: recent results and news may be missing, and each sheet shows the date of the AI's information. The 3-year risk figures simulate today's mix, without dividends. In Russian, Chinese, Japanese, Arabic and Hindi, the text of the PDF is stored as images: it can't be selected or searched.

---

## Configuration reference

`api/config.json` (JSON does not allow comments; this table documents each key). Command-line arguments (`--port`, `--maxbars`, `--dbconnection`, `--tvuser`, `--tvpassword`, `--config`) override the file.

| Key | Default | Description |
|---|---|---|
| `port` | `5239` | Port of the API on `127.0.0.1`. If you change it, update `url` at the top of `index.html`. |
| `max_bars` | `5000` | Maximum number of candles fetched for a series. |
| `db_connection_string` | `sqlite:///local_cache.db` | SQLAlchemy connection string of the cache. Relative SQLite paths are relative to the working directory. `""` = memory only. |
| `tv_username`, `tv_password` | `""` | **Optional** TradingView credentials (see [step 2](#2-configure-the-api)). |
| `allowed_origins` | `["null"]` | Web pages allowed to call the API from a browser. `"null"` = page opened from disk. |
| `api_key` | `""` | Key required from browsers (`X-Api-Key` header). When empty, browsers are refused. |
| `tv_calls_per_hour` | `400` | Cap on TradingView calls per rolling hour; beyond it the API answers with an error instead of calling TradingView. Normal use stays well below. |
| `cache_retention_days` | `30` | Series nobody requested for this many days are deleted from the database; series unused for 24 h are released from memory (reloaded from the database when needed). `0` = never purged. |
| `enable_debug_endpoint` | `false` | Enables `/tvdatafeedapi/debug/raw`, which returns tvdatafeed's raw output. Keep it disabled. |

## Security

- The API listens on `127.0.0.1` only and rejects foreign `Host` headers (protection against DNS rebinding).
- Every request coming from a browser must carry the access key, including requests without an `Origin` header (`<img>` tags, `no-cors` fetches), so a malicious website can't make your browser trigger TradingView calls. Local non-browser programs (curl, scripts) don't need the key.
- Calls to TradingView are serialised, spaced by 2 seconds and capped per hour, to limit the risk of your IP or account being blocked. The page itself fetches prices one at a time, makes no call for a closed market once the last session is in its cache, and stops the refresh when the API doesn't answer or refuses the key.
- The page uses a strict Content-Security-Policy: only its own script (identified by its hash) can run, and outgoing connections are limited to a list of hosts.
- The AI keys stay in the browser. Each one is sent only to its own provider, and they are never written to the settings backup.
- Keep `config.json` out of version control and readable only by you (or administrators and `SYSTEM` on Windows).

## Publishing anonymously

The project itself carries nothing about its author: no name, no e-mail, no analytics or tracking, no link back to you. A visitor's browser talks only to public data services (TradingView widgets, Open-Meteo, date.nager.at, and optionally Twelve Data and Binance), to the API running on **the visitor's own computer** and, only when the visitor starts an AI analysis with their own key, to the AI provider they chose ([what is sent](#6-ai-analysis-of-the-portfolios-optional)). Nothing a visitor does is sent to you, and nothing of yours is sent to them.

What can identify you is everything *around* the code. Before publishing:

1. **Use a separate identity for the project.** Create a dedicated GitHub account (and a Cloudflare account if you host there) with an e-mail alias used for nothing else, a username unrelated to your other accounts and projects, no real name, photo or location in the profile, and two-factor authentication.
2. **Hide your e-mail in commits.** In GitHub: *Settings > Emails*, tick **Keep my email addresses private** and **Block command line pushes that expose my email**. Then, in the repository:
   ```bash
   git config user.name  "your-pseudonym"
   git config user.email "ID+your-pseudonym@users.noreply.github.com"   # shown on that same settings page
   ```
   Every commit also records your local time zone (for example `+0100`). Commit in UTC so it doesn't hint at where you live:
   ```bash
   # macOS / Linux
   TZ=UTC git commit -m "message"
   # Windows (PowerShell): set it once for the session, then commit as usual
   $env:TZ = "UTC"
   ```
3. **Start from a fresh history.** Create a new repository from the clean files instead of pushing an older one: an old history can hold keys, real names or e-mails even if the current files don't. If a key was ever committed, consider it public and change it.
4. **Never publish these files** (they are already in `.gitignore`): `api/config.json` (access key, TradingView credentials), settings backups exported from the page (`finance-dash-settings-*.json`: portfolios, assets, possibly keys), `local_cache.db`, logs, `.env`. Don't publish screenshots of your own portfolios, assets or **Logs** page either.
5. **Keep keys out of the file.** Leave `key: ""` at the top of `index.html` and enter the API key in **Settings > TvDataFeed API**; the Twelve Data key and the AI keys also live only in the browser. When exporting a backup for yourself, leave “Include the Twelve Data API key” unticked unless you need it.
6. **Run the check before every push:**
   ```bash
   python tools/check_publish.py
   ```
   It reports access keys, passwords, e-mail addresses, personal folder paths (`C:\Users\name`, `/home/name`), private IP addresses, random-looking tokens, files that must not be published, and the author names, e-mails and time zones recorded in the git history. It exits with code 0 when nothing is found.
7. **Host neutrally.** GitHub Pages from the pseudonymous account, or Cloudflare Pages, both give a `*.github.io` / `*.pages.dev` address with no personal information. Pick a neutral project name. A custom domain adds a registration record and a payment trail: skip it, or use a registrar with WHOIS privacy.
8. **Know the limits.** The public sees only the pseudonymous account. GitHub and Cloudflare, however, know the e-mail address, any payment details and the IP addresses you connect from, and can be required by law to disclose them; connect through a VPN if you don't want your home address linked to the account. Your writing style, the hours at which you commit and the projects you star or follow can also give you away: keep the account dedicated to this project.
9. **If something leaks**, change `api_key` in `config.json` and restart the API, regenerate your Twelve Data key, and rewrite or delete the repository history (deleting the file in a new commit is not enough).

## Updating

1. Replace `api/tvdatafeed.py` and restart the API (scheduled task, launchd agent or systemd service). Your `config.json` and cache are kept.
2. Replace `web/index.html` (and redeploy it if you host it). Settings stored in the browser, including the access key entered in Settings, are kept.
3. If a new version adds dependencies, run `pip install -r requirements.txt` again in the virtual environment.

The page's version is shown at the top of **Settings**.

## Troubleshooting

| Symptom | Cause and fix |
|---|---|
| Access key refused (HTTP 401) in the page or in **Logs** | The key in **Settings > TvDataFeed API** doesn't match `api_key` in `config.json`. Paste it again, click **Save** then **Test**. |
| Origin refused (HTTP 403) | The page's address isn't in `allowed_origins`. Add it and restart the API. |
| API unreachable | The API isn't running or listens on another port. Check the task / agent / service status and its log. |
| Asset not found on TradingView (`NO_DATA`) | Wrong symbol or exchange, or the symbol needs a TradingView account. Check the exact symbol on tradingview.com (for example `NASDAQ:AAPL`). On the Bonds page, fallback symbols are tried automatically and reported in **Logs**. |
| The AI can't be reached, or refuses calls from a browser | Check the connection and any ad or tracker blocker, then try again or choose another AI. Some providers stop accepting calls from web pages from time to time. |
| Gemini is temporarily unavailable (“high demand”) | All the free models were overloaded despite the automatic retries. Try again later, or choose `gemini-3.5-flash-lite` in the model list: it is often less busy. |
| The AI doesn't offer the model | Providers rename and retire models. In **Settings > AI analysis**, click **Test** to update the model list, then choose another one. |
| A series stays empty on the Bonds page | Open **Logs**: the exact API error is shown. Failed series are retried after 30 minutes, or immediately with **Refresh**. |
| Market closed, but the last session is missing | The page checks it: **Refresh** asks for it again (at most once a minute), and an automatic retry runs every 30 minutes. **Logs** names the asset and the missing day. A day that never comes usually means the exchange was closed or the asset did not trade. |
| Port 5239 already in use | Change `port` in `config.json` and `url` at the top of `index.html`. |
| Windows: the scheduled task stops immediately | Read `logs\api.log`. Check that the paths in the task point to the virtual environment's `python.exe` and that Python was installed for all users if the task runs as `SYSTEM`. |
| Linux: the service stops when you log out | Run `loginctl enable-linger "$USER"`. |

## License

Finance Dash is free for personal, non-commercial use: you can use, modify and share it under the same terms. Commercial use requires written permission. See [LICENSE](LICENSE).
