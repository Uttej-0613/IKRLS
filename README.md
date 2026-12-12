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

## Provenance
The supplied archive had an existing Git remote at https://github.com/graghava2005/IKRLS. Confirm redistribution rights and preserve contributor attribution before publishing.
