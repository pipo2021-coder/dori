# DORI

An AI co-panelist for a live TV/streaming show. DORI sits at the table, listens to the
conversation and chips in with short opinions, using a persona defined in `personas/dori.md`.

## Parts

| Folder | What it is |
| --- | --- |
| `portal` | Python web portal (FastAPI) with a studio view to control the conversation |
| `overlay` | JavaScript on-screen overlay that shows DORI's responses on the stream |
| `personas` | Persona/prompt definition |

## Run locally

```bash
cd portal
pip install -r requirements.txt -r requirements-dev.txt
pytest
```

The overlay is built from `overlay/` (`npm install && npm run build`).
Configure your own API keys through environment variables; none are stored in this repo.
