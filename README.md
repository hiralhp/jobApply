# Job Apply Tracker

A personal job application tracker with Gmail sync, auto-apply, and job fit scoring — built with Streamlit.

---

## Features

- **Companies tab** — track companies sorted into Need Action / Applied / Checked / Never Applied
- **Gmail Sync** — auto-detects confirmation, rejection, and interview emails
- **Jobs tab** — track specific roles (To Do → Applied → Interviewing → Offer)
- **Greenhouse / Lever tabs** — enriched job listings from ATS platforms
- **Auto Applier** — automatically fills and submits Greenhouse applications
- **Job Fit Scorer** — scores job postings against a configurable rubric
- **Q&A Bank** — store reusable answers per company for application questions

---

## Getting Started

### 1. Check if Python is installed

```
python --version
```

You need Python 3.9+. Download from [python.org](https://www.python.org/downloads/) if needed.

> **Windows tip:** During installation, check **"Add Python to PATH"**.

---

### 2. Download the app

```
git clone https://github.com/hiralhp/jobApply.git
cd jobApply
```

Or click **Code → Download ZIP** and unzip it.

---

### 3. Install dependencies

```
pip install -r requirements.txt
```

---

### 4. Run the app

```
streamlit run app.py
```

Opens at `http://localhost:8501`. Data is stored locally in `job_tracker.db`.

---

## Gmail Sync

Open the **⚙️ Gmail Setup** tab for step-by-step instructions on connecting your Gmail account.

---

## Auto Applier

Runs enrichment scripts to populate Greenhouse/Lever job listings, then auto-submits applications:

```
python scripts/greenhouse_enricher.py
python scripts/lever_enricher.py
```

---

## Job Fit Scoring

Edit `scoring_config.json` to define your ideal job criteria. The scorer rates each listing and highlights the best matches.
