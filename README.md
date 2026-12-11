# 🚀 3SVK Season 4 Workspace — Team ctmakc

Welcome to the official project repository for Team ctmakc in the 3SVK National Research & Cloud Innovation Challenge Season 4.

- **Team Roster & Details**
  - **Team Name / ID:** ctmakc (ID: 79)
  - **Team Leader:** Maksym Stepanenko (CEO (Chief Executive Officer) @ INNOVA CONSULT LTD) — [GitHub Profile](https://github.com/ctmakc)

## 📦 Repository Structure & Submission Requirements

All project components must be committed inside this repository:

- `paper.md` — Technical Write-up / Research Paper submission
- `/src/` — Source Code, Jupyter Notebooks, and Implementation Scripts
- `/assets/` — Diagrams, Documentation, and Media Assets


## Where things are in this repository

* `paper.md`, `paper.pdf` — research paper
* `src/` — full RedactGate source code (gateway, detectors, vault, tests, eval harness, desktop app); run instructions in `src/README.md`
* `docs/TECHNICAL.md` — technical documentation
* `evaluation/` — evaluation commands, commit id and raw outputs (`RESULTS.md`); code paths there are relative to `src/`
* `assets/architecture.mmd` — architecture diagram (Mermaid)

---

# RedactGate: a self-hosted PII firewall for cloud LLMs

**3SVK National Research & Cloud Innovation Challenge, Season 4 (powered by Adaption Labs), Cloud Engineering track**

RedactGate sits between a firm's staff and any cloud LLM. It finds regulated identifiers
(SIN, SSN, EIN, business and tax numbers, IBAN, emails, phones, and with optional NER also
names), replaces them with typed placeholders before the request leaves the perimeter,
keeps the real values encrypted in a local vault, puts them back into the model's answer
(also inside a token stream), and writes a tamper-evident audit record with entity counts
only. Clients connect through an OpenAI-compatible endpoint, so existing SDKs and tools
work after changing `base_url`.

* Research paper: [`paper.md`](paper.md) / [`paper.pdf`](paper.pdf)
* Technical documentation: [`docs/TECHNICAL.md`](docs/TECHNICAL.md)
* Evaluation (commands, commit, raw outputs): [`evaluation/RESULTS.md`](evaluation/RESULTS.md)
* Upstream project: https://github.com/ctmakc/redactgate, site https://redactgate.pages.dev

## The problem

Accounting, tax, immigration and legal firms paste client documents into cloud chat models
because it saves hours. Those documents carry the identifiers privacy law protects most.
Banning the tools pushes usage to personal accounts; allowing them sends raw client data to
a third party. Local models avoid the transfer but are usually weaker on a small firm's
hardware. RedactGate keeps the cloud model and removes the raw identifiers from what it sees.

## Architecture

```mermaid
flowchart LR
    C[Client: OpenAI SDK, IDE, chat UI] -->|/v1/chat/completions, /v1/responses| A[Auth + body limit]
    A --> X[Extract texts + NFKC normalize]
    X --> D1[Regex packs + checksum validators]
    X --> D2[Presidio NER, optional]
    X --> D3[LLM-NER, optional]
    D1 & D2 & D3 --> M[Merge spans]
    M --> P[Policy: filter, hard-block, provider allow-list]
    P --> V[Vault: typed placeholders, AES-256-GCM, one session per request]
    V -->|sanitized payload| L[(Cloud LLM or local Ollama)]
    L -->|answer or SSE stream| R[Re-inflate, stream-safe]
    R --> C
    R --> AU[(Audit: entity counts, HMAC chain, append-only)]
```

| Layer | Choice |
|---|---|
| Proxy / API | FastAPI, async, OpenAI schema (chat completions, Responses, models) |
| Detection | regex jurisdiction packs (GENERIC, CA, US, EU, UA, IRCC) with validators; optional Presidio/spaCy; optional LLM-NER |
| Vault | Postgres 16 `token_map`; AES-256-GCM; HKDF-SHA256 per-session key; HMAC fingerprints |
| Audit | per-team HMAC-SHA256 chain; triggers block UPDATE/DELETE/TRUNCATE |
| Providers | anthropic, openai, gemini, azure, bedrock, do-genai, ollama (`AI_PROVIDER`) |
| Admin UI | Next.js console over a token-protected JSON API |
| Queue | arq (Redis) for asynchronous fidelity runs |

## Quickstart

```bash
git clone <this repository> && cd <repository>
cp .env.example .env
# three 32-byte keys
python -c "import os,base64;print('VAULT_MASTER_KEY='+base64.b64encode(os.urandom(32)).decode())" >> .env
python -c "import os,base64;print('FINGERPRINT_HMAC_KEY='+base64.b64encode(os.urandom(32)).decode())" >> .env
python -c "import os,base64;print('AUDIT_HMAC_KEY='+base64.b64encode(os.urandom(32)).decode())" >> .env
# set AI_PROVIDER and that provider's key in .env, or use the local ollama profile

docker compose up -d                      # postgres + redis + api + worker
docker compose --profile ollama up -d     # fully local model, no cloud
docker compose --profile web up -d        # admin UI on http://localhost:3088
```

```bash
curl http://localhost:8088/v1/chat/completions \
  -H "Authorization: Bearer $REDACTGATE_API_KEY" -H "Content-Type: application/json" \
  -d '{"model":"gpt-4o-mini","messages":[{"role":"user","content":"Summarize: SIN 100 000 009, jane@example.com"}]}'
# the upstream sees [[SIN_xxxxxx]] and [[EMAIL_xxxxxx]]; the caller gets real values back
```

Local development without Docker:

```bash
python -m venv .venv && . .venv/bin/activate
pip install -e ".[dev]"            # ".[dev,ner]" adds Presidio/spaCy
pytest                              # unit lane, no database
uvicorn app.main:app --reload --port 8000
```

## Reproducing the evaluation

No LLM provider and no network are needed.

```bash
pip install -e ".[dev]"
ENABLE_PRESIDIO=false ENABLE_LLM_NER=false python -m eval.harness
ENABLE_PRESIDIO=false ENABLE_LLM_NER=false python submission-3svk-s4/evaluation/extra_metrics.py
python -m pytest -q
```

To prove that nothing leaves the machine, wrap each command as in `RESULTS.md`:
`unshare -rn sh -c "ip link set lo up && <command>"` (Linux, unprivileged user namespaces).

Results measured for this submission (commit `6baa775`, regex path only):

| Measurement | Result |
|---|---|
| `eval.harness` recall / precision, macro mean of ca, eu, us | 69.43% / 84.84% |
| Same, per set | ca 73.33% / 91.67%; eu 48.28% / 70.00%; us 86.67% / 92.86% |
| Labeled non-name identifiers replaced (type ignored) | 70 of 72 |
| PERSON / ORG found without NER passes | 0 of 15 / 0 of 2 |
| Vault round-trip exact; stream re-inflation exact (chunks 1 to 7 chars) | 27/27; 27/27 |
| Unit test lane | 357 passed, 6 skipped (need Postgres) |

Answer fidelity (LLM-judged) was **not** measured in this run. The upstream README cites an
earlier local qwen2.5 measurement (about 77%, commit `c87cf87`); see `paper.md` section 5.6.

## Repository layout

```
app/                  FastAPI service
  routes/             /v1 proxy, /healthz, /readyz, /admin
  redaction/          normalize, detect, regex_packs, validators, presidio_ner, llm_ner,
                      merge, policy, vault, store, pg_store, placeholders, pipeline
  gateway/            provider adapters
  packs/*.yaml        jurisdiction packs
  audit.py auth.py config.py db.py models.py migrate.py worker.py main.py
  desktop/            offline desktop anonymizer built on the same engine
migrations/           001_init.sql (schema), 002_seed.sql, 003_audit_truncate_guard.sql
eval/harness.py       detection and fidelity benchmark; eval/golden/*.jsonl fixtures
tests/                unit and integration tests
web/                  Next.js admin console
docs/                 SECURITY.md (threat model, audit findings), DESKTOP.md, LAUNCH.md
submission-3svk-s4/   this submission: paper, README, technical docs, evaluation
```

## Team

Maksym Stepanenko, INNOVA CONSULT LTD, Ottawa, Canada.

## License

AGPL-3.0-or-later (see `LICENSE`). All fixtures in `eval/golden/` are synthetic; no real
personal data is included in this repository.
