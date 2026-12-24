# rhizome (backend)

Python package behind Rhizome: FastAPI app, ingest pipeline, `rhz` CLI and the MCP server.
See the repository README for the project overview.

| Package | Holds |
| --- | --- |
| `rxf/` | the exchange format, versions 1 and 2: models, checks, guides |
| `inference/` | everything that may call a model: reading runs, prompts, comparison, rereading |
| `pipeline/` | import, canonicalisation, graph, evidence and document index, rebuild, decisions |
| `services/` | search, recall, views, readings, documents, concepts, relations, benchmarks |
| `api/`, `cli.py`, `mcp_server.py`, `client.py` | the entry points; `client.py` gives all of them the same answers |

```bash
python -m pytest -q backend/tests          # offline, no key needed
rhz bench-extraction backend/tests/fixtures/knowledge-bench --out ./eval --offline
RHIZOME_BENCH=1 python -m pytest -q -s backend/tests/test_knowledge_scale.py   # 1,000 made-up papers, about 20 minutes
```
