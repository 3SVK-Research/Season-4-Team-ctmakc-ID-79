---
title: "RedactGate: A Self-Hosted, Reversible PII Firewall for Using Cloud LLMs in Regulated Firms"
author:
  - Maksym Stepanenko (INNOVA CONSULT LTD, Ottawa, Canada)
date: "December 2026. Submission to the National Research & Cloud Innovation Challenge, Season 4 (3SVK), Cloud Engineering track"
abstract: |
  Accounting, tax, immigration and legal practices handle documents full of regulated
  identifiers (social insurance numbers, tax and business numbers, bank accounts, names)
  and their staff increasingly paste such documents into cloud large language models
  (LLMs). Blocking the tools does not remove the demand; sending raw data to a third-party
  API is hard to defend to a regulator or client. We present RedactGate, an open-source
  (AGPL-3.0) gateway that sits between users and any cloud LLM behind an
  OpenAI-compatible endpoint. It detects sensitive entities with jurisdiction-specific
  regular-expression packs plus checksum validators, optionally augmented by Presidio NER
  and an LLM-based NER pass; replaces each value with a typed placeholder whose mapping is
  stored encrypted with AES-256-GCM under a per-session key; keeps placeholders consistent
  for repeated values so the model can still reason about "the same client"; restores real
  values in the model's answer, including inside a token stream; and writes a
  hash-chained, append-only audit record holding only entity-type counts. On the 27-row
  synthetic golden set bundled with the code, the dependency-free regex path reaches a
  macro-averaged recall of 69.43% and precision of 84.84% under the strict type-matching
  rule, and replaces 70 of the 72 labeled structured identifiers (97.2%) when entity type
  labels are ignored; personal and organization names are not found without the NER
  passes. Vault round-trip and stream re-inflation are exact on all 27 rows, and the unit
  test lane passes (357 passed, 6 skipped integration tests). We report these numbers
  from runs made without network access, list what we did not reproduce, and describe
  how the evaluation set should grow.
geometry: margin=2.2cm
fontsize: 11pt
colorlinks: true
---

# 1. Introduction

Small and mid-sized professional firms (tax preparers, bookkeepers, immigration
consultants, law offices) were among the first to find practical value in general-purpose
LLMs: summarizing a client's bank statement, drafting a letter to a tax authority,
checking an immigration form for gaps. The same documents carry the identifiers that
privacy law and professional rules protect most strictly: a Canadian Social Insurance
Number (SIN), a Canada Revenue Agency business number, a US Social Security Number, an
IBAN, a Ukrainian taxpayer number, a client's name and email.

Firms face a poor choice. Banning cloud assistants pushes staff to use them on personal
accounts, with no record of what was sent. Allowing them means raw client identifiers
leave the firm's perimeter and are processed and possibly retained by a third party under
terms the firm does not control. Local models avoid the transfer but, on the hardware a
small firm owns, are usually weaker than frontier cloud models.

RedactGate takes a third path: keep using the cloud model, but never send it the raw
identifiers. The design goals are:

1. **No raw regulated identifier crosses the perimeter** for the entity types the
   detectors cover.
2. **Answer quality survives redaction.** The model receives typed placeholders such as
   `[[SIN_3fa21c]]`, and the same value always maps to the same placeholder within a
   request, so the model can still follow references.
3. **The user gets real values back.** Placeholders in the answer are replaced with the
   original values before the user sees them, including in streamed responses.
4. **The firm can prove what happened.** Every request produces a tamper-evident audit
   record that contains entity-type counts and never the values themselves.
5. **Drop-in adoption.** Any client that speaks the OpenAI chat API (SDKs, IDE
   assistants, chat front-ends) is pointed at RedactGate by changing its base URL.

This paper describes the architecture (Section 3), the detection, tokenization,
re-inflation and audit mechanisms (Section 4), an evaluation we re-ran for this
submission with exact commands (Section 5), and the limitations that remain
(Section 6). Code, tests and the evaluation harness are public at
`github.com/ctmakc/redactgate` under AGPL-3.0.

