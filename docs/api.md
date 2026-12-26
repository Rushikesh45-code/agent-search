# API and benchmark engine

`python server.py --port 8787` serves `/find`, `/inspect`, `/open` (contract `agent-search/1`) and `/health`.

- With `source.search_url`: calls that search, crawls the linked same-host pages, ranks them.
- Without it: searches the local index. Fill it with `python seed.py URL [URL ...]`.

## Benchmark (Git Bash, Node.js 22+, virtual environment active)

```bash
python seed.py https://docs.python.org/3/tutorial/venv.html
QUERY="virtual environments" ENGINE_CMD="python server.py --port 8787" bash run-benchmark.sh
MODE=practice NAME="yourname" TEAM_NAME="yourteam" EMAIL="you@example.com" ENGINE_CMD="python server.py --port 8787" bash run-benchmark.sh
```

Download `run-benchmark.sh` from https://hack.produck.dev/flame/benchmark. Keep the printed result link private.
The server log shows each search response, which is what to check after a practice run.

## Known limitations

- The format of `search_url` was not documented. `?q=` or a `{query}` placeholder is assumed; HTML and JSON results are read.
- One level of links from search results, at most 20 pages; no pagination, forms or logins.
- No PDF reading. `account` is ignored.
- Ranking is keyword based. `trust` is a simple heuristic (https, declared date, injection text).
- Injection warnings catch only a few common phrasings.
- `tokens` is estimated as characters / 4.
