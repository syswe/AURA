# AURA-Cloud (PoC)

Autonomous Understanding & Remediation Architecture — minimal proof-of-concept.

**Zincir:** k8s log+event → tek Redis stream → NLP anomali (Drain3) → LLM korelasyon (Gemini/Ollama, tek prompt) → MCP risk-gated self-remediation → kapalı-döngü doğrulama.

Kararlar ve gerekçe: [todo-v1.md](todo-v1.md). Adım adım uygulama: [instructions.md](instructions.md). Şema: [infra/contracts.md](infra/contracts.md).

## Topoloji
- **Cluster** (Docker Desktop K8s, ctx `docker-desktop`): sadece `demo` namespace (postgres + order-api) = "hasta".
- **Host** (Mac): Redis + collectors + detector + correlator + executor + dashboard (`uv run`).

## Quickstart
```bash
uv sync --all-packages            # tek sefer
make redis-up                     # host redis
make demo-build && make demo-deploy
make collect-up                   # stern + events -> aura.logs.raw
make detector &                   # cold-start ~180s
make correlator & make executor & # LLM + remediation
make dashboard                    # görünürlük
make scenario S=bad-config        # self-heal demosu
```

`.env`'i `.env.example`'dan oluştur (GEMINI_API_KEY gir). `make help` tüm hedefleri listeler.
