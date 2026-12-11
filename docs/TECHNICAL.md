# RedactGate technical documentation

Scope: the proxy service in `app/` at commit `6baa775`. Sources of truth in the code base:
`AGENTS.md` (module map and contracts), `docs/SECURITY.md` (threat model, audit findings),
`migrations/*.sql` (schema), `app/config.py` (settings).

## 1. Request lifecycle

1. `POST /v1/chat/completions` or `POST /v1/responses` (`app/routes/proxy.py`).
2. Body-size middleware rejects bodies over `MAX_BODY_BYTES` (default 2,000,000) with 413.
3. `authenticate()` (`app/auth.py`) parses `Authorization: Bearer rg-...`, verifies it with
   argon2 against `api_key.key_hash`, returns `AuthContext(team_id, policy_id, api_key_id)`.
4. `resolve_policy()` loads the team's policy; `provider_allowed()` checks `AI_PROVIDER`
   against the allow-list.
5. `RedactionPipeline.sanitize_request()` (`app/redaction/pipeline.py`):
   extract texts → `normalize_text` (NFKC, strip zero-width) → open one redaction session →
   `Detector.detect` per text (concurrent) → `filter_spans` + `evaluate` (hard-block) →
   `Vault.tokenize` per text under the same session → `inject_texts`.
6. Provider adapter `complete()` or `stream()` (`app/gateway/*.py`).
7. `reinflate()` for complete responses; for streams, `prepare_stream_reinflation()` builds an
   in-memory token map before the SSE generator starts, then `StreamDetokenizer.push/flush`.
8. `record_event()` (`app/audit.py`) appends the audit row (entity counts only).
9. On `HardBlockError` the route returns 422 with an OpenAI-style error body and writes a
   blocked audit event; nothing is forwarded.

## 2. Modules and contracts

| Module | Responsibility | Key interface |
|---|---|---|
| `app/schemas/openai.py` | payload walking | `extract_texts`, `inject_texts`, `extract_completion_text`, `extract_delta_text`, `set_completion_text`, `set_delta_text`, `error_body`, `HardBlockError` |
| `app/schemas/entities.py` | detection contract | `EntitySpan(start, end, entity_type, text, score=1.0, source="regex", jurisdiction=None)`, `DetectionResult`, `PolicyDecision`, `PolicyMode` |
| `app/redaction/normalize.py` | evasion folding | `normalize_text(text) -> str` |
| `app/redaction/regex_packs.py` | pack loading and matching | `load_packs(codes) -> list[Pack]`, `Pack.detect(text) -> list[EntitySpan]` |
| `app/redaction/validators.py` | checksum validators | `luhn`, `sin_check`, `iban_mod97`, `ssn_check`, `ein_check`, `itin_check`, `edrpou_check`, `ipn_check`, `uci_check`, `get_validator(name)` |
| `app/redaction/presidio_ner.py` | optional NER | `PresidioDetector.detect(text, language)`; `available=False` if not installed |
| `app/redaction/llm_ner.py` | optional LLM NER | `async llm_ner(text) -> list[EntitySpan]`, returns `[]` on failure |
| `app/redaction/detect.py` | orchestration | `Detector.detect(text, *, pack_codes, language="en") -> DetectionResult` |
| `app/redaction/merge.py` | overlap resolution | `merge_spans(spans)`; winner by score, then length, then source (manual > regex > llm > presidio) |
| `app/redaction/policy.py` | policy | `resolve_policy`, `filter_spans`, `evaluate`, `provider_allowed` |
| `app/redaction/placeholders.py` | placeholder grammar | `PLACEHOLDER_RE = \[\[([A-Z][A-Z0-9_]*)_([0-9a-f]{4,12})\]\]`, `make_placeholder`, `trailing_partial_len`, `MAX_PLACEHOLDER_LEN = 64` |
| `app/redaction/store.py` | persistence protocol | `TokenStore` (`create_session`, `get_by_fingerprint`, `get_by_placeholder`, `put`, `bump_occurrence`, `all_for_session`), `InMemoryTokenStore` |
| `app/redaction/pg_store.py` | Postgres store | `PostgresTokenStore` |
| `app/redaction/vault.py` | tokenization | `Vault.tokenize`, `detokenize`, `resolution_map`, `stream_detokenizer`, `stream_detokenizer_prepared`; `StreamDetokenizer.push/flush` |
| `app/gateway/base.py` | providers | `Provider.complete(payload)`, `Provider.stream(payload)`, `register_provider`, `get_provider` |
| `app/audit.py` | audit chain | `compute_event_hash`, `record_event`, `verify_chain`, `GENESIS_HASH` |
| `app/routes/admin.py` | admin API (`X-Admin-Token`) | `GET /admin/stats`, `/admin/audit`, `/admin/policies`, `POST /admin/policies`, `GET /admin/benchmark` |
| `app/routes/health.py` | probes | `GET /healthz`, `GET /readyz` |
| `eval/harness.py` | benchmark | `run_eval(golden_set, provider) -> {recall, precision, answer_fidelity, n}` |

