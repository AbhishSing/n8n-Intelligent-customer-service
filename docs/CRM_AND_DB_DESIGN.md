# CRM & Local Database Design

## 1. Database Selection & Concurrency Rationale

- **Production Database**: **PostgreSQL 16** (`postgresql+psycopg://...`) with SQLAlchemy 2.0 connection pooling (`pool_size=20`, `max_overflow=30`), row-level locking, and composite indexing on `(status, current_intent_score)` for rapid priority queue queries under high concurrency.
- **Local Development**: **SQLite in WAL mode** (`PRAGMA journal_mode=WAL; PRAGMA foreign_keys=ON;`) for zero-configuration startup while preserving identical ORM models.

## 2. Entity-Relationship (ER) Diagram

```mermaid
erDiagram
    CUSTOMERS ||--o{ CONVERSATIONS : "has"
    CUSTOMERS ||--o{ FOLLOWUPS : "tracks"
    CONVERSATIONS ||--o{ MESSAGES : "contains"
    CONVERSATIONS ||--o{ INTENT_SCORE_HISTORY : "records"
    CONVERSATIONS ||--o{ AGENT_ASSIGNMENTS : "schedules"
    HUMAN_AGENTS ||--o{ AGENT_ASSIGNMENTS : "handles"

    CUSTOMERS {
        int id PK
        string platform
        string platform_user_id
        string display_name
        string phone
        string email
        string preferred_language
        string vip_tier
        string crm_provider
        string crm_external_id
    }
    CONVERSATIONS {
        int id PK
        int customer_id FK
        string platform
        string status
        int assigned_agent_id FK
        float current_intent_score
        string detected_language
        datetime queued_at
    }
    MESSAGES {
        int id PK
        int conversation_id FK
        string direction
        string sender_type
        string message_type
        text content_original
        text content_translated
        json attachments
    }
    INTENT_SCORE_HISTORY {
        int id PK
        int conversation_id FK
        int message_id FK
        float total_score
        float keyword_score
        float sentiment_score
        float depth_score
        float urgency_score
        string intent_label
        bool threshold_exceeded
    }
    HUMAN_AGENTS {
        int id PK
        string name
        string email
        json skills
        json languages
        int max_concurrent_chats
        int active_chats
        string status
    }
    AGENT_ASSIGNMENTS {
        int id PK
        int conversation_id FK
        int agent_id FK
        float priority_score
        string status
        datetime assigned_at
        datetime resolved_at
    }
    FOLLOWUPS {
        int id PK
        int customer_id FK
        int conversation_id FK
        string owner
        string status
        datetime due_at
        text summary
    }
    CRM_SYNC_LOGS {
        int id PK
        int customer_id
        string crm_provider
        string action
        string status
        string external_id
        text error_message
    }
    KB_DOCUMENTS {
        int id PK
        string title
        string source_type
        string source_ref
        string language
        int chunk_count
    }
```

## 3. Supported CRM Integrations & Sync Strategy

Implemented in [app/services/crm.py](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/app/services/crm.py) via `CRMConnector`:
- **HubSpot** (`CRM_PROVIDER=hubspot`): Contacts v3 upsert + Notes engagement logging.
- **Salesforce** (`CRM_PROVIDER=salesforce`): REST SObject Contact creation + Task logging.
- **Generic Webhook CRM** (`CRM_PROVIDER=webhook`): Pushes signed `contact.upsert` and `interaction.log` events to any custom/ERP CRM (e.g., Zoho, Odoo, Dynamics).
- **Local Mock CRM** (`CRM_PROVIDER=mock`): Default local mode recording deterministic external IDs and full audit logs.

**Synchronization Strategy**:
- Synchronous contact upsert + interaction log on each processed turn (bounded by a 3s HTTP timeout so CRM latency never breaches the 5s reply SLA).
- Failed syncs write `status="queued_retry"` to `crm_sync_logs` so n8n workflow `03_crm_followup_scheduler.json` can inspect and replay failures.

## 4. Backup & Recovery Solution

- **Automated Backup**: [scripts/backup_db.sh](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/scripts/backup_db.sh) runs `pg_dump` (or SQLite `.backup`) + archives `./data/kb` vector indexes into timestamped `.tar.gz` bundles.
- **Recovery**: [scripts/restore_db.sh](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/scripts/restore_db.sh) restores both relational state and KB vector chunks cleanly.
- **RPO / RTO Target**: Hourly incremental WAL archiving + nightly full snapshot yields RPO <= 15 minutes and RTO <= 10 minutes.
