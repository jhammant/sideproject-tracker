# Test fixtures

Every fixture in this directory is synthetic. Hostnames, project records, search results, identifiers and measurements are invented examples. Provider names, request paths, status codes and response field names model the interfaces the tests exercise.

To rebuild the four Pulse snapshots and the 24 monthly Wikipedia view counts, run this command from the repository root.

```bash
python3 tests/fixtures/generate_series.py
```

The generator uses fixed samples and dates. It needs only the Python standard library. Edit the remaining fixtures directly.

| Directory | What the tests exercise |
| --- | --- |
| `config/`, `html/` | Example catalogues and pages for collector tests, including malformed markup |
| `loom/` | Service discovery, access levels, host aliases and sleeping services |
| `pulse/` | Daily traffic, missing observations and historical repository stars |
| `pulse_revenue/`, `pulse_stripe_split/` | Currency units, shared accounts, refunds and recurring revenue |
| `radar/` | Search clustering, feed parsing, robots rules, monthly trends, example run summaries and a runner request sequence |