**Contributions.** (i) An end-to-end, self-hostable design that combines multi-pass
detection, reversible keyed tokenization with referential consistency, stream-safe
re-inflation and a hash-chained audit log behind an OpenAI-compatible API; (ii)
jurisdiction packs with checksum validators for Canadian, US, EU, Ukrainian and Canadian
immigration (IRCC) identifiers; (iii) a reproducible, network-free evaluation protocol
with per-type and type-agnostic views that separates "labeled with the wrong type" from
"leaked"; (iv) an honest account of where the current system falls short.

# 2. Related work

We limit this section to systems and primitives we use or build on directly.

**PII detection toolkits.** Microsoft Presidio is an open-source framework that combines
pattern recognizers, checksums and NER models (commonly spaCy pipelines) to detect and
anonymize personal data in text. RedactGate uses Presidio as an optional second detection
pass and borrows its general structure (recognizers that emit scored spans, followed by
conflict resolution). Our regex packs differ in scope: they target national tax, business
and immigration identifiers with explicit checksum validation (Luhn for SIN and cards,
ISO 13616 mod-97 for IBAN, and format and check-digit rules for other identifiers).

**De-identification and pseudonymization.** Health-data de-identification practice (for
example the HIPAA Safe Harbor list of identifiers) and the GDPR notion of pseudonymization
both distinguish between removing identifiers and replacing them with reversible
surrogates whose re-identification key is held separately. RedactGate is a
pseudonymization system in this sense: the mapping from placeholder to value exists, is
encrypted, and stays inside the operator's perimeter.

**Tokenization and format-preserving encryption.** Payment-card tokenization replaces a
primary account number with a surrogate that is useless without access to a vault.
Format-preserving encryption (NIST SP 800-38G, FF1) produces ciphertexts that look like
the input format. RedactGate uses vault tokenization with explicit, typed placeholders
instead of format-preserving output: a placeholder like `[[SIN_3fa21c]]` tells the LLM
the type of the hidden value (which helps answer quality) and cannot be mistaken for a
real identifier by the model or by a later reader.

**Tamper-evident logging.** Hash-chaining each log entry to its predecessor with a keyed
MAC so that later modification is detectable goes back at least to Schneier and Kelsey's
work on secure audit logs; Crosby and Wallach later proposed more efficient
tamper-evident data structures. RedactGate's audit log is a simple per-team HMAC chain
enforced together with database triggers that reject updates, deletes and truncation.

**Cryptographic primitives.** AES-GCM (NIST SP 800-38D) for authenticated encryption,
HKDF (RFC 5869) for per-session key derivation, HMAC-SHA256 (RFC 2104) for keyed
fingerprints and audit chaining, and Argon2 for API-key hashing.

We do not claim novelty for any single primitive; the contribution is the combination
and the engineering needed to make it transparent to existing LLM clients.

# 3. System architecture

```
 Client (OpenAI SDK, IDE assistant, chat UI)
    |  POST /v1/chat/completions | /v1/responses   (base_url = RedactGate)
    v
 +---------------- RedactGate (inside the operator's perimeter) ----------------+
 | 1 auth (argon2 API key), body-size limit                                     |
 | 2 extract every text field; NFKC normalize; strip zero-width characters      |
 | 3 detect: regex packs + validators | Presidio NER (opt.) | LLM-NER (opt.)     |
 | 4 merge overlapping spans; policy: filter, hard-block, provider allow-list   |
 | 5 vault.tokenize under ONE session (AES-256-GCM, HKDF per-session key)       |
 +---------------------------------------+--------------------------------------+
                                         | sanitized payload: [[SIN_3fa21c]] ...
                                         v
                    cloud LLM (anthropic | openai | gemini | azure | bedrock |
                               do-genai) or local ollama
                                         |
                                         v  answer / SSE stream with placeholders
 +---------------------------------------+--------------------------------------+
 | 6 re-inflate (StreamDetokenizer holds back partial placeholders)             |
 | 7 audit_event: entity-type counts only, HMAC chain, append-only              |
 +---------------------------------------+--------------------------------------+
                                         v
 Client receives the answer with real values restored
```

