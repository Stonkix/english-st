from pathlib import Path

PREVIEW_DATA_DIR = Path(__file__).resolve().parents[1] / "data"
PREVIEW_DATABASE_URL = f"sqlite:///{(PREVIEW_DATA_DIR / 'local-preview.db').as_posix()}"
PREVIEW_BASE_URL = "http://127.0.0.1:8010"
PREVIEW_LOGINS = {"student": "preview-student", "teacher": "preview-teacher"}