### Jurisdiction packs (`app/packs/*.yaml`)

| Pack | Entity types |
|---|---|
| GENERIC | EMAIL, PHONE, CREDIT_CARD, IBAN, IP_ADDRESS, IP_ADDRESS_V6, DATE_OF_BIRTH |
| CA | SIN, BUSINESS_NUMBER, GST_HST, NEQ |
| US | SSN, EIN, ITIN |
| EU | IBAN, VAT |
| UA | EDRPOU, IPN, IBAN_UA |
| IRCC | UCI, APPLICATION_NUMBER |

A pack entry is `{type, regex, validator?, flags?}`; a match is kept only if its validator
(when named) returns true. The default deployed pack list is `GENERIC,CA,US,EU,UA`
(`DEFAULT_PACK_CODES` setting); the evaluation harness also enables IRCC.

### Vault cryptography

* `DEK = HKDF-SHA256(VAULT_MASTER_KEY, salt=session_id, info="redactgate-dek-v1")`, 32 bytes.
* Stored value: `nonce(12 bytes) || AES-256-GCM(DEK, value)`.
* Fingerprint: `HMAC-SHA256(FINGERPRINT_HMAC_KEY, "session_id:type:value")`, hex.
* Placeholder suffix: random 3 bytes (6 hex); on collision up to 6 bytes; last-resort
  fallback is the fingerprint prefix. Same fingerprint in a session reuses the placeholder.
* `detokenize` resolves only placeholders recorded for the same session.

### Audit chain

`event_hash = HMAC-SHA256(AUDIT_HMAC_KEY, prev_hash || canonical_json(payload))`, per team,
genesis `"0" * 64`. Appends take `pg_advisory_xact_lock(hashtext(team_id))`. `verify_chain`
recomputes the whole chain.

## 3. Database schema (Postgres 16)

From `migrations/001_init.sql` (plus 003):

| Table | Purpose | Notable columns and constraints |
|---|---|---|
| `org` | tenant | `id`, `name` |
| `team` | team within org | `org_id` FK, `default_policy_id` |
| `api_key` | caller keys | `team_id` FK, `key_hash` UNIQUE (argon2), `revoked_at` |
| `jurisdiction_pack` | pack metadata | `code` UNIQUE, `entity_types TEXT[]`, `version`, `definition JSONB` |
| `policy` | redaction policy | `mode` CHECK in (`tokenize`, `mask`, `hard_block`), `pack_ids UUID[]`, `blocked_types TEXT[]`, `allowed_providers TEXT[]` |
| `redaction_session` | vault scope | `team_id`, `policy_id`, `document_hash`, `wrapped_dek BYTEA`, `expires_at` (default now + 24 h) |
| `token_map` | encrypted mapping | `session_id` FK ON DELETE CASCADE, `placeholder`, `entity_type`, `value_ciphertext BYTEA`, `value_fingerprint`, `occurrences`; UNIQUE (`session_id`, `value_fingerprint`), UNIQUE (`session_id`, `placeholder`) |
| `audit_event` | audit log | `team_id`, `api_key_id`, `session_id`, `route`, `provider`, `entity_counts JSONB`, `blocked`, token counts, `latency_ms`, `prev_hash`, `event_hash`; index (`team_id`, `created_at DESC`) |
| `eval_run` | benchmark history | `provider`, `golden_set`, `recall`, `precision`, `answer_fidelity` |