The service is a FastAPI application backed by Postgres 16 (sessions, encrypted token
map, policies, audit log, evaluation runs) and Redis (an `arq` worker for asynchronous
fidelity evaluation). A Next.js admin console reads statistics, the audit log and
policies through a token-protected JSON API. A `docker compose` file brings up the API,
worker, Postgres and Redis, with optional profiles for a local Ollama model (fully
air-gapped operation) and the admin UI.

The upstream provider is chosen by the operator (`AI_PROVIDER`), never by the caller.
Adapters translate the sanitized OpenAI-format payload to each provider's native API for
both complete and streamed responses.

# 4. Method

## 4.1 Extraction and normalization

An OpenAI chat payload has text in many places: message `content` strings, multi-part
content arrays, tool-call argument strings, and, for the Responses API, nested message
items. A single walker extracts every redactable string in a stable order and re-injects
the sanitized strings in the same order. An adversarial internal audit (Section 4.6)
found that earlier versions missed tool-call arguments and nested Responses input; both
are covered by regression tests.

Before detection, each string is NFKC-normalized and stripped of zero-width and soft
hyphen characters. This folds full-width digits, non-breaking spaces and invisible
separators back to canonical forms, so `１００ ０００ ００９` or a SIN split by a
zero-width space is still matched. The normalized text is what gets tokenized and
forwarded, so the upstream never sees the evasive form either.

## 4.2 Multi-pass detection

Detection runs up to three passes concurrently and merges their output:

* **Regex jurisdiction packs** (always on, zero optional dependencies). Packs are YAML
  files with typed patterns and optional validator names. The bundled packs are
  GENERIC (email, phone, credit card, IBAN, IPv4/IPv6, date of birth), CA (SIN, CRA
  business number, GST/HST account, Quebec NEQ), US (SSN, EIN, ITIN), EU (IBAN, VAT),
  UA (EDRPOU, IPN, Ukrainian IBAN) and IRCC (UCI, application number). Validators
  (Luhn, SIN check, IBAN mod-97, SSN/EIN/ITIN structure rules, EDRPOU and IPN
  check digits, UCI rules) reject strings that match the shape but fail the checksum,
  which is the main defense against false positives on arbitrary nine-digit numbers.
* **Presidio NER** (optional `ner` extra). Adds generic entities such as PERSON, ORG and
  LOCATION, mapped to RedactGate types.
* **LLM-NER** (optional). Asks the configured provider for structured entity spans. It
  is tolerant of failure (returns nothing). Because it sends raw text to the configured
  provider, it is appropriate mainly when that provider is local (Ollama).

Each pass is failure-isolated: an exception in an optional pass contributes no spans and
never aborts detection. Spans are merged by a pure resolver that sorts by start offset
and, within an overlapping cluster, keeps the span with the highest score, then the
longest span, then the most trusted source (manual > regex > LLM > Presidio).

## 4.3 Policy

A policy selects packs, a mode (`tokenize`, `mask`, `hard_block`), a list of blocked
entity types and a provider allow-list. Detected spans are filtered by the policy; if the
mode is `hard_block` or any blocked type is present, the request is refused with HTTP 422
and a *blocked* audit event is written, so nothing is forwarded. In the current code the
`mask` mode is declared in the schema but the pipeline handles it like `tokenize`
(Section 6).

## 4.4 Reversible tokenization with referential consistency

All texts in one request are tokenized under a single redaction session, so a client's
SIN that appears in the system prompt, the user message and a tool argument gets the
same placeholder everywhere. For each span:

