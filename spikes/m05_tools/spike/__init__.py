"""M05-T02 spike (REA-40). Importing the package applies the app's offline
environment (M00 D10) before any module here imports litellm."""

from app.llm.offline import ensure_offline_env

ensure_offline_env()
