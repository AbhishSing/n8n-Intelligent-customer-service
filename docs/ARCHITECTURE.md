# System Architecture & n8n Workflow Design

## 1. Architecture Design Principles

n8n serves strictly as a **lightweight process orchestrator** (webhook intake, HTTP dispatch to Python, simple Switch routing, outbound send, and scheduled cron checks). All business logic—normalization, translation, RAG retrieval, intent scoring, CRM sync, and agent scheduling—lives in Python services.

```mermaid
flowchart LR
    subgraph Channels["Social Platforms"]
        WA["WhatsApp Business API"]
        TG["Telegram Bot API"]
        LN["LINE Messaging API"]
        EXT["Reserved / WebChat"]
    end

    subgraph N8N["n8n Lightweight Orchestrator"]
        WH["Webhook Triggers"]
        HTTP["HTTP Request -> Python"]
        SW{"Switch: route_action"}
        OUT["Platform Send / Handoff"]
    end

    subgraph Python["Python FastAPI + LangChain Services"]
        ADP["Platform Adapters & Registry"]
        Q["Async Queue / Redis Streams + DLQ"]
        TR["Language ID & Translation"]
        INT["Multi-Dimensional Intent Scorer"]
        RAG["LangChain RAG + Local LLM"]
        SCH["Agent Matcher & Priority Queue"]
        CRM["CRM Connectors & Audit Log"]
    end

    subgraph Data["Data & Local AI Infrastructure"]
        PG[("PostgreSQL / SQLite")]
        QD[("Qdrant / Local Hybrid Index")]
        LLM["Ollama / vLLM Local Models"]
        EXTCRM["HubSpot / Salesforce / Webhook"]
    end

    WA & TG & LN & EXT --> WH --> HTTP --> ADP --> Q --> TR
    TR --> INT
    INT -->|"< threshold"| RAG --> LLM
    RAG --> QD
    INT -->|">= threshold"| SCH
    RAG & SCH --> CRM --> PG
    CRM --> EXTCRM
    Python -->|"route_action + outbound_payload"| SW
    SW -->|"ai_reply"| OUT --> Channels
    SW -->|"assign_human / queue_human"| OUT
```

## 2. n8n Workflow Flowchart (`01_unified_inbound_router`)

```mermaid
flowchart TD
    A["Webhook: WhatsApp / Telegram / LINE"] --> B["Tag Platform + Raw Payload"]
    B --> C["POST /api/v1/n8n/process"]
    C --> D{"Switch on route_action"}
    D -->|"ai_reply"| E["Dispatch formatted outbound_payload to Social API"]
    D -->|"assign_human"| F["Trigger 02_human_agent_handoff_notify"]
    D -->|"queue_human"| F
    F --> G["Alert Assigned Agent or Pull Priority Queue Snapshot"]
```

## 3. Python Service Module Division & API Interfaces

| Module | File | Responsibility |
| :--- | :--- | :--- |
| Adapters | [app/adapters/base.py](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/app/adapters/base.py) | `PlatformAdapter` ABC, `AdapterRegistry`, WhatsApp/Telegram/LINE/WebChat normalization |
| Queue | [app/queue/message_queue.py](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/app/queue/message_queue.py) | `AsyncMessageQueue` with exponential retry & DLQ; Redis Streams support |
| Translation | [app/services/translation.py](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/app/services/translation.py) | Language detection & LRU-cached translation (`en`, `zh`, `ja`, `ko`, `es`, `fr`, `de`, `th`, `ar`, `hi`) |
| RAG | [app/services/rag.py](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/app/services/rag.py) | Multi-format ingestion (PDF, DOCX, HTML, URL, MD/TXT), LangChain chunking & prompts |
| Intent | [app/services/intent_scorer.py](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/app/services/intent_scorer.py) | 0–100 scoring across keywords, sentiment, depth, and urgency/VIP |
| Scheduler | [app/services/scheduler.py](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/app/services/scheduler.py) | Skill/language/load agent matching + priority queue dispatch |
| CRM | [app/services/crm.py](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/app/services/crm.py) | HubSpot, Salesforce, Webhook, and Mock CRM sync + `CRMSyncLog` audit |
| Orchestrator | [app/services/orchestrator.py](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/app/services/orchestrator.py) | End-to-end pipeline + per-stage SLA latency instrumentation |

### Key REST Endpoints ([app/api/routes.py](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/app/api/routes.py))

- `POST /api/v1/n8n/process` — Primary n8n integration endpoint returning `route_action`, `reply_text`, `outbound_payload`, `intent`, and `latency`
- `GET/POST /api/v1/webhooks/{platform}` — Direct webhook intake with HMAC/token signature verification
- `GET/POST/DELETE /api/v1/kb/documents*` — Knowledge base text, binary upload (PDF/DOCX/HTML/TXT), URL ingestion, and semantic search
- `GET/POST/PATCH /api/v1/agents*` & `GET /api/v1/scheduler/queue` — Human agent roster & priority queue
- `POST /api/v1/conversations/{id}/resolve` — Resolves conversation and auto-dispatches highest-priority queued customer
- `GET/PATCH /api/v1/crm/*` — Customers, follow-ups, and sync audit logs
- `GET /metrics` — Prometheus metrics exposition