1. A keyed fingerprint `HMAC-SHA256(K_fp, session_id : type : value)` is computed.
2. If the session already holds a record with that fingerprint, its placeholder is
   reused and an occurrence counter is incremented (referential consistency).
3. Otherwise a new placeholder `[[TYPE_hex]]` is allocated with a **random** 6-hex-digit
   suffix (lengthened on collision), and the value is encrypted with AES-256-GCM under a
   per-session data key `DEK = HKDF-SHA256(K_master, salt = session_id,
   info = "redactgate-dek-v1")`, with a fresh 96-bit nonce.
4. Spans are replaced right to left, so earlier offsets stay valid.

The random suffix matters: an earlier version derived the suffix from the value
fingerprint, which leaked 24 bits about the value to the upstream; the internal audit
flagged it and it was changed. The token store enforces uniqueness of `(session,
fingerprint)` and `(session, placeholder)`, both in the in-memory reference store and in
Postgres (`UNIQUE` constraints on `token_map`). Persisted state is ciphertext plus a
keyed fingerprint; without the master key and fingerprint key the store does not reveal
values. Sessions expire after a configurable TTL (24 hours by default).

## 4.5 Re-inflation, including inside a stream

For a complete response, every placeholder in the assistant text that belongs to the
session is decrypted and substituted; unknown placeholders are left as they are, so the
model cannot cause values from other sessions to be revealed by guessing placeholders.

Streaming is harder: an SSE stream may split `[[SIN_3fa21c]]` across several chunks, and
naive substitution would either emit a half placeholder or miss it. The
`StreamDetokenizer` keeps a tail buffer. After each chunk it computes, with an anchored
regular expression, the length of the longest suffix that could still grow into a
placeholder (`[`, `[[`, `[[SIN`, `[[SIN_3f`, ...), holds back that suffix (bounded by a
64-character maximum placeholder length), and emits only text that is fully resolved.
`flush()` resolves the remainder at end of stream. The invariant tested is that the
concatenation of all emitted pieces equals the non-streaming re-inflation of the full
text. Because an SSE generator outlives the request's database session, the proxy
pre-resolves the session's token map into memory before the stream starts.

## 4.6 Audit and operational hardening

