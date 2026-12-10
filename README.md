# N8N Intelligent Customer Service System

A production-structured, multi-channel intelligent customer service platform orchestrated by **n8n** and powered by **Python (FastAPI + LangChain)**, local AI models (Ollama / vLLM), a multi-format **RAG knowledge base**, **real-time multi-language translation**, **CRM synchronization**, and an **intent-scored priority human handoff scheduler**.

## Key Capabilities

- **Thin n8n Orchestration**: n8n handles webhook ingestion, calling `POST /api/v1/n8n/process`, switch-based routing (`ai_reply`, `assign_human`, `queue_human`), outbound dispatch, and scheduled follow-ups ([n8n/workflows/](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/n8n/workflows)).
- **Multi-Platform Adapters + Unified Format**: Built-in support for **WhatsApp Business API**, **Telegram Bot API**, **LINE Messaging API**, and an extensible `PlatformAdapter` registry ([app/adapters/base.py](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/app/adapters/base.py)) with text, image, file, and audio attachments.
- **High-Concurrency Queue**: Asynchronous message queue with exponential backoff retries, Dead-Letter Queue (DLQ), concurrency semaphore, and Redis Streams production backend ([app/queue/message_queue.py](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/app/queue/message_queue.py)).
- **Real-Time Translation**: Automatic language detection (`en`, `zh`, `ja`, `ko`, `es`, `fr`, `de`, `th`, `ar`, `hi`) + LRU-cached inbound/outbound translation ([app/services/translation.py](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/app/services/translation.py)).
- **RAG Knowledge Base**: Supports PDF, Word (`.docx`), HTML/Web URLs, and Markdown/Text via LangChain splitters & prompts ([app/services/rag.py](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/app/services/rag.py)).
- **Intent Scoring & Priority Queue Scheduler**: 4-dimensional intent scoring (0–100) with automatic human escalation above threshold (`INTENT_ESCALATION_THRESHOLD=70.0`) and priority queue dispatch ([app/services/intent_scorer.py](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/app/services/intent_scorer.py), [app/services/scheduler.py](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/app/services/scheduler.py)).
- **CRM & Database**: SQLAlchemy 2.0 schema (SQLite local dev / PostgreSQL production) with HubSpot, Salesforce, Webhook, and Mock CRM connectors ([app/services/crm.py](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/app/services/crm.py)).

## Quick Start (Local)

```bash
uvicorn app.main:app --host 0.0.0.0 --port 8000 --reload
```

Open the interactive Operations Console & Multi-Platform Simulator at `http://localhost:8000/`.

## Full Stack (Docker Compose)

```bash
cp .env.example .env
docker compose up -d --build
```

Services started: FastAPI (`:8000`), n8n (`:5678`), PostgreSQL (`:5432`), Redis (`:6379`), Qdrant (`:6333`), Ollama (`:11434`), Prometheus (`:9090`), Grafana (`:3000`).

## Deliverable Documents

1. [System Architecture & n8n Workflows](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/docs/ARCHITECTURE.md)
2. [CRM & Database Design (ER Diagram + Backup)](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/docs/CRM_AND_DB_DESIGN.md)
3. [RAG & Intent Scheduling Algorithms](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/docs/RAG_AND_SCHEDULING.md)
4. [Local AI Model Selection, Hardware Sizing & Infra Report](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/docs/MODEL_AND_INFRA_REPORT.md)
