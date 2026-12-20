# IKRLS — Ready to Deploy

This version uses a **React + Vite frontend with lucide-react icons** and a **FastAPI backend**. The Learning Tools page supports selecting **multiple documents**; Summary, Topics and Quiz are generated from the combined text of every selected document.

## Local run

### Backend
```powershell
python -m venv venv
.\venv\Scripts\Activate.ps1
pip install -r requirements.txt
uvicorn backend.api:app --reload --port 8000
```

### Frontend
```powershell
cd frontend
npm install
npm run dev
```

Open the URL printed by Vite, usually http://localhost:5173.

## Docker
```powershell
docker build -t ikrls .
docker run -p 8000:8000 ikrls
```

For a production deployment, place the React build behind a static host or reverse proxy and set `VITE_API_URL` to the FastAPI API URL when building the frontend.

## Main fixes
- Replaced the old Streamlit-only UI with React/Vite and `lucide-react`.
- Added multi-document selection for Learning Tools.
- Quiz now uses the combined text of all selected documents.
- Summary and Topics also support multiple selected documents.
- Added FastAPI endpoints for upload, retrieval, learning tools and comparison.


## Public guest demo on Render

The hosted app (`uvicorn render_app:app`) has no sign-in screen. It assigns a
random, signed, secure HTTP-only guest cookie and stores each visitor's documents
and chat history in a private temporary SQLite database. Guests cannot read or
delete one another's documents or chats. The local backend command above is
unchanged.

Guest data is cleared after 30 minutes of inactivity (cleanup runs every minute)
or a server restart/redeploy. Do not use this free demo for confidential or
irreplaceable documents. Local browser notes are not part of the server session.

Limits: 16 concurrent active workspaces, 5 documents per guest, 5 MB per file,
up to 3 files per upload (11 MB total request), 50 pages per PDF, and 10 chats
with 12 exchanges each. The service limits request concurrency and request rates
and rejects oversized uploads. Free hosting is best-effort and can sleep.

Run the guest regression tests with `python -m unittest discover -s tests -v` (install httpx for TestClient).
