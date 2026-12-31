---
title: "biblioHack — Kanban"
h1: "Kanban — project status"
raw_html: true
---
  <p class="intro">Status as of <strong>2026-12-31</strong>. <strong>Direction:</strong> going region-wide / library-agnostic — the app targets all eight RBPA provinces, with the user picking their own library of reference. "In progress" includes the autonomous work the system does for itself. Cards link the commit that shipped them where it helps; the continuous tasks have a live <a href="https://grafana.josearcos.me/d/bibliohack-crawl">Grafana dashboard</a> (LAN/Tailscale). <strong>Since 2026-07-16:</strong> the M7 backlist sweep finished on 2026-09-21 (~1.7M records), so the launch gate — catalogue coverage — is met. Two outages shaped the autumn: a deploy on 08-26 that came up on an empty database (recovered, data intact) and a crawler plane that failed silently for <strong>57 days</strong> (09-30 → 11-26) because its image predated a migration. Both were found by eye, not by an alert, which is why the detection layer tops the To-do. On the product side «más como este» is fast again, relevance recomputes in seconds, Umami measures usage, and embeddings moved to OpenRouter after Hugging Face ended free credits.</p>

  <div class="board">

    <!-- ── DONE ──────────────────────────────────────────── -->
    <section class="col done">
      <h2>Done <span class="n">54</span></h2>

      <div class="card">
        <h3>Crawler at a maintenance pace</h3>
        <p>The schedule was still the one that filled the catalogue: 24 discovery runs a day for ~100 new records, 1,200 availability probes a day over 1.7M records (a four-year lap). With the catalogue complete and no visitors yet, growth, refresh, shelf, covers and embeddings (500) now run <strong>once a day</strong>, backlist and canon <strong>once a week</strong>. <code>CRAWL_RATE</code> is untouched. The availability and embedding alert windows grew to 26 h and 28 h; <code>tests/ops/test_crawl_schedule.py</code> fails if a window stops fitting the timetable. How to go back is at the top of <code>infra/crawler/crontab</code>.</p>
        <div class="meta"><span class="tag t-done">2026-12-31</span><span class="tag t-ops">NAS REBUILD · ALERT RULES BY HAND</span></div>
      </div>

      <div class="card">
        <h3>Catalogue watch — an outage notice that hibernation can't silence</h3>
        <p>From 2026-12-19 to 12-30 Postgres was down (<code>NAS_BIND_IP</code> held an old address) and nothing said so: hibernation silences the <code>Biblio*</code> alerts and <code>/healthz</code> never touches the database. A <strong>GitHub Actions</strong> job now probes the public site every half hour (home, browse with ≥ 1M records, keyword search), opens an issue assigned to José when it stays down for six minutes, reminds once a day and closes it on recovery. Nothing to install on the NAS.</p>
        <div class="meta"><span class="tag t-done">2026-12-30</span></div>
      </div>

      <div class="card">
        <h3>«Solo disponibles»: ~5 min → a cached count</h3>
        <p>With <code>available=true</code> the total and facets were a live cube over every record whose copies' <em>latest</em> snapshot isn't blocking: 10.8M copies probed against the 11.8M-row hypertable, ~5 min. The proxy gave up and the query kept running in Postgres. <strong>(a) Read model</strong>, migration <code>0026</code>: <code>copy_latest_status</code>, one row per copy, kept by a trigger on <code>availability_snapshots</code> (newer wins, so a late older row can't regress it). Backfill 39 s + key 23 s on prod. <strong>Scoped cubes</strong>: «disponible», the reader's libraries, or both, form a <code>CubeScope</code> whose cube is cached per API process (30-min background refresh, 64 scopes). Network-wide «disponible» is the catalogue cube <em>minus</em> the ~35k records with nothing on the shelf (no active copy, or every one loaned/reserved/unavailable): 1.5 s + ~30 s off the request path, instead of testing 10.8M copies. Author and year filters still count live. <strong>(c) Timeouts</strong>: API sessions get <code>statement_timeout</code> 30 s (crawler sessions none) and a cancelled statement answers 503, not 500. The cube refresh lifts its own cap to 120 s. <strong>Measured on prod after the deploy, from the NAS:</strong> <code>available=true</code> 0.08 s (+ genre 0.07–0.09 s, title sort 0.05 s). The first build in each API process takes 38 s. Total 1,679,484 = 1,714,314 − 34,830 with nothing on the shelf.</p>
        <div class="meta"><span class="tag t-done">2026-12-12</span><span class="tag t-ops">BLOCKING MIGRATION · NAS REBUILD</span></div>
      </div>

      <div class="card">
        <h3><code>/browse</code> and semantic search: 13–15 s → under 2 s</h3>
        <p>Measured 2026-11-26 from outside: default <code>/catalog/browse</code> 14.7 s, title sort 12.9 s, <code>mode=semantic</code> 15.3 s. Four causes, four fixes. <strong>(1) Counts</strong> (<code>240cd86</code>): five full scans per browse (a <code>count(*)</code> + one per facet) became one <strong>facet cube</strong> (records per genre × language × audience × literary form, the faceted rule in the domain), cached per API process for the whole catalogue with a 10-min background refresh. <strong>(2) Semantic</strong> (<code>240cd86</code>): the KNN now walks HNSW (distance-only inner <code>ORDER BY</code> + iterative scan, D16 tie-break outside) and its total is the 200-neighbour pool. <strong>(3) Sort indexes</strong>, migration <code>0025</code>: <code>(title, titn)</code> and <code>(pub_year DESC NULLS LAST, titn DESC)</code>. Its deploy deadlocked against the crawler (<code>0f1f5db</code> → CONCURRENTLY), then outran the deploy job (<code>3aed5ef</code> → index-only revisions run in a detached <em>online</em> phase), then waited on ~100 zombie <code>covers</code> queries (see that card) and an orphan build (<code>73d542a</code>). <strong>(4) Page availability</strong> (<code>d1bb53c</code>): a <code>DISTINCT ON</code> read all 1.6 GB of availability snapshots to label 24 records (2.4 s); now a per-copy <code>LIMIT 1</code> down the primary key (83 ms). <strong>Measured 2026-12-12 from the NAS, warm:</strong> browse 0.3–0.9 s, title sort 0.22–0.61 s, semantic 1.3–1.8 s (0.5–1.5 s of it is the embedding call), hybrid 0.9–2.2 s, keyword 0.4–0.5 s. The «solo disponibles» count followed (card above).</p>
        <div class="meta"><span class="tag t-done">2026-12-12</span><span class="tag t-done">240cd86 · 73d542a · d1bb53c</span><span class="tag t-ops">ONLINE MIGRATION · NAS REBUILD</span></div>
      </div>

      <div class="card">
        <h3>~100 zombie <code>covers</code> queries — NOT IN → NOT EXISTS</h3>
        <p>Found 2026-12-12 because migration <code>0025</code>'s concurrent index build sat in «waiting for old snapshots» with 100 lockers. Every 2-hourly <code>covers</code> run had started <code>isbn NOT IN (SELECT isbn_13 FROM covers)</code>. Once the covers list outgrew <code>work_mem</code>, Postgres compared every catalogue ISBN with the whole list, so the query never finished. <code>run-job.sh</code> killed the client at its timeout, but the server kept going: about 100 queries, the oldest 8 days old, all eating NAS CPU and I/O. Fixed as <code>NOT EXISTS</code> (an anti-join), with a test that pins the plan at the smallest <code>work_mem</code>. The zombies were terminated by hand. It reaches production with the crawler rebuild. <strong>Not covered yet:</strong> a client-side job timeout still leaves server-side queries running. A <code>statement_timeout</code> on crawler sessions would bound them.</p>
        <div class="meta"><span class="tag t-done">2026-12-12</span><span class="tag t-ops">NAS REBUILD</span></div>
      </div>

      <div class="card">
        <h3>Crawl-plane detection layer — alerts + schema guard</h3>
        <p>The 57-day outage was found by eye; now the crawler reports on itself. <strong><code>bibliohack ops health-metrics</code></strong> (crontab, every 10 min) writes data-level signals to node-exporter's textfile collector — the same path the NAS backups use — and Prometheus alerts on them through the existing Alertmanager → Mailgun. Data, not job exit codes, because the jobs exited 0 throughout the outage: newest availability snapshot, relevance freshness, failures in the last hour, discovery cursors, records vs embeddings, schema drift. Queries were timed on production; the ~27 s embedding count is redone every 3 h using the previous textfile as its cache, and relevance freshness comes from the 100 best-scored rows via the score index. <strong>Schema guard:</strong> <code>run-job.sh</code> runs <code>bibliohack ops check-schema</code> before every job and refuses (exit 3, with the rebuild command) when the database isn't on <code>EXPECTED_SCHEMA_REVISION</code>; a test fails until that constant matches the Alembic head. <strong>Eight rules</strong> in <code>infra/monitoring/prometheus/bibliohack-alerts.yml</code>: schema drift and no snapshot in 9 h (critical); relevance &gt; 30 h, &gt; 200 failures/h, a cursor stuck 24 h with results ahead, embeddings flat for 7 h, metrics stale or absent (warning). Each has a firing and a quiet <code>promtool test rules</code> case (<code>make monitoring-check</code>, its own CI job gating the deploy), and three mutants are caught.</p>
        <div class="meta"><span class="tag t-done">2026-11-26</span><span class="tag t-done">52748d5</span><span class="tag t-ops">NAS REBUILD · RULES SYNCED</span></div>
      </div>

      <div class="card">
        <h3>Crawler plane outage 2026-09-30 → 11-26 — recovered</h3>
        <p>A health check on 2026-11-26 found the whole crawler plane failing for 57 days with no alert. The crawler image (built 09-28) predated migration <code>0024</code>, which dropped <code>relevance_score</code> from <code>bibliographic_records</code> on 09-30; the crawler doesn't ride CD, nobody rebuilt it, and every job that writes records hit <code>UndefinedColumnError</code>: no ingest since early October, no availability snapshot since 09-30, no relevance recompute, no embeddings. Discovery kept working (novedades cursor current at 67,831; the backlist re-probe moved the TITN mark to 2,686,623), so nothing looked stopped. <strong>Fix:</strong> crawler rebuilt on the NAS from <code>main</code>; a new <code>catalog requeue-failed</code> CLI (error-prefix filter, attempt cap, dry run grouped by error, behind a narrow <code>FailedTaskQueue</code> port) put <strong>73,153</strong> tasks back in the queue (72,832 persist failures + 321 one-off OPAC timeouts); relevance recomputed the same day. <code>mode=semantic</code> search, which answered 500 whenever the embedder failed, now degrades to keyword like hybrid. Lessons in AGENTS.md «Deploy traps».</p>
        <div class="meta"><span class="tag t-done">2026-11-26</span><span class="tag t-done">6581d02 · 594ce8a</span><span class="tag t-ops">NAS REBUILD</span></div>
      </div>

      <div class="card">
        <h3>Embeddings via OpenRouter (BGE-M3) + relevance-first backfill</h3>
        <p>Hugging Face stopped giving free accounts Inference credits: every embedding call — backfill and search-time query — answered <code>402 Payment Required</code>. A new <code>OpenRouterEmbedder</code> behind the existing <code>Embedder</code> port serves the same model (<code>baai/bge-m3</code>, 1024-d, ~$0.01/M tokens) on the app's OpenRouter key; <code>build_embedder()</code> picks the adapter from <code>EMBEDDING_PROVIDER</code> (HF kept as a fallback), so the embed job, semantic search and cold-start recs switch in one place. <code>catalog embed-check</code> re-embeds a sample and checks cosine parity (≥ 0.99) before two providers' vectors share the HNSW index. The backfill queue now follows <code>record_relevance.score</code> instead of TITN, and <code>EMBED_MAX</code> went 200 → 10,000 per 3-hourly run (batch 64). Parity checked in production before the backfill went on: cosine min 0.99919, mean 0.99996 over 20 stored records.</p>
        <div class="meta"><span class="tag t-done">2026-11-26</span><span class="tag t-done">6581d02</span></div>
      </div>

      <div class="card">
        <h3>Usage analytics — Umami</h3>
        <p>Page analytics through the NAS-hosted Umami, the same instance the other portfolio sites use: a small loader in the layout, the website id at build time, and the privacy page says what is measured.</p>
        <div class="meta"><span class="tag t-done">2026-11-06</span><span class="tag t-done">be053de</span></div>
      </div>

      <div class="card">
        <h3>«Más como este» walks the HNSW index</h3>
        <p><code>/catalog/records/{titn}/similar</code> ordered the KNN by <code>(distance, titn)</code>, which pgvector can't serve from the index — every call was a parallel seq scan + sort over 1.7M rows, ~4.6 s median and the cause of the recurring «High p99 latency» alert. The tie-break moved to an outer query (index scan, 8 ms warm), and <code>hnsw.iterative_scan = relaxed_order</code> keeps the strip full when the literary scope hides the nearest neighbours. Cold reads remain (1.3 GB index vs 128 MB <code>shared_buffers</code>) — measuring before spending NAS RAM.</p>
        <div class="meta"><span class="tag t-done">2026-10-23</span><span class="tag t-done">d32753f</span></div>
      </div>

      <div class="card">
        <h3>Relevance in its own table</h3>
        <p>The nightly recompute had timed out every night since mid-July: rewriting the score on the wide, eleven-index record row ran at ~30 rows/s, ~16 h for 1.7M rows against a 30-min budget. Migration <code>0024</code> moved it to a narrow <code>record_relevance</code> table (PK + score index), seeded per new record by an AFTER INSERT trigger; a chunked set-based upsert writes all 1.7M rows in ~93 s, and reads INNER JOIN so <code>/browse</code> still walks the score index (~40 ms). <strong>This is the migration that broke the un-rebuilt crawler</strong> — see the outage card.</p>
        <div class="meta"><span class="tag t-done">2026-09-30</span><span class="tag t-done">0c484b0</span></div>
      </div>

      <div class="card">
        <h3>Novedades unstuck + backlist re-probe</h3>
        <p>The OPAC relabelled its next-page control «Siguiente» → «Página Siguiente»; the exact-match selector saw no next page and discovery returned 0 TITNs <em>reported as success</em>, stuck at DOC 56,944 for months. The parser now suffix-matches, the gateway warns (<code>absysnet.search.no_next_control</code>) when a multi-page result has no next control, and a live Sep 2026 page is a fixture. Separately, the backlist cursor never re-probed the TITN high-water mark once caught up, so new acquisitions with a pre-2024 <code>@fepu</code> were never found; it now re-probes and only ever grows. Verified 2026-11-26: novedades cursor at its total (67,831), mark at 2,686,623.</p>
        <div class="meta"><span class="tag t-done">2026-09-28</span><span class="tag t-done">da5d1cc · 40071c5</span><span class="tag t-ops">NAS REBUILD</span></div>
      </div>

      <div class="card">
        <h3>M7 — network-wide backlist sweep complete</h3>
        <p>The pre-2024 TITN sweep finished on 2026-09-21 against the 06-26 high-water mark: every TITN probed, ~1.7M records mirrored across all eight provinces, the rest not found or non-books. With that the launch gate (catalogue coverage) is met. What runs now is a top-up: twice a day the cursor re-probes the mark and seeds what's new. Plan: <a href="m7-backlist-crawl.html">M7 Backlist Crawl</a>.</p>
        <div class="meta"><span class="tag t-done">2026-09-21</span><span class="tag t-ops">CRAWLER PLANE</span></div>
      </div>

      <div class="card">
        <h3>Portfolio standards + commit-en-verde.sh</h3>
        <p>AGENTS.md carries the portfolio engineering standards (TDD, DDD, SOLID, a branch-coverage ratchet with 100% on new code), and the only commit path for an agent is <code>herramientas/commit-en-verde.sh</code>: git identity, branch, exactly what is staged, no junk or large files, and the gate from <code>.puerta</code> (<code>make check</code>) <em>before</em> committing.</p>
        <div class="meta"><span class="tag t-done">2026-08-26 → 08-31</span><span class="tag t-done">2bafda1 · 0cb16b9</span></div>
      </div>

      <div class="card">
        <h3>Restore drill + Postgres shm 2 GB</h3>
        <p>A full dump restored into a clean Postgres showed the HNSW index build dying on Docker's default 64 MB <code>/dev/shm</code> while the load carried on silently (66 of 67 indexes); production had the same 64 MB. Now <code>shm_size: 2gb</code>. The rest of the drill was clean (21 tables, hypertable chunks, row counts matching).</p>
        <div class="meta"><span class="tag t-done">2026-08-28</span><span class="tag t-done">7a8536c</span></div>
      </div>

      <div class="card">
        <h3>Deploy outage 2026-08-26 — recovered</h3>
        <p>The first deploy after six quiet weeks failed twice over: the compose file pinned Postgres/MinIO to <code>192.168.1.130</code> while DHCP had moved the NAS to <code>.131</code> (containers stuck in <code>Created</code>), and the Postgres volume target pointed at a path the image doesn't use, so Postgres came up on an empty PGDATA — healthy, 200 OK, 21 tables, zero rows. No data was lost (7.3 GB on disk, 1,108,172 records recovered by fixing the mount); the IP moved to <code>${NAS_BIND_IP}</code>, which fails loudly when unset. <strong>Still open:</strong> a DHCP reservation for the NAS (To do).</p>
        <div class="meta"><span class="tag t-done">2026-08-27</span><span class="tag t-done">5f784e9 · 6a89867</span><span class="tag t-ops">OPS</span></div>
      </div>

      <div class="card">
        <h3>Chat &amp; Recommendations — P1 feedback loop</h3>
        <p>The recommender's return channel, shipped. Like / dislike / «más como esto» / «no me interesa» buttons on every recommendation card POST to <code>/api/recommendations/feedback</code>, appending to a new <code>recommendation_feedback</code> table (migration <code>0023</code>, <code>varchar</code> signal per the enum-ish-column convention — <code>read_rating</code> stays P2). The latest signal per record now re-weights the taste centroid — a <strong>weighted mean</strong> (shelf +1.0 · like +0.7 · dislike −0.5) with disliked / not-interested records hard-excluded — and its state hash joins the recommendations cache key, so a button press regenerates the batch on the next visit (no scheduler, same event-free pattern as the shelf fingerprint). Negative signals drop the card optimistically; the reskin phase-2 recommendations page hosts the UI. Gate green on the Mac (ruff · mypy clean, 664 passed, 83% cov; +use-case cache-bust + HTTP + DB integration tests for exclusion/re-ranking/state-hash, +frontend <code>sendFeedback</code>). <strong>Deploy:</strong> commit/push auto-deploys backend + frontend + migration <code>0023</code>; no NAS crawler rebuild. Foundation for P2–P4 (read-loop → chatbot → taste profile). Plan: <a href="chat-recommendations.html">Chat &amp; Recommendations</a>.</p>
        <div class="meta"><span class="tag t-done">2026-07-16</span><span class="tag t-done">da28331</span><span class="tag t-done">MIGRATION 0023</span></div>
      </div>

      <div class="card">
        <h3>Canon-resolve timeout fix — index-eligible trigram match</h3>
        <p>New 95% CPU plateaus every 4h (from 2026-07-13) were <code>canon_resolve</code> dying at its 1800s watchdog inside <code>canon match</code>: <code>similarity(title,q) &gt;= 0.5</code> is <strong>not index-eligible</strong> — only the <code>%</code>/<code>&lt;-&gt;</code> operators use the trigram GIN indexes — so each of ~989 unmatched seeds seq-scanned the (now 236k, doubled in 10 days) mirror at ~2.5s each and crossed the budget; the load landed in the uncapped Postgres container, pegging the host despite the crawler's cpuset. Fix: a shared <code>trgm_match.py</code> used by both the canon and shelf matchers — <code>SET LOCAL pg_trgm.similarity_threshold=0.5</code> + <code>title % q</code> (index-driven, EXPLAIN-validated on prod: 2.5s → 0.2–0.5s/row; author <code>EXISTS</code> stays function-form). Verified live: a full <code>canon match</code> sweep <strong>3m59s</strong> (was a 30-min kill), canon coverage unstalled and ticking (18.0% → now 20.2%).</p>
        <div class="meta"><span class="tag t-done">2026-07-14</span><span class="tag t-done">8a77e31</span></div>
      </div>

      <div class="card">
        <h3>NAS CPU spikes — lazy browser launch + CPU cap</h3>
        <p>The hourly <code>discover_worker</code> pegged the NAS CPU ~100% for 40–60 min/run behind a 7+-process idle Chromium stack. Two real bugs (the 40–60 min duration itself is by design — <code>WORKER_MAX=2000</code>): (1) <code>async with gateway</code> eagerly launched the pooled Camoufox session even though HTTP-first makes it fallback-only — now <strong>lazy</strong> (the browser launches on the first browser fetch, outside the hard timeout; a healthy run never starts one); (2) no container CPU cap. Deploy gotcha: <code>cpus:</code> fails on the NAS 4.4 kernel («NanoCPUs can not be set» — no CFS quota), so the cap is <code>cpuset: "0,1"</code> (pin 2 of 4 cores). Verified post-deploy: host CPU 69.5% idle mid-run (was pegged), crawler container 16.5% CPU, a 09:00 run finished browserless.</p>
        <div class="meta"><span class="tag t-done">2026-07-13</span><span class="tag t-done">e087383 · f4a0fc0</span></div>
      </div>

      <div class="card">
        <h3>Crawler hang — bounded browser fetches + job timeouts</h3>
        <p>Twice in six days (2026-07-03, 2026-07-09) the hourly <code>discover_worker</code> wedged after an OPAC timeout window — a browser <code>Page.goto</code> retry never returned, the process sat at 0% CPU, and (because of the crawl-lock <em>wait</em>) everything behind the lock, including the availability heartbeat, was starved for 16–85h until a manual <code>docker restart</code>. Two layers of fix: (1) <code>gateway.py</code> — a <code>fetch_hard_timeout_seconds</code> (120s) <code>asyncio.wait_for</code> bound on every rendered fetch + session recycle (bounded close, reopen-or-degrade-to-one-shot) on any fetch failure; (2) <code>run-job.sh</code> — a per-command <code>timeout --kill-after</code> budget wrapper (discover 900s, worker 6000s, …) that pkills leftover chromium. Regression tests for the wedged/failing-once sessions (649 passed). <strong>Still open (the detection layer):</strong> Loki/Grafana staleness alerts — see To&nbsp;do.</p>
        <div class="meta"><span class="tag t-done">2026-07-09</span><span class="tag t-done">c25a14b</span></div>
      </div>

      <div class="card">
        <h3>Shelf-resolve stall — fixed, now resolving on-OPAC</h3>
        <p>The long-standing anomaly (4+ consecutive health checks showed <code>shelf_opac_attempts_total = 0</code> with every unmatched entry <code>unchecked</code>) is <strong>closed</strong>: the demand-driven fetcher is now working end-to-end — <strong>75 OPAC attempts</strong>, 11 held / 46 not_held, 0 unchecked as of 2026-07-16. The 6-hourly <code>shelf_resolve</code> job resolves unmatched user-shelf books against the live OPAC as intended.</p>
        <div class="meta"><span class="tag t-done">2026-07-13</span><span class="tag t-ops">CRAWLER PLANE</span></div>
      </div>

      <div class="card">
        <h3>Design reskin — phases 1 &amp; 2 (complete)</h3>
        <p>From the Claude-Design handoff (Biblio design system): warm-paper palette (papel cálido + verde bosque + ocre) mapped onto the existing token names with new <code>faint</code>/<code>brand-soft</code>/<code>ocre*</code>/shadow tokens; Spectral / IBM Plex Sans / IBM Plex Mono self-hosted via @fontsource; <strong><code>Cover.tsx</code> procedural typographic jackets</strong> (hash → 10 palettes × 3 layouts) as the no-cover fallback everywhere. <strong>Phase 1</strong> (<code>ad78f4e</code>): nav/footer, home (hero + search card), browse (facets, filter chips, cover grid) and record detail (sticky cover + availability card). <strong>Phase 2</strong> (<code>d6a672a</code>): the remaining <strong>shelf, recommendations and account</strong> pages — so the whole app now carries the design system, and the recommendations page is styled ready to host the Chat &amp; Recommendations UI.</p>
        <div class="meta"><span class="tag t-done">2026-07-03</span><span class="tag t-done">ad78f4e · d6a672a</span></div>
      </div>

      <div class="card">
        <h3>Chat &amp; Recommendations — designed</h3>
        <p>Full design for closing the recommender's feedback loop: like/dislike buttons → <code>recommendation_feedback</code> + a <strong>weighted taste centroid</strong>; append-only impressions → a read-after-recommended rating; a <strong>catalogue-grounded chatbot</strong> (tool-calling over OpenRouter, retrieve-then-pick — the model can only recommend ids returned by <code>search_catalog</code>); and a distilled per-user taste profile blended into retrieval. Decisions locked: no fine-tuning, no local model on the NAS, chat history never fed raw. Phased P1–P4. Plan: <a href="chat-recommendations.html">Chat &amp; Recommendations</a>.</p>
        <div class="meta"><span class="tag t-done">2026-07-03</span><span class="tag t-done">P1 SHIPPED 2026-07-16 · P2 NEXT</span></div>
      </div>

      <div class="card">
        <h3>M7 pace fixes — HTTP-first fetch + crawl-hour recovery</h3>
        <p>Three fixes that took the backlist sweep from ~10k to ~30k tasks/day <strong>without touching <code>CRAWL_RATE</code></strong>: (1) <strong>HTTP-first record fetch</strong> with browser fallback — record pages aren't JS-rendered (verified live), so steady state is one plain GET per record (~1.1s vs 2.5–4.5s Camoufox renders); kill switch <code>SCRAPER_HTTP_FIRST=false</code>; also dissolved the «No TITN field» parse-failure cluster (TITN 68221–69024), which was a browser-rendering artifact. (2) <code>run-job.sh</code> lock-<em>wait</em> (bounded <code>flock -w</code>) instead of skip — overruns no longer forfeit whole crawl hours (~half of scheduled capacity was being lost). (3) <code>WORKER_MAX</code> 1000→2000. Plus a whole-catalog coverage panel (records vs TITN high-water mark) on the Grafana dashboard (2026-07-01). Crawler plane ≠ CD: landed via the manual NAS rebuild.</p>
        <div class="meta"><span class="tag t-done">2026-07-02</span><span class="tag t-ops">NAS REBUILD</span></div>
      </div>

      <div class="card">
        <h3>Library-aware availability badge</h3>
        <p>The «212 disp.» network-wide count replaced by <strong>«Disponible en tu biblioteca · +N cercanas»</strong> — optimistic, distance-anchored, resolved against the reader's followed branches with <strong>all distance math client-side</strong> (D11: location never leaves the device). Shared <code>AvailabilityBadge</code> + <code>useAvailability</code> hook wired into browse, search, recommendations and the record page. No schema migration. Full plan: <a href="library-aware-availability.html">Library-aware Availability</a>.</p>
        <div class="meta"><span class="tag t-done">2026-06-29</span></div>
      </div>

      <div class="card">
        <h3>L5 — Library picker at registration (optional)</h3>
        <p>Signup can pre-follow RBPA branches («Mis bibliotecas» at registration), <strong>optional / skippable</strong> — pick up front or set later on <code>/account</code>. <strong>No schema change</strong> (reuses <code>user_followed_branches</code>): optional <code>branch_codes</code> on <code>/api/auth/register</code>, validated up front (unknown → 422 before any account or verification mail) and written in the new user's transaction via an injectable <code>RegisterBranchFollows</code> port. Frontend: extracted a shared <code>BranchSelect</code> core (the <code>/account</code> picker now reuses it) plus a collapsible «Elige tus bibliotecas (opcional)» section at signup. Gate green (ruff·mypy, pytest 638, frontend lint/typecheck/vitest 78); deployed via CD.</p>
        <div class="meta"><span class="tag t-done">2026-06-26</span><span class="tag t-done">5bdb6d6</span></div>
      </div>

      <div class="card">
        <h3>Cold-start taste chips persisted</h3>
        <p>The §8.3.3 «detectamos que te gusta…» chips were returned only on a fresh recommendation and lost on a cache hit (kept migration-free at the time), so they flickered away on reload. Now persisted with the cached batch: migration <code>0021</code> adds a nullable <code>inferred_tastes text[]</code> on <code>recommendations</code>, denormalised onto each row of a batch (NULL for taste-centroid batches); a <code>CachedBatch(recommendations, inferred_tastes)</code> carries them through the repo, and a cold-start cache hit re-surfaces the stored chips with no second LLM call. Gate green on the Mac (ruff·mypy clean, 626 passed, 82.2% cov; +use-case cache-hit test + integration round-trip). <strong>Deploy:</strong> commit/push auto-deploys backend + migration <code>0021</code>; no NAS crawler rebuild.</p>
        <div class="meta"><span class="tag t-done">2026-06-25</span><span class="tag t-done">2315c95</span></div>
      </div>

      <div class="card">
        <h3>Audience / form surfaced end-to-end</h3>
        <p>The §5.5 scope data (público + literary-form) was filterable (browse facets + the search «incluir infantil…» toggle) but barely visible at the row level. Now: <strong>browse cards</strong> flag out-of-default-scope rows (infantil / juvenil / no ficción) with público+forma badges so they're distinguishable in the whole-mirror navigator; the <strong>record page</strong> público/forma badges deep-link into the matching <code>/browse</code> facet; and <strong>flagged search hits</strong> expose público/forma as cross-link chips in the «Explorar» footer (building on the cross-link helper). Frontend-only, gate green (74/74 vitest, +1 regression test on the record-page facet links). <strong>Deploy:</strong> commit/push auto-deploys; no Alembic, no crawler rebuild.</p>
        <div class="meta"><span class="tag t-done">2026-06-25</span><span class="tag t-done">4eccaea</span></div>
      </div>

      <div class="card">
        <h3>Search ⇄ browse cross-links</h3>
        <p>The navigator's missing connective tissue. A shared <code>@/lib/browse</code> is now the single source of truth for <code>/browse</code> filter state ↔ URL (<code>parseBrowseFilters</code> · <code>browseSearchParams</code> · <code>browseHref</code>). <strong>Deep links:</strong> <code>/browse</code> seeds its filters from the query string and mirrors them back via <code>history.replaceState</code>, so a filtered view is shareable and back/forward-friendly. <strong>Cross-links:</strong> author/genre chips on search results (<code>ResultRow</code> restructured from one big anchor into a card so the chip links don't nest) and on the record page deep-link into a pre-filtered <code>/browse</code>. <strong>Loop closed both ways:</strong> a search box on <code>/browse</code> hands off to full-text search via <code>/?q=</code>, and <code>SearchBox</code> reads <code>?q=</code> on mount (in an effect, to avoid a hydration mismatch on the <code>client:load</code> island). Frontend-only; gate green (format · lint · typecheck · 74/74 vitest incl. 8 new). <strong>Deploy:</strong> commit/push auto-deploys; no Alembic, no crawler rebuild.</p>
        <div class="meta"><span class="tag t-done">2026-06-25</span><span class="tag t-done">79eac77</span></div>
      </div>

      <div class="card">
        <h3>LLM query rewriting + cold-start classification</h3>
        <p>The two remaining OpenRouter jobs from §8.3, each behind a port with an OpenRouter adapter + Null fallback (selected on <code>OPENROUTER_API_KEY</code>), strictly best-effort. <strong>Query rewriting:</strong> <code>rewrite=true</code> (default) on <code>GET /catalog/search</code> turns natural language into structured intent — a cheap <code>should_rewrite</code> heuristic gates the LLM call (short keyword queries never pay), structured intent (author / year / orden) runs as a faceted <code>/browse</code>, a zero-result rewrite falls back to the literal search, and the response echoes the applied intent so the UI shows a revertible «buscar literalmente» chip (the Google pattern — no opt-in toggle). <strong>Cold-start:</strong> when a new user has no catalogue-matched books yet, the LLM reads the raw imported titles into a taste descriptor, embedded (BGE-M3) + KNN-retrieved; the response is flagged <code>cold_start</code> with «detectamos que te gusta…» chips and a note it sharpens as the shelf matches — empty shelf / LLM-down degrades to the prior <code>empty_profile</code>. No schema change (cold-start reuses the recommendation cache under a raw-shelf key). Tests: rewriter + classifier adapters, the rewrite-aware use case, cold-start branching, and HTTP. <strong>Deploy:</strong> commit/push auto-deploys backend + frontend; no Alembic, no NAS crawler rebuild.</p>
        <div class="meta"><span class="tag t-done">2026-06-23</span></div>
      </div>

      <div class="card">
        <h3>Demand-driven fetcher — unmatched shelf books</h3>
        <p>The user-shelf sibling of canon C3: resolve still-unmatched Goodreads/StoryGraph shelf entries against the live OPAC and ingest the ones the RBPA actually holds. <strong>S0</strong> — resolve bookkeeping on <code>shelf_entries</code> (<code>resolve_status</code> · <code>resolve_attempts</code> · <code>last_resolved_at</code> + partial index, migration <code>0020</code>). <strong>S1</strong> — <code>RematchShelf</code> + <code>bibliohack shelf rematch</code> (DB-only): links unmatched entries the worker has since ingested, closing the «re-matches for free as the catalogue grows» gap that previously only fired on re-import. <strong>S2</strong> — <code>ResolveUnmatchedShelf</code> + <code>shelf resolve</code> (on-OPAC): deduped across users by ISBN→title+author, 30-day re-try cooldown, seeds held TITNs into the existing worker; never invents a phantom record. <strong>S3</strong> — crawl-plane <code>shelf_resolve</code> job (rematch→resolve under the shared OPAC lock, <code>40 */6</code>, bounded by <code>SHELF_RESOLVE_MAX</code>). <strong>S4</strong> — Grafana «shelf coverage» row. Gate green: 595 passed · mypy clean · 81.9% coverage. <strong>Fully deployed 2026-06-24</strong> (<code>140f3d6</code>): backend + migration <code>0020</code> via CD, manual NAS crawler rebuild landed the <code>shelf_resolve</code> job (<code>40 */6</code>, <code>SHELF_RESOLVE_MAX=100</code>) with supercronic reloading the new schedule cleanly, and the Grafana shelf-coverage row was synced into the monitoring-stack provisioning dir (separate from CD). Full plan: <a href="demand-driven-shelf-fetcher.html">Demand-driven fetcher</a>.</p>
        <div class="meta"><span class="tag t-done">2026-06-24</span><span class="tag t-done">140f3d6</span></div>
      </div>

      <div class="card">
        <h3>OPENROUTER_API_KEY set on the NAS</h3>
        <p>Key added to the prod <code>.env</code> at <code>/volume1/docker/bibliohack/.env</code> and the <code>api</code> container force-recreated to pick it up — recommendation rationales now populate (empty key shipped them blank by design). Unblocks the LLM query-rewriting + cold-start work. Manual NAS step (CD never touches <code>.env</code>).</p>
        <div class="meta"><span class="tag t-done">2026-06-22</span><span class="tag t-ops">OPS</span></div>
      </div>

      <div class="card">
        <h3>Libraries milestone (L0–L4)</h3>
        <p>Follow real RBPA branches by proximity, then scope browse/search/recs to «mis bibliotecas → mi provincia → todo». <strong>L0:</strong> branch geo/contact schema + backfill, then a Nominatim geocode CLI (<code>holdings enrich-branches</code>, resumable per-batch commits + dedication-name cleaning) — <strong>571/573 branches geocoded</strong>. <strong>L1:</strong> <code>user_followed_branches</code> table + <code>/api/branches</code> (public) and <code>/api/me/branches</code> (get/put). <strong>L2:</strong> the «Mis bibliotecas» picker on <code>/account</code> — geolocation proximity sort (client-side only, never sent), type-ahead fallback. <strong>L3:</strong> a <code>library_scope</code> filter on <code>/catalog/browse</code> + search, a hard pre-filter on records held in followed branches ordered by relevance, wired through keyword/semantic/hybrid. <strong>L4:</strong> library-aware recommendations — borrowable-nearby titles get a capped boost in the taste-centroid ranking, plus a «solo en mis bibliotecas» toggle. Full plan: <a href="relevance-and-libraries.html">Relevance &amp; Libraries</a>.</p>
        <div class="meta"><span class="tag t-done">2026-06-22</span><span class="tag t-done">f40f884…</span></div>
      </div>

      <div class="card">
        <h3>Browse default → relevance sort («Destacados»)</h3>
        <p><code>/browse</code> was hardcoded to «Más recientes» (pub_year desc) in the frontend, so the relevance score — and the canon boost on top of it — never showed: freshly-added 2026 novedades with score 0 floated to the top. Added a «Destacados» (relevance) sort, made it the default, aligned the type unions. Now the boosted classics lead the page; «Más recientes» / «Título» stay as options. The 2026-at-top puzzle was this sort, <em>not</em> a pub_year import bug — canon titles carry their real years (Pilares 1994, Doctor Zhivago 1984).</p>
        <div class="meta"><span class="tag t-done">2026-06-22</span><span class="tag t-done">7c0d5c0</span></div>
      </div>

      <div class="card">
        <h3>Canon import — classics from open sources (C0–C4 + scheduling)</h3>
        <p>A back-catalogue path that doesn't wait on the MARC dump: Wikidata/award seed (<code>canon_seed</code>, CC0) → ISBN-13/title+author matcher → positive-only <code>canon</code> relevance boost (folded into the nightly recompute) → polite OPAC <code>resolve</code> that seeds held classics into the existing worker → Open Library ratings + curated award fallback. As of 2026-06-21 the pipeline is <strong>scheduled and live on the crawl plane</strong> (<code>canon_seed</code> monthly, <code>canon_resolve</code> 4-hourly) and bootstrapped in prod: ~1,210 seed works, 28 matched to holdings (~5.7%, all title+author). Follow-ups also closed 2026-06-21 (<code>56a77b7</code>): <strong>WDQS keyset pagination</strong> (seek by last work IRI, no more deep-<code>OFFSET</code> 504s capping the seed at ~500), the <strong>OL rating count wired into the canon boost</strong>, and a <strong>canon coverage row on the Grafana dashboard</strong> (seed size · % matched · % held · acquire-status · ratings). <strong>Live on <code>/browse</code>:</strong> after enrich-ratings + a full recompute, 82 matched classics now lead the catalogue at the top percentile (Los pilares de la tierra, Ensayo sobre la ceguera, Doctor Zhivago, Por quién doblan las campanas…) instead of just recent novedades. Full plan: <a href="canon-import.html">Canon Import</a>.</p>
        <div class="meta"><span class="tag t-done">2026-06-21</span><span class="tag t-done">255e491…56a77b7</span></div>
      </div>

      <div class="card">
        <h3>Future-year pub_year fix</h3>
        <p>Browse was floating 2033/2029/2028 rows to the top (sorts by <code>pub_year DESC</code>). Capped the parser's plausibility band at the current year + 1 (was 2100), unified the ceiling into one shared helper, cleaned the existing bad rows in prod, and shipped end-to-end. New records can no longer store implausible future years.</p>
        <div class="meta"><span class="tag t-done">2026-06-21</span><span class="tag t-done">057bc70…1caf751</span></div>
      </div>

      <div class="card">
        <h3>Relevance milestone — Phase R (R0–R3)</h3>
        <p>Stored <code>relevance_score</code> ∈ [0,1] = demand (from the availability time-series) + holdings breadth + recency + display completeness, corpus-normalised (p95) with cold-start neutral demand and thin-history trend shrinkage. Recomputed nightly on the crawl plane (<code>catalog relevance recompute</code>, 04:00); now the default <code>/browse</code> sort and a filter-and-tiebreak in keyword/semantic/hybrid search. Live in prod: 43,412 records scored. External canon boost deferred to the back-catalogue.</p>
        <div class="meta"><span class="tag t-done">2026-06-16</span><span class="tag t-done">3aff42d…7f6e693</span></div>
      </div>

      <div class="card">
        <h3>Crawl throughput — pooled browser session</h3>
        <p>One <code>AsyncStealthySession</code> (<code>max_pages=1</code>) now spans each discover/worker/refresh run instead of launching a browser per record — the launch, not the request, was the real cap under the 1 req/s budget. Politeness unchanged (single page, serial, throttle still gates every fetch). Crawler container rebuilt on the NAS to pick it up.</p>
        <div class="meta"><span class="tag t-done">2026-06-13</span><span class="tag t-done">dbe7486</span></div>
      </div>

      <div class="card">
        <h3>Catalog navigator — Tier A+B</h3>
        <p><code>/browse</code> faceted explorer (author · genre · idioma · año · disponibilidad) + <code>GET /catalog/browse</code> with self-excluding facet counts + <code>/catalog/authors</code>; CDU-derived <code>genre</code> column, backfilled (migration 0013).</p>
        <div class="meta"><span class="tag t-done">2026-06-12</span><span class="tag t-done">24d2b7e</span></div>
      </div>

      <div class="card">
        <h3>Shelf re-import UX</h3>
        <p>Uploader collapses to a discreet «Re-importar» link once a shelf exists; re-imports upsert in place (pendiente → leyendo → leído), never duplicate — now pinned by an integration test.</p>
        <div class="meta"><span class="tag t-done">2026-06-11</span><span class="tag t-done">d51248b</span></div>
      </div>

      <div class="card">
        <h3>Hybrid search (RRF)</h3>
        <p><code>?mode=hybrid</code> fuses FTS + BGE-M3 KNN (k=60, 50-candidate pools); degrades to keyword on embedder failure; three-way toggle in the UI.</p>
        <div class="meta"><span class="tag t-done">2026-06-11</span><span class="tag t-done">95122e4</span></div>
      </div>

      <div class="card">
        <h3>Post-identity follow-ups batch</h3>
        <p>Junta CC-BY attribution (footer/README/export) · schemathesis contract suite · otel-redis · rate limits on verify/reset · README refresh.</p>
        <div class="meta"><span class="tag t-done">2026-06-11</span><span class="tag t-done">1fc2c11</span></div>
      </div>

      <div class="card">
        <h3>Identity milestone — Phases 0–5</h3>
        <p>Public registration (Argon2id, Redis sessions, Turnstile, Mailgun EU), per-user shelves, Dramatiq background imports, frontend auth + legal pages, user-scoped recommender, GDPR export/deletion + isolation suite.</p>
        <div class="meta"><span class="tag t-done">2026-06-10</span><span class="tag t-done">7992892…5ce696c</span></div>
      </div>

      <div class="card">
        <h3>Project summary docs (this site)</h3>
        <p>Overview + architecture + identity + pending/ops pages; navigator requirement recorded; this board.</p>
        <div class="meta"><span class="tag t-done">2026-06-10</span><span class="tag t-done">057af23</span></div>
      </div>

      <div class="card">
        <h3>José's shelf re-imported</h3>
        <p>The post-truncation re-import is done; shelf lives under his account.</p>
        <div class="meta"><span class="tag t-ops">OPS</span><span class="tag t-done">2026-06-11</span></div>
      </div>

      <div class="card">
        <h3>privacy@josearcos.me delivers</h3>
        <p>Verified end-to-end 2026-06-13: it had <em>no</em> Cloudflare Email Routing rule (mail hard-bounced <code>550</code>). Added <code>privacy@ → hello@josearcos.me</code>, cleared the Mailgun bounce-suppression the failed test had created, and confirmed delivery (<code>250 OK</code>). The legal-page privacy contact now reaches a mailbox.</p>
        <div class="meta"><span class="tag t-ops">OPS</span><span class="tag t-done">2026-06-13</span></div>
      </div>

      <details class="archive">
        <summary>Earlier milestones (M0 → M6.5) — all shipped</summary>
        <div class="card"><h3>M6.5 CI/CD auto-deploy</h3><p>Green push to <code>main</code> → NAS; red never deploys.</p></div>
        <div class="card"><h3>M5 Recommender v1</h3><p>Shipped as identity Phase 4 — per-user taste centroid + pgvector KNN, OpenRouter rationales.</p><div class="meta"><span class="tag t-done">2026-06-10</span></div></div>
        <div class="card"><h3>M4 Goodreads import</h3><p>CSV importer, ISBN-13 + trigram matching, shelf UI.</p><div class="meta"><span class="tag t-done">2026-06-08</span></div></div>
        <div class="card"><h3>M3 Semantic search</h3><p>BGE-M3 via HF Inference API, pgvector HNSW, similar-records.</p><div class="meta"><span class="tag t-done">2026-06-08</span></div></div>
        <div class="card"><h3>APM / OpenTelemetry</h3><p>FastAPI + asyncpg (+ Redis since 2026-06-11) → Tempo + SigNoz.</p><div class="meta"><span class="tag t-done">2026-06-04</span></div></div>
        <div class="card"><h3>Autonomous crawler</h3><p>On-NAS supercronic container; cursor-resumable discover/worker/refresh.</p><div class="meta"><span class="tag t-done">2026-06-03</span></div></div>
        <div class="card"><h3>M6 Public deploy</h3><p>NAS + Cloudflare Tunnel, same-origin routing, backups.</p><div class="meta"><span class="tag t-done">2026-05-30</span></div></div>
        <div class="card"><h3>M0–M2.5 Foundations → covers</h3><p>Scaffold + CI · catalogue ingest + FTS + literary scoping · availability time-series · covers pipeline.</p></div>
      </details>
    </section>

    <!-- ── IN PROGRESS ───────────────────────────────────── -->
    <section class="col wip">
      <h2>In progress <span class="n">3</span></h2>

      <div class="card">
        <h3>Catalogue crawl (autonomous)</h3>
        <p>Coverage is complete since 2026-09-21; since 2026-12-31 the plane runs at a maintenance pace: novedades (<code>@fepu&gt;=2024</code>) and refresh daily, a weekly backlist top-up that re-probes the TITN mark, and canon (weekly) / shelf (daily) resolve under the shared crawl lock. <strong>Back since the 2026-11-26 rebuild</strong> after the 57-day outage (see Done): the 73,153 requeued tasks drain through the hourly worker (<code>WORKER_MAX=2000</code>, ~1.5 days). As of 11-26: <strong>1,705,082 records</strong>. Live progress: <a href="https://grafana.josearcos.me/d/bibliohack-crawl">Grafana → biblioHack crawl &amp; enrichment</a>.</p>
        <div class="meta"><span class="tag t-wip">CONTINUOUS</span></div>
      </div>

      <div class="card">
        <h3>Embedding backfill (OpenRouter, most relevant first)</h3>
        <p>Frozen from 09-30 to 11-26 (the outage, then Hugging Face's 402); running again since 2026-11-26 12:45 UTC on OpenRouter's BGE-M3, ~$1 for the whole backlog. <strong>180,025 of 1,705,100 embedded (10.6%)</strong> after the first run. Measured: Postgres is the bottleneck, not the API — a 64-record batch spends 8–18 s writing (HNSW insert + the record row's indexes) against 1–2 s in the call, ~3.4 records/s. The first 10,000-record run was cut by the 30-min budget at ~6,000, so it now runs <strong>6,000 per 3-hourly run under a 45-min cap</strong> ≈ 48k/day, about a month for the ~1.5M backlog. <strong>Slowed to 500 a day on 2026-12-31</strong> at 900,329 embedded (52%): the most relevant half is done, and a bigger HNSW index would no longer fit in <code>shared_buffers</code> with the rest of the hot set. A faster path exists (bulk-load with the HNSW index dropped, then rebuild it) but takes semantic search and «más como este» offline while it rebuilds — a decision for later.</p>
        <div class="meta"><span class="tag t-wip">CONTINUOUS · WATCH</span></div>
      </div>

      <div class="card">
        <h3>Genre coverage (self-healing)</h3>
        <p><strong>38.8% genre-known</strong> as of 2026-11-26 — new records arrive classified and coverage climbs as refreshes re-scrape. <strong>Gotcha:</strong> the crawler container doesn't ride CD — it needs a manual <code>--build</code> for code changes. Watch «% known by ingest day» on the dashboard.</p>
        <div class="meta"><span class="tag t-wip">CONTINUOUS</span></div>
      </div>
    </section>

    <!-- ── TO DO ─────────────────────────────────────────── -->
    <section class="col todo">
      <h2>To do <span class="n">14</span></h2>
      <!-- count = all cards in this column (6 next-up + 3 demand-gated + won't-do/roadmap/parked) -->


      <div class="divider">Next up — re-prioritised 2026-11-26. The catalogue is complete and the crawl plane now alerts on itself (2026-11-26), so what's left is the front door's latency, a NAS IP that can move, failures that never retry — then the product: Chat &amp; Recommendations P2 → P3.</div>


      <div class="card">
        <h3>2 · DHCP reservation for the NAS</h3>
        <p>The 08-26 deploy fell over because DHCP moved the NAS from <code>.130</code> to <code>.131</code>. The IP now comes from <code>${NAS_BIND_IP}</code>, but while the router can move it again, the next deploy can fall the same way. A reservation on the router fixes it for good.</p>
        <div class="meta"><span class="tag t-ops">OPS · JOSÉ · 5 MIN</span></div>
      </div>

      <div class="card">
        <h3>3 · Retry transient failures automatically</h3>
        <p>Found 2026-11-26: <code>ScrapeOneTask</code> schedules <code>next_retry_at</code> with an exponential backoff for transient errors, but the worker only claims <code>discovered</code> rows, so that backoff is dead code and every OPAC wobble becomes a permanent failure. Either claim due <code>failed</code> rows that carry a retry time (with an attempt cap) or run <code>requeue-failed --error-prefix "OPAC unavailable"</code> on a schedule.</p>
        <div class="meta"><span class="tag t-todo">SMALL · CRAWLER PLANE</span></div>
      </div>

      <div class="card">
        <h3>4 · Chat &amp; Recommendations P2 → P3 → P4</h3>
        <p>Impressions + the read-after-recommended rating (P2), the «La Bibliotecaria» chatbot MVP over <code>search_catalog</code> (P3), and the distilled taste profile (P4). Best started once the embedding backfill is well along: recommendations and the chat's retrieval both lean on vector coverage. Plan: <a href="chat-recommendations.html">Chat &amp; Recommendations</a>.</p>
        <div class="meta"><span class="tag t-todo">LARGE · PRODUCT</span></div>
      </div>

      <div class="card">
        <h3>5 · Canon OL-ratings collection</h3>
        <p>Still only <strong>3</strong> Open Library ratings in prod across every check since June — the enrich-ratings step barely produces signal, so the rating term of the canon boost is idle. Investigate the collector before touching boost weights.</p>
        <div class="meta"><span class="tag t-todo">SMALL · ENRICHMENT</span></div>
      </div>

      <div class="card">
        <h3>6 · Before opening to users: halfvec HNSW + a bigger cache</h3>
        <p>Follow-up of <code>d32753f</code>, measured with real traffic on 2026-10-26 (59 calls in 66 h): «más como este» median 1.7 s, p95 3.9 s, none over 5 s — the cold read of a 1.3 GB index against 128 MB of <code>shared_buffers</code>. Not worth 1.5 GB of NAS RAM at today's traffic. When the app opens to people: move the index to half precision (<code>halfvec</code>, ~650 MB) and raise the cache to ~1 GB, ideally after retiring SigNoz (~1.9 GB). <strong>Update 2026-12-12:</strong> the cache half is done. The index had grown to 4.8 GB, and after migration <code>0026</code>'s backfill new semantic searches took 5–50 s. Postgres now runs with <code>shared_buffers</code> 2 GB and <code>pg_prewarm.autoprewarm</code>, and every deploy reads the hot relations back into the OS cache (<code>bibliohack ops prewarm</code>): the index, plus <code>copy_latest_status</code> and its key. That table is probed once per copy on every result page, and cold it cost 3.3 ms per probe (1.7 s of one search). <strong>Measured 2026-12-13 after that:</strong> repeated semantic queries 0.6 s; new ones 2–12 s. Their plans show ~23k pages per KNN, about half outside <code>shared_buffers</code>: with 1024 floats there is one vector per 8 KB page. <strong>In progress, José's call 2026-12-13: <code>halfvec</code>.</strong> Only 38% of the catalogue is embedded, so the float index heads for ~12 GB; half precision halves it. It is an expression index (<code>embedding::halfvec(1024)</code>), so the table isn't rewritten under the embedding backfill. Phase 1, migration <code>0028</code>: build it CONCURRENTLY in the online phase. Built on 2026-12-13 in 3 h 20 min (648k vectors, 1.6 GB against 4.8 GB). Phase 2, migration <code>0029</code>: the four KNN queries (search, «más como este», two in recommendations) measure distance through <code>cosine_distance_to</code>, which uses the half index; the float index goes, and the half one is what gets prewarmed. <strong>Measured 2026-12-13 after phase 2:</strong> «más como este» 0.05 s; semantic search still 5-12 s. Two causes. (1) The KNN cold: an SMB copy to the NAS had the disk array at ~90% and pushed the index out of the OS cache, so each new query read ~4,000 blocks from the HDDs. (2) The LLM query rewrite (free <code>openrouter/auto:free</code>), 0.7-7 s per long query, uncached. José's call: <code>shared_buffers</code> 4 GB with the hot set loaded into it on deploy (<code>pg_prewarm(rel, 'buffer')</code>); the rewrite gets a 1.5 s budget (past it, the literal query runs) and a per-process cache. <strong>Measured after <code>cb634eb</code>:</strong> the whole hot set in <code>shared_buffers</code>; KNN 0.15-0.4 s, keyword 0.1-0.8 s, browse 0.1-0.25 s warm. New semantic searches 2.5-4.4 s: the free model never answered within 1.5 s (3-32 s on 8 of 8 queries), so every long query paid the full budget for nothing. José's call: a fast paid model for the rewrite alone (<code>QUERY_REWRITE_MODEL</code>, Claude Haiku 5.5: median 0.9 s against 1.4-6.6 s for four other cheap models, and the best rewrites). The background jobs stay on the free model. Embedding the original query in parallel with the rewrite was tried and dropped: its results are clearly worse (0/20 overlap for «algo parecido a cien años de soledad»). <strong>Measured after <code>6257950</code>:</strong> new semantic searches a median 2.4 s (2 of 10 under 2 s), repeated 0.9 s. Rewrite 0.6-1.5 s, embedding 0.55-1.3 s and KNN plus page 0.3-0.7 s, all in a row. José's call: in semantic mode only a query that asks for an author, a date, an order or «something like X» goes to the LLM (<code>asks_for_structure</code>); a descriptive one is embedded as it stands. The API also builds the facet cubes at startup (<code>WARM_FACET_CUBES_ON_STARTUP</code>), so the first «solo disponibles» after a deploy no longer waits 20-38 s. <strong>Measured after <code>91c9ef8</code>, from outside:</strong> browse and «solo disponibles» 0.3 s on the first hit after the deploy. New semantic searches are still 1.6-4.4 s (median ~2.4 s, 2 of 12 under 2 s) with no LLM call, and the same query repeated swings from 0.8 to 3 s. What is left is the embedding call and the KNN, still to be split apart. To do that from anywhere, <code>/catalog/search</code> now answers with a <code>Server-Timing</code> header (<code>prep</code>, <code>rewrite</code>, <code>embed</code>, <code>db</code>, <code>total</code>, in ms).</p>
        <div class="meta"><span class="tag t-todo">MEDIUM · BEFORE LAUNCH</span></div>
      </div>

      <div class="divider">Demand-gated — let real usage pull these forward</div>

      <div class="card">
        <h3>StoryGraph CSV importer</h3>
        <p>Second <code>Importer</code> adapter; CSV shape close to Goodreads. Wait for a real user asking, or do it as the second-source proof — small but demand-gated. <em>Note: the demand-driven fetcher already covers StoryGraph entries for free once they exist (it resolves from stored title/author/ISBN, nothing Goodreads-specific).</em></p>
        <div class="meta"><span class="tag t-todo">SMALL · DEMAND-GATED</span></div>
      </div>

      <div class="card">
        <h3>OTel on the crawl/worker plane</h3>
        <p>When <code>scrape_tasks</code>/<code>import_jobs</code> status rows stop being enough; <code>scrape_log</code> remains unwired. Internal observability — defer until the status rows actually fall short. <em>(Complements the detection-layer alerting above: alerts tell you the plane went silent; per-job traces tell you why.)</em></p>
        <div class="meta"><span class="tag t-todo">MEDIUM</span></div>
      </div>

      <div class="card">
        <h3>Edge rate limiting (Cloudflare WAF)</h3>
        <p>App-level limits shipped in Phase 5; add edge rules if abuse actually appears. Reactive — only worth doing once abuse shows up.</p>
        <div class="meta"><span class="tag t-todo">IF NEEDED</span></div>
      </div>

      <div class="divider">Won't do (reviewed 2026-06-22)</div>

      <div class="card">
        <h3>LibraryThing / OCLC ubiquity (optional)</h3>
        <p>A "held by N libraries" worldcat-style signal to deepen canon notability. <strong>Won't do for now (reviewed 2026-06-22):</strong> it's a third ubiquity proxy redundant with signals already in the blend — the canon term already carries Wikipedia-sitelink notability (sub-weight 0.30) and OL rating popularity (0.20), all inside a capped <code>CANON_MAX_BOOST = 0.15</code>. It fires only on <code>is_canon</code> matches (~28 of ~37k records, ≈0.08%) and the corpus is <code>pub_year ≥ 2023</code>, so the boost barely has a population to act on until the back-catalogue import lands (2–4 mo effort). Cost is lopsided: Wikidata + OL are CC0/free, whereas OCLC WorldCat Search API v1 shut off in 2025 and v2 needs an institutional Cataloging + FirstSearch/Discovery subscription biblioHack doesn't have. <strong>Revisit</strong> only after back-catalogue grows matched classics into the thousands <em>and</em> telemetry shows notability + OL can't separate them — and even then prefer LibraryThing (accessible) over OCLC (paywalled).</p>
        <div class="meta"><span class="tag t-todo">WON'T DO · revisit post-back-catalogue</span></div>
      </div>

      <div class="divider">Roadmap (bigger bets)</div>

      <div class="card">
        <h3>Navigator Tier C — author country</h3>
        <p>True nationality facet needs BNE/Wikidata authority enrichment; deferred until the mirror justifies it.</p>
        <div class="meta"><span class="tag t-todo">DEFERRED</span></div>
      </div>

      <div class="card">
        <h3>M8 — Mobile app</h3>
        <p>React Native/Expo over the same API. Parked behind M7.</p>
        <div class="meta"><span class="tag t-todo">PARKED</span></div>
      </div>

      <div class="divider">Parked — needs a human / external party</div>

      <div class="card">
        <h3>Decide: should the repo go private?</h3>
        <p>On 2026-10-13 Fever's security team flagged José's work email in this public repo (a test fixture). It is out of the code (<code>cb2fca2</code>) but still in the history and as the author of older commits. Whether <code>jarcos/biblioHack</code> goes private is José's call; making it private would not change CI/CD.</p>
        <div class="meta"><span class="tag t-ops">OPS · JOSÉ</span></div>
      </div>

      <div class="card">
        <h3>MARC-dump request to the Junta (RBPA) — parked</h3>
        <p>Email the RBPA coordinator for a periodic MARC-XML dump (Madrid precedent, CC-BY). One «sí» obsoletes ~90% of the crawl — bibliographic data arrives in bulk; only holdings/availability still need probing. Highest long-term leverage (it attacks the binding constraint behind canon/relevance: the corpus being a thin <code>pub_year ≥ 2023</code> slice) but it's <strong>not something we can ship ourselves</strong> — it depends on an external party and José sending the email. <strong>Parked at the bottom 2026-06-25</strong> to focus on what's in our control, and worth much less since the crawl finished (2026-09-21): bibliographic coverage is complete, so a dump would now mostly add richer fields and save refresh traffic. Draft stays ready at <code>docs/outreach/marc-dump-request.md</code>.</p>
        <div class="meta"><span class="tag t-ops">OPS</span><span class="tag t-todo">PARKED · EXTERNAL DEP</span></div>
      </div>
    </section>
  </div>
