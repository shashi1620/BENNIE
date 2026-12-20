import uvicorn
from backend.core.config import settings

if __name__ == "__main__":
    print(f"Starting {settings.app_name} on http://127.0.0.1:8000")
    print("Desktop UI served at http://127.0.0.1:8000/")
    print("API Documentation at http://127.0.0.1:8000/docs")
    uvicorn.run("backend.main:app", host="127.0.0.1", port=8000, reload=False)

