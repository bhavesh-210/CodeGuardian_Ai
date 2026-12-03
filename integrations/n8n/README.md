# n8n RAG pipeline for CodeGuardian

Two n8n workflows that connect to the CodeGuardian web dashboard API and build a question-answering knowledge base
from CodeGuardian's own results. Everything runs locally and for free: n8n, Ollama embeddings and an Ollama chat model.

![n8n workflows](n8n_rag_workflows.png)

| Workflow | Webhook | What it does |
| --- | --- | --- |
| `codeguardian_rag_ingest.json` | `POST /webhook/codeguardian-ingest` `{"source": "<project folder or GitHub URL>", "demo": false, "fix": true}` | Starts a CodeGuardian run (`POST /api/runs`), polls `/api/runs/{id}` every 3 s, picks all found bugs when the agent asks (`/review`, skip with `"fix": false`), waits for the proven fix, fetches the agent report, turns bugs, proof checklist, fix and report into documents, splits them (1200 chars, 150 overlap), embeds them with `nomic-embed-text` and stores them in the in-memory vector store `codeguardian_kb`. |
| `codeguardian_rag_ask.json` | `POST /webhook/codeguardian-ask` `{"question": "..."}`, or n8n's chat (**Open chat** in the editor) | Retrieves the top 4 chunks for the question, builds a grounded prompt (answer only from the context, give `file:line`, otherwise "I don't know"), answers with `qwen2.5-coder:7b` and returns the answer with its sources. |

The approve / reject decision stays with the human in the dashboard: the ingest workflow never approves or commits a fix.

## Setup

```bash
ollama pull nomic-embed-text            # embeddings; qwen2.5-coder:7b answers
.venv/bin/python -m codeguardian.web --port 8501 --no-browser   # the CodeGuardian API
```

In n8n: create an **Ollama** credential (base URL `http://127.0.0.1:11434`), import both JSON files
(Workflows → Import from file, or `n8n import:workflow --input=<file>`), pick the credential on the Ollama nodes, and
publish both workflows. The vector store lives in n8n's memory, so re-run the ingest workflow after restarting n8n.

```bash
curl -X POST localhost:5678/webhook/codeguardian-ingest -H 'Content-Type: application/json' \
  -d "{\"source\":\"$PWD/examples/shop\",\"demo\":true}"
curl -X POST localhost:5678/webhook/codeguardian-ask -H 'Content-Type: application/json' \
  -d '{"question":"Which bugs did CodeGuardian find in the shop project, and where exactly are they?"}'
```

## Test run (n8n 2.8.4, macOS, 3 December 2026)

Ingest (offline demo model for the CodeGuardian run, everything else real):

| Project | Response from the ingest workflow |
| --- | --- |
| `examples/shop` | `{"status":"fixed","bugs_found":2,"documents":5,"chunks":13}` in 20 s |
| `examples/unsolvable_missing_dep` | `{"status":"gave_up","bugs_found":0,"documents":2,"chunks":3}` |

Questions to the ask workflow (answers shortened):

| Question | Answer | Correct? |
| --- | --- | --- |
| Which bugs did CodeGuardian find in the shop project, and where exactly are they? | 2 bugs: `shop/pricing.py:9` in `bulk_discount()` (qty > threshold, so exactly 10 items gets 0%) and `shop/inventory.py:8` in `get_stock()` (KeyError for unknown items). About 25 s. | yes |
| How was the shop fix proven? List the checks and their results. | The 6 checklist items: 11 passed / 0 failed, tests untouched, cause confirmed by a probe, output changed on 1 of 123 inputs with 296 crashes fixed, new regression test, 3 of 3 planted bugs caught. | yes |
| Why did CodeGuardian stop on the unsolvable_missing_dep project? | `ModuleNotFoundError` for `fancy_pdf_toolkit`: a missing dependency kept the tests from running. | yes |
| What is the capital of France? | "I don't know." (not in the knowledge base) | yes (refused) |

Note: n8n 2.8.4's *Vector Store Retriever* node fails with the in-memory store
(`Cannot read properties of undefined (reading 'asRetriever')`), so the ask workflow uses the vector store's
*Get Many* mode plus an explicit prompt instead of the Retrieval QA chain.
