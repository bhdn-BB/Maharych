# Load tests (Apache JMeter)

These tests put load on the system's **own infrastructure**: Nginx → Go API → PostgreSQL (and Go → internal HTTP → Voice AI when an interview is deleted). The Gemini API is an external shared service whose throughput and quotas we do not control, so no test request reaches it. The microphone → Gemini → result → PDF flow is **not** tested here.

## Scenarios (`rest_api.jmx`)

| Thread group | Setup (once per thread) | Loop |
|---|---|---|
| User journey | registration, profile | sign-in → interview options → profile → start interview → status → history → delete |
| Read only | registration, profile, one interview | interview options → profile → history |

There is a random pause of 0.5–1.5 s between requests. Setup requests (`00 …`) run once per thread and are excluded from the report.

## Running

Java and JMeter are not needed locally: JMeter runs in Docker (`justb4/jmeter:5.5`) on the Compose network and calls Nginx directly.

The stack **must** run without SMTP, otherwise every registration sends a real email (the script checks this and stops):

```bash
SMTP_HOST= SMTP_USER= SMTP_PASSWORD= docker compose up --build -d
python tests/load/run_load.py --levels 10 25 50 100 200 --duration 180
```

`--levels` sets the number of threads in **each** of the two groups (twice as many in total); the default is `10 25 50 100`. For a quick check: `--levels 1 --duration 20 --rampup 1`.

After the test, restore the normal configuration: `docker compose up -d backend`.

## Results

Written to `tests/load/results/` (not committed):

- `uNNN/report/index.html`: JMeter HTML report for level NNN;
- `uNNN/results.jtl`, `uNNN/jmeter.log`: raw measurements and log;
- `uNNN/resources.json`: container CPU and memory from `docker stats`;
- `summary.md`: summary tables by level and request.
