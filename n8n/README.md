# n8n Workflows Guide

n8n acts strictly as a **lightweight process orchestrator** in this architecture:
- Receives social webhook events (`WhatsApp`, `Telegram`, `LINE`, etc.)
- Forwards payloads to the Python FastAPI service (`POST /api/v1/n8n/process`)
- Routes based on `route_action` (`ai_reply`, `assign_human`, `queue_human`, `human_active`)
- Dispatches platform replies and triggers scheduled follow-up checks

## Included Importable Workflows

1. [01_unified_inbound_router.json](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/n8n/workflows/01_unified_inbound_router.json)
   - Multi-platform webhook receivers -> Platform tagger -> `POST /api/v1/n8n/process` -> Switch router -> Outbound platform dispatch or handoff trigger.
2. [02_human_agent_handoff_notify.json](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/n8n/workflows/02_human_agent_handoff_notify.json)
   - Handles escalated conversations, checks whether an agent was immediately assigned or queued, and pulls priority queue snapshots.
3. [03_crm_followup_scheduler.json](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/n8n/workflows/03_crm_followup_scheduler.json)
   - Runs every 15 minutes to poll due customer follow-ups and audit CRM sync status.

## Importing into n8n
1. Open n8n (`http://localhost:5678` when running via `docker-compose.yml`).
2. Set environment variable `PYTHON_SERVICE_URL=http://api:8000` (or `http://host.docker.internal:8000` if running Python natively).
3. Click **Workflows -> Import from File** and select each JSON file in `n8n/workflows/`.
