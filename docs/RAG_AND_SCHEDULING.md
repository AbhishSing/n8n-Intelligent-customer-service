# RAG Knowledge Base & Intelligent Scheduling Design

## 1. Vector Database & Embedding Selection

| Component | Recommended Production Choice | Local Zero-Dep Mode | Rationale |
| :--- | :--- | :--- | :--- |
| **Vector Database** | **Qdrant** (`VECTOR_STORE_BACKEND=qdrant`) | `LocalHybridVectorIndex` (cosine + token overlap) | Qdrant supports HNSW filtering by `language` and `source_type` with sub-15ms p95 retrieval at 1M+ chunks. |
| **Embedding Model** | **BAAI/bge-m3** (1024-dim, 100+ languages) | Hashed dense 384-dim + lexical overlap | BGE-M3 provides strong cross-lingual dense + sparse retrieval across English, Chinese, Japanese, Spanish, and SEA languages. |
| **Chunking** | LangChain `RecursiveCharacterTextSplitter` | Same (`chunk_size=600, chunk_overlap=100`) | Preserves paragraph & sentence boundaries across PDF, DOCX, HTML, and Markdown. |

## 2. Multi-Dimensional Intent Scoring Algorithm

Implemented in [app/services/intent_scorer.py](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/app/services/intent_scorer.py) on a **0–100 scale**:

$$\text{TotalScore} = \min\Big(100,\; \max\big(R,\; 0.7R + 0.3 S_{\text{prev}}\big)\Big), \quad R = S_{\text{kw}} + S_{\text{sent}} + S_{\text{depth}} + S_{\text{urg}}$$

1. **Keyword Dimension (`0–35`)**: Weighted match on commercial/buying (`enterprise`, `pricing`, `quote`, `contract`, `purchase`), refund/complaint (`refund`, `cancel`, `outage`), and explicit escalation (`human`, `agent`, `manager`, `escalate`) signals.
2. **Sentiment Dimension (`0–25`)**: Negative frustration markers, exclamation density, uppercase emphasis, or strong purchase intent.
3. **Inquiry Depth Dimension (`0–20`)**: Conversation turn count (up to 5 turns), message word depth, multi-question count, and order/API identifiers (`ORD-*`, `webhook`, `SSO`, `SOC2`).
4. **Urgency & VIP Dimension (`0–20`)**: Time-sensitivity cues (`urgent`, `asap`, `deadline`) plus customer tier boost (`enterprise: +10`, `vip: +6`).

When `total_score >= INTENT_ESCALATION_THRESHOLD` (default `70.0`), the system automatically switches from AI RAG reply to human escalation.

## 3. Customer Service Assignment & Priority Queue Algorithm

Implemented in [app/services/scheduler.py](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/app/services/scheduler.py):

1. Filter agents where `status == "online"` and `active_chats < max_concurrent_chats`.
2. Score each candidate:
   - Load headroom: `(1 - active_chats / max_concurrent_chats) * 40`
   - Language match: `+50` exact customer language match (`+15` English fallback)
   - Skill match: `+20` (`sales`, `billing`, `technical`)
3. If an agent is available, assign immediately (`status="assigned_human"`) and increment `active_chats`.
4. If all agents are at capacity, insert/update `AgentAssignment(status="queued")` ordered by:
   - `priority_score DESC`
   - `created_at ASC` (FIFO fairness within equal score)
5. When any agent resolves a conversation (`POST /api/v1/conversations/{id}/resolve`), `resolve_and_dispatch_next()` frees capacity and immediately promotes the top-priority waiting customer.