Each request appends an `audit_event` row containing team, API key id, session id,
route, provider, a map of entity type to count, a blocked flag, token counts and latency.
No entity value is stored. The row's `event_hash = HMAC-SHA256(K_audit, prev_hash ||
canonical_json(payload))` chains it to the team's previous event (genesis is 64 zeros);
`verify_chain` recomputes the chain and detects any modified row. Appends for a team are
serialized with a transaction-scoped Postgres advisory lock so concurrent requests cannot
fork the chain. Row-level triggers reject `UPDATE` and `DELETE`; a statement-level
trigger rejects `TRUNCATE`, and those privileges are revoked from the application role.

In June 2026 the project ran a multi-agent adversarial review of eight attack surfaces
(leakage, cryptography, authorization, audit integrity, streaming, ReDoS/SSRF/SQL
injection, provider adapters, concurrency). The project's security document lists 13
confirmed findings: 11 fixed with regression tests (for example missing extraction of
tool-call arguments, missing Unicode normalization, development keys usable in
production, an admin API open when its token was empty, the audit-chain fork under
concurrency, unbounded request bodies, wildcard CORS, model-name injection into a
provider URL), one partially fixed and one documented as a limitation. In production
mode the service refuses to start without explicit master, fingerprint and audit keys,
an admin token, and mandatory API keys.

# 5. Evaluation

## 5.1 Setup

All runs were made for this submission on 2 December 2026 against commit `6baa775` of
the public repository, with Python 3.12.3 on Linux x86_64, inside a network namespace
with no external interface (loopback only). Presidio and spaCy were not installed, and
`ENABLE_PRESIDIO` and `ENABLE_LLM_NER` were false. Therefore **only the regex packs,
validators, span merger and vault were evaluated**. No LLM provider was called, so
answer fidelity was not measured. Exact commands and raw outputs are in
`evaluation/RESULTS.md` and the files next to it.

**Data.** The golden sets bundled in `eval/golden/` are three JSONL files (`ca`, `eu`,
`us`) of nine synthetic rows each, written by the project authors. Each row has text, a
list of labeled spans (type, start, end) and a question. Values are synthetic (for
example, SINs and IBANs chosen to pass their checksums). In total there are 27 rows and
89 labeled spans across 18 entity types; the texts are mostly English, with French,
German, Ukrainian and Russian rows. The set is small and was written by the same people who wrote the
rules, so the results below describe the behavior of the system on these fixtures and
are not an estimate of performance on real client documents.

**Metrics.** `eval/harness.py` counts a labeled span as found if a detected span of the
*same type* overlaps it, matching each detection to at most one label, and reports recall
and precision per set and their unweighted mean. We added a supplementary script
(`evaluation/extra_metrics.py`) that reuses the same matching rule and reports
micro-averaged and per-type figures, plus a *type-agnostic coverage* view: the share of
labeled spans overlapped by any detection regardless of type. For a privacy firewall
the second view is the one that answers "did the value leave in clear text?", while the
first answers "was it labeled correctly?". The script also checks vault round-trip,
stream re-inflation under chunk sizes of 1 to 7 characters, referential consistency, and
records latency.

## 5.2 Detection

Table 1. Regex-only detection on the bundled golden sets (`python -m eval.harness`).

| Set | Rows | Recall | Precision |
|---|---:|---:|---:|
| ca | 9 | 73.33% | 91.67% |
| eu | 9 | 48.28% | 70.00% |
| us | 9 | 86.67% | 92.86% |
| mean (macro) | | 69.43% | 84.84% |

Micro-averaged over all rows: 89 labeled spans, 72 detections, 62 true positives, recall
0.6966 and precision 0.8611.

Table 2. Per-type recall under the type-matching rule (`extra_metrics.py`).

| Entity type | Labeled | Found | | Entity type | Labeled | Found |
|---|---:|---:|---|---|---:|---:|
| EMAIL | 15 | 15 | | PERSON | 15 | 0 |
| SIN | 7 | 7 | | PHONE | 10 | 8 |
| SSN | 7 | 7 | | VAT | 4 | 1 |
| IBAN | 6 | 6 | | IBAN_UA | 3 | 0 |
| BUSINESS_NUMBER | 4 | 4 | | GST_HST | 2 | 0 |
| EIN | 3 | 3 | | ORG | 2 | 0 |
| CREDIT_CARD | 3 | 3 | | ITIN | 2 | 2 |
| EDRPOU | 2 | 2 | | NEQ | 2 | 2 |
| IPN | 1 | 1 | | UCI | 1 | 1 |

The picture is sharply bimodal. Identifiers with a fixed structure and a checksum are
found in every labeled instance (SIN, SSN, EIN, ITIN, business number, NEQ, IBAN, card,
EDRPOU, IPN, UCI, and also email). The misses fall into three groups:

* **Names (PERSON 0/15, ORG 0/2).** The regex path has no name recognizer by design;
  names are the job of the Presidio and LLM-NER passes, which were disabled. A
  regex-only deployment does **not** protect names.
* **Type confusion (IBAN_UA 0/3, GST_HST 0/2, VAT 1/4).** The supplementary run counts
  10 detections with no same-type label (IBAN 6, BUSINESS_NUMBER 2, VAT 2). Under the
  type-agnostic view all IBAN_UA and GST_HST values were covered, which is consistent
  with Ukrainian IBANs being labeled by the generic IBAN pattern and GST/HST program
  accounts by the business-number pattern (both share the nine-digit BN root). These
  values were replaced; only the label is wrong. The strict metric still penalizes them
  twice (a missed label and an unmatched detection), which explains most of the low EU
  precision.
* **Phone numbers (PHONE 8/10).** Two labeled phone numbers were not overlapped by any
  detection; we did not analyze their formats further for this paper.

Type-agnostic coverage is 70/89 (78.65%). Every one of the 19 uncovered spans is a
PERSON (15), ORG (2) or PHONE (2). Equivalently, **70 of the 72 labeled spans that are
not names were replaced (97.2%)**, and in all 70 cases one detection covers the whole
labeled span, so no partial value leaks around a placeholder on this set.

## 5.3 Vault and stream correctness

On all 27 golden rows, `detokenize(tokenize(x)) == x` held exactly (27/27), and stream
re-inflation reproduced the original text for every chunk size from 1 to 7 characters
(27/27). In a referential-consistency probe with one SIN repeated twice and one distinct
SIN, the three spans became two distinct placeholders, as intended.

## 5.4 Unit test lane

`pytest` (unit lane, no database) reported **357 passed and 6 skipped**; the skipped tests
are integration tests that need a live Postgres. The suite covers placeholder grammar and
partial-tail buffering, span merging, every validator, every pack with positive and
negative cases, vault round-trip and the property that the store alone cannot reveal a
value, stream de-tokenization with placeholders split across chunks, policy hard-block,
audit chaining and tamper detection, payload extraction and injection (including tool
calls and Responses input), provider adapters against mocked upstreams, an end-to-end
proxy test with a fake provider, authentication, and one regression test per fixed audit
finding.

## 5.5 Latency

On the evaluation machine, the median wall-clock time per golden row was 0.447 ms for
regex detection and 0.103 ms for tokenization with the in-memory store (n = 27; the first
call includes pack loading). This is indicative only: the rows are short, the sample is
small, and it excludes the database, network and the optional NER passes, which would
dominate in a real deployment. We do not report tail latency from this run.

## 5.6 Numbers we did not reproduce

The project README reports detection recall of 73 to 96%, precision of 85 to 93% and a
mean LLM-judged answer fidelity of about 77% for a local qwen2.5 model via Ollama
(commit `c87cf87`, 21 June 2026; per-set fidelity 54%, 87% and 91% in that commit
message). We did not re-run that configuration for this paper, because it requires an
LLM provider. Our regex-only CA and US results lie within the earlier recall and
precision ranges, while our EU result is below them; the configuration that produced the
earlier figures is not recorded in the repository, so we cannot attribute the
difference. The fidelity number should be read as a previously measured, unverified
result.

The repository also contains a desktop anonymizer built on the same engine with a
rule-based name recognizer. Its hand-written snippet check (`eval/desktop/heldout.py`)
found 55/55 and 32/32 labeled values in its two snippet sets when we re-ran it, but the
project's own notes state that the rules were adjusted after the second set first scored
87.5% on names, organizations and accounts, so neither set is a clean held-out test. That
recognizer is not part of the proxy path evaluated above.

# 6. Limitations

* **Small, author-written evaluation set.** 27 rows and 89 spans is enough to catch
  regressions, not to estimate real-world recall. Real client documents (bank
  statements, tax slips, scanned forms, mixed languages) are longer and noisier.
* **Names require optional NER.** Without Presidio or LLM-NER, PERSON and ORG recall is
  zero on our set. LLM-NER with a cloud provider would send raw text to that provider
  and therefore only makes sense with a local model.
* **Detection is the security boundary.** Anything the detectors miss is forwarded in
  clear text. Free-text quasi-identifiers (an address, a rare job title, a date
  combination) are not covered by the packs.
* **Type labels can be wrong.** Type confusion does not leak data but gives the model a
  wrong hint (an IBAN labeled as generic IBAN rather than Ukrainian IBAN), which may
  matter for answer quality; we have not measured this effect.
* **Answer fidelity is unverified here.** The redact, answer, restore round trip may
  degrade answers when the model needs a hidden value's content (for example, "is this
  SIN valid?" or arithmetic on an account number). We did not measure fidelity in this
  study.
* **`mask` policy mode** is declared but currently behaves like `tokenize`.
* **Audit is best effort at the edge.** A request is forwarded before its audit row is
  committed; failures are logged loudly but do not block the request, and there is no
  per-team sequence number yet to detect a missing event (as opposed to a modified one).
* **Single admin token.** The open-source tier uses one global admin token and the admin
  API is not tenant-scoped.

# 7. Future work

**Growing and cleaning the golden set (planned, not done).** The most valuable next step
is a larger, more varied, well-labeled evaluation set. The challenge sponsor, Adaption
Labs, offers an "Adaptive Data" platform for working with training and evaluation data.
We plan to evaluate it for three tasks, using only synthetic seeds: (1) expanding each
golden row into many surface variants (other languages, OCR-style noise, different
separators and layouts, names from many cultures) while keeping span labels aligned; (2)
generating realistic document-length fixtures (statements, invoices, immigration letters)
with synthetic identifiers that pass checksums; and (3) cleaning the set by finding
inconsistent or ambiguous labels, such as the IBAN versus IBAN_UA and GST/HST versus
business-number overlaps surfaced in Section 5.2. Any generated data would be reviewed,
kept synthetic, versioned next to the current fixtures, and reported separately from the
hand-written set so that results remain comparable.

**Other directions.** Re-running the answer-fidelity benchmark with exact configuration
recorded and with both local and frontier models; a type-agnostic leakage metric in the
main harness; resolving the type-confusion cases by preferring the more specific pack
when two patterns cover the same span; a locally hosted NER model in the default
container so names are covered without any external call; a real `mask` mode; a
fail-closed audit option and per-team sequence numbers; and tenant-scoped admin access
for hosted deployments.

# 8. Conclusion

RedactGate shows that a small firm can keep using cloud LLMs while keeping structured
client identifiers inside its own perimeter, using well-understood building blocks:
checksum-validated pattern packs, a keyed and encrypted token vault with referential
consistency, stream-safe restoration and a hash-chained audit log, all behind the API that
existing tools already speak. On the bundled synthetic set, the dependency-free path
replaces nearly all structured identifiers (70 of 72) and restores them exactly, while
names clearly need the optional NER passes. The main open problem is evidence: a larger
and more realistic evaluation set and a properly recorded answer-fidelity study, which is
where we intend to focus next.

# Availability and reproducibility

Source: `https://github.com/ctmakc/redactgate` (AGPL-3.0-or-later). Evaluation commands,
commit hash and raw outputs: `submission-3svk-s4/evaluation/`. Technical documentation:
`submission-3svk-s4/docs/TECHNICAL.md`.

# References

1. Microsoft. Presidio: data protection and de-identification SDK. Open-source project,
   `https://github.com/microsoft/presidio`.
2. B. Schneier and J. Kelsey. Secure audit logs to support computer forensics. ACM
   Transactions on Information and System Security, 2(2), 1999.
3. S. A. Crosby and D. S. Wallach. Efficient data structures for tamper-evident logging.
   USENIX Security Symposium, 2009.
4. M. Dworkin. Recommendation for Block Cipher Modes of Operation: Galois/Counter Mode
   (GCM) and GMAC. NIST SP 800-38D, 2007.
5. M. Dworkin. Recommendation for Block Cipher Modes of Operation: Methods for
   Format-Preserving Encryption. NIST SP 800-38G, 2016.
6. H. Krawczyk and P. Eronen. HMAC-based Extract-and-Expand Key Derivation Function
   (HKDF). RFC 5869, 2010.
7. H. Krawczyk, M. Bellare and R. Canetti. HMAC: Keyed-Hashing for Message
   Authentication. RFC 2104, 1997.
8. Regulation (EU) 2016/679 (General Data Protection Regulation), Article 4(5),
   definition of pseudonymisation.
