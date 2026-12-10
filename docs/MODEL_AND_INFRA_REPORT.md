# Local AI Model Selection, Hardware Sizing & Infrastructure Report

## 1. Hardware Configuration Request (Required from Client)

Before finalizing production quantization and concurrency limits, please provide your target server hardware specifications:

| Resource | Details Needed from Client | Recommended Baseline (20–40 Concurrent Users) |
| :--- | :--- | :--- |
| **GPU Model & Count** | e.g., 1× RTX 4090 / 1× L4 / 1× A10G / CPU-only | 1× NVIDIA L4 (24 GB) or RTX 4090 (24 GB) |
| **VRAM** | Total GPU memory in GB | 24 GB VRAM (16 GB minimum for 7B Q4) |
| **CPU** | Core/thread count & architecture | 8–16 vCPU (x86_64 AVX2/AVX-512) |
| **System RAM** | Total memory in GB | 32–64 GB RAM |
| **Storage** | NVMe SSD capacity & IOPS | 200+ GB NVMe SSD |

## 2. Recommended Local AI Model Stack

| Role | Primary Recommendation | Alternative | Quantization | VRAM Footprint |
| :--- | :--- | :--- | :--- | :--- |
| **Chat / RAG LLM** | **Qwen2.5-7B-Instruct** (strong multilingual: EN/ZH/JA/KO/ES/FR/TH) | **Llama-3.1-8B-Instruct** or **GLM-4-9B-Chat** | AWQ 4-bit (vLLM) / Q4_K_M (Ollama) | ~5.5–6.5 GB |
| **Embedding Model** | **BAAI/bge-m3** (100+ languages, dense+sparse) | `nomic-embed-text` | FP16 on GPU or INT8 CPU | ~1.5 GB |
| **Translation** | **Qwen2.5-7B-Instruct** shared prompt OR **NLLB-200-distilled-600M** | MarianMT per pair | FP16 / INT8 | ~1.2 GB (NLLB) / 0 GB extra (shared LLM) |

## 3. Inference Acceleration & <5s Latency Budget

- **Inference Engine**: **vLLM** (`deploy/k8s/vllm-gpu-deployment.yaml`) with continuous batching + PagedAttention for high concurrency, or **Ollama** (`docker-compose.yml`) for single-node simplicity.
- **Latency SLA Budget (< 5,000 ms total)**:
  - Webhook + Queue + DB upsert: `< 50 ms`
  - Language ID + Inbound Translation: `< 450 ms` (0 ms for English or cached phrases)
  - Intent Scoring + Qdrant Retrieval (top-3 chunks): `< 60 ms`
  - Local LLM Generation (120–180 output tokens on AWQ 7B): `900–2,200 ms`
  - Outbound Translation + CRM Async Sync: `< 450 ms`
  - **Total Expected P95 Latency**: **~1.8s – 3.2s** (well within the 5s target).

## 4. Concurrency Estimation by Hardware Tier

| Hardware Tier | Chat Model | Est. Safe Concurrency (P95 < 5s) | Max Throughput |
| :--- | :--- | :--- | :--- |
| CPU-only (16 vCPU, 32 GB RAM) | Qwen2.5-3B Q4_K_M | 2–3 concurrent | ~12–18 msg/min |
| 1× RTX 3060 / L4 (12–24 GB VRAM, Ollama) | Qwen2.5-7B Q4_K_M | 6–10 concurrent | ~80–120 msg/min |
| 1× RTX 4090 / L40S (24–48 GB VRAM, vLLM AWQ) | Qwen2.5-7B-Instruct-AWQ | 25–40 concurrent | ~300–450 msg/min |

## 5. Load Balancing, Auto-Scaling & Monitoring

- **Backpressure & Protection**: `ConcurrencyLimiter` (`MAX_CONCURRENT_INFERENCE`) + Redis Streams worker pool prevents GPU OOM under webhook spikes.
- **Kubernetes HPA**: [deploy/k8s/api-deployment.yaml](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/deploy/k8s/api-deployment.yaml) scales Python API pods from 2 to 10 replicas on 70% CPU utilization.
- **Monitoring & Alerting**: `/metrics` scraped by Prometheus ([deploy/prometheus/prometheus.yml](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/deploy/prometheus/prometheus.yml)) and visualized in Grafana ([customer_service_overview.json](file:///Users/abhishek/Documents/AntiGravity/n8n%20Intelligent%20customer%20service/deploy/grafana/dashboards/customer_service_overview.json)), alerting when `cs_latency_p95_ms > 4500` or `cs_sla_breaches_total` increments.