Guards: row-level trigger `trg_audit_immutable` (BEFORE UPDATE OR DELETE) and statement-level
trigger `trg_audit_no_truncate` (BEFORE TRUNCATE) raise exceptions; UPDATE, DELETE, TRUNCATE
on `audit_event` are revoked from PUBLIC and, best effort, from the migrating role.
`002_seed.sql` creates the default dev org, team and policy.

## 4. Configuration (selected, `app/config.py`)

| Setting | Default | Notes |
|---|---|---|
| `ENVIRONMENT` | `dev` | `prod` enables fail-closed boot checks |
| `AI_PROVIDER` | `ollama` | one of the registered adapters |
| `ENABLE_PRESIDIO`, `ENABLE_LLM_NER` | `false`, `false` | optional detection passes |
| `DEFAULT_PACK_CODES` | `GENERIC,CA,US,EU,UA` | packs used by the proxy |
| `VAULT_MASTER_KEY`, `FINGERPRINT_HMAC_KEY`, `AUDIT_HMAC_KEY` | empty | base64 32-byte keys, required in prod |
| `ADMIN_TOKEN` | empty | required in prod; admin API refuses without it outside dev |
| `REQUIRE_API_KEY` | `true` | must be true in prod |
| `SESSION_TTL_HOURS` | 24 | vault session lifetime |
| `MAX_BODY_BYTES` | 2,000,000 | 413 above this |
| `CORS_ORIGINS` | localhost:3088, localhost:3000 | explicit allow-list |

## 5. Threat model (summary of `docs/SECURITY.md`)

* **Untrusted:** every proxied request body (prompts, tool-call arguments, Responses input),
  which may contain PII and may be crafted to evade detection; the upstream LLM's output.
* **Trusted:** the operator holding the master keys and admin token; the Postgres instance
  (stored values remain ciphertext without the master key).
* **Goals:** no raw regulated identifier leaves un-tokenized; the vault is reversible only
  with the per-session key; the audit log is append-only, hash-chained and holds entity
  type counts only; fail-closed in production.

| Threat | Mitigation in code |
|---|---|
| Evasion with full-width digits, NBSP, zero-width characters | NFKC normalization and invisible-character stripping before detection |
| PII in tool-call arguments or nested Responses input | unified payload walker covers them |
| Placeholder leaking value bits | random placeholder suffix |
| Reading values from a stolen database | AES-256-GCM with HKDF-derived per-session key; keyed fingerprints |
| Revealing other sessions' values by guessing placeholders | detokenize resolves only the current session's records |
| Half-substituted placeholders in streams | `StreamDetokenizer` tail buffering |
| Audit tampering, deletion, truncation | HMAC chain + `verify_chain`; UPDATE/DELETE/TRUNCATE triggers; revoked grants |
| Concurrent appends forking the chain | per-team advisory lock |
| Weak or missing keys in production | `runtime_problems()` aborts boot in prod |
| Open admin API | admin token required outside dev; prod refuses to boot without it |
| Oversized bodies | `MAX_BODY_BYTES` → 413 |
| Cross-origin calls to a LAN service | explicit CORS allow-list |
| Model name injected into provider URL | strict model-name charset validation |

**Residual risks (documented):** detection misses are forwarded in clear text (names need
the optional NER passes); a single global admin token in the open-source tier; audit writes
are best effort after forwarding, with no per-team sequence number yet; the `mask` policy
mode currently behaves like `tokenize`.

## 6. Testing

`pytest` runs the unit lane without a database; tests marked `integration` need
`RUN_INTEGRATION=1` and a live Postgres. Result for this submission: 357 passed, 6 skipped
(see `../evaluation/pytest_unit_lane.txt`). Each fixed audit finding has a regression test
in `tests/test_security_fixes.py`.
