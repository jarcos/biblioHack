---
title: "biblioHack — Search and recommendations"
h1: "Search and recommendations"
tagline: "Browse, search modes, relevance, libraries, availability and the recommender"
---
## Scope

Every list answers two independent questions.

| Parameter | Values | Meaning |
| --- | --- | --- |
| `scope` | `literary` (default in search), `all` | Hide records known to be for children or youth, or non-fiction |
| `library_scope` | `mine`, `province`, `full` | Only records with an active copy in the reader's libraries, in their provinces, or anywhere |

Without a session, or without followed libraries, `library_scope` is always the
full catalogue.

## Browse

`GET /catalog/browse` filters by author, language, genre, audience, form, year and
availability, and sorts by relevance (default), newest or title.

The counts beside each filter come from a **facet cube**: how many records there
are for each combination of genre, language, audience and form. Each API process
keeps the cubes in memory and refreshes them in the background. They are also built
for «available» and for the reader's libraries. Filters by author or year count
live. In production the main cubes are built when the API starts, so the first
visit after a deploy doesn't wait.

## Search modes

| `mode` | How it works |
| --- | --- |
| `keyword` | Postgres full text in Spanish, ignoring accents, over title and authors |
| `semantic` | Embeds the query and pages through the 200 nearest records. `total` is 200 until the results run out |
| `hybrid` | Joins the top 50 of each with Reciprocal Rank Fusion (k = 60), then reads only the records of the page |

If the embedding provider fails, `semantic` and `hybrid` answer with keyword
results. Relevance only breaks ties: the query decides the order. So a semantic page
asks for its own neighbours and one more, which tells whether there is a next page; if
the last ones are tied, it asks for more until the tie is complete. Each neighbour costs
about two disk reads ([why](data-model.md#memory)), so later pages are slower. The walk
weighs 200 candidates (`hnsw.ef_search`), whatever the page.

**Query rewriting.** «Lo último de Irene Vallejo» is turned into a filter by author
sorted by date. Simple rules decide whether a query deserves the call to the LLM.
It has one second (`QUERY_REWRITE_BUDGET_SECONDS`) and its own fast paid model
(`QUERY_REWRITE_MODEL`); past that time, or if the result is empty, the literal
query is used. The literal query is embedded meanwhile, so waiting costs little.
The response says what was applied, and the web lets the reader undo it.

**Spending limit.** Search is public and some searches call a paid model. Each caller
has 60 of those every 5 minutes (`SEARCH_AI_PER_CALLER`) and the whole site 3,000 a day
(`SEARCH_AI_PER_DAY`), about $0.30. Past either, search answers by keyword; it never
fails. Queries are limited to 300 characters.

The `Server-Timing` header breaks each search down into `prep`, `rewrite`, `embed`,
`db` and `total`.

## Relevance

A score in [0,1] per record, recomputed every night from our own data.

| Component | Weight | From |
| --- | --- | --- |
| Demand | 0.45 | Share of time on loan, loans per week and whether they are rising, over 90 days |
| Holdings | 0.25 | How many copies and libraries have it |
| Recency | 0.20 | Publication year and when we first saw it |
| Completeness | 0.10 | Cover, summary, ISBN, subjects |

A record with no history gets a neutral demand, not zero. Counts are scaled against
the 95th percentile so that one best seller doesn't flatten the rest. A record
matched by the [canon](catalogue-ingest.md#canon-classics-worth-having) gains up to
0.15 on top. The formula is pure code in `catalog/domain/relevance.py`.

## Libraries and the availability badge

Readers follow libraries, ordered; the first is «your library». Almost every branch
has coordinates (571 of 573, geocoded with Nominatim).

The badge answers «can I borrow this near me?»:

| State | Text |
| --- | --- |
| In your library | **Disponible en tu biblioteca** (+N cercanas) |
| Only nearby | No en tu biblioteca · N cercanas |
| Only farther away | Disponible en la red |
| Location unknown | N disp., and a button to use the location |

- The API returns the libraries that have a copy; the **browser** works out which
  are near (25 km by default, 10 or 50). The reader's location never leaves the
  device.
- Counting is **optimistic**: a copy with no recent data counts as available, and
  the record page says so. Only loaned, reserved and unavailable copies are left
  out.
- The «solo disponibles» filter means «in your library» for those who have one, and
  «anywhere» for the rest.

## Recommendations

`GET /api/recommendations` needs a session.

1. **Taste**: a weighted average of the embeddings of up to 50 books from the shelf
   plus the feedback.

   | Signal | Weight | Also |
   | --- | --- | --- |
   | Book on the shelf | +1.0 | |
   | Like, «más como esto» | +0.7 | |
   | Dislike | −0.5 | The book is never shown again |
   | «No me interesa» | 0 | The book is never shown again |
   | «Ya lo he leído» | 0 | The book is never shown again. It is not added to the shelf |

2. **Candidates**: nearest works to that average, without the books on the shelf or
   dismissed, in any edition. Those available in followed libraries get a small boost (0.05), or are the
   only ones with `nearby=true`.
   Both ways walk the vector index, like semantic search, because reading every vector
   takes more than the API's limit of 30 s. With `nearby=true` the walk skips what the
   followed libraries don't hold, up to 400,000 records: about 1 s for most libraries and
   up to 5 s for the smallest. If it ends without filling the list, the few books they
   hold are ranked one by one.
   The catalogue has a record per edition and nothing that joins them, so two records are
   one work if they share the title and a surname (`catalog/domain/work.py`). Shelf books
   are compared by what the reader's export says, so those without a match in the
   catalogue are left out too. An author has two places at most. The nearest records are
   mostly by a few authors, so the search goes in rounds of 90 records, leaving out the
   authors with their places taken, until the list is full (up to 6 rounds).
3. **Books read under another title**: nothing in the catalogue says that «Fundación» is
   «Foundation». One call to an LLM compares the candidates with the shelf books of the
   same author, and takes off those already read. If it fails, they stay.
4. **Reasons**: an LLM writes why each one fits. If it fails, they go without text.

   Both calls use a cheap paid model (`RECOMMENDATION_RATIONALE_MODEL`), about $0.001 per
   new list.

The result is cached under a key made of the shelf, the libraries and the feedback,
so any change produces a new list.

**New readers.** If no book on the shelf is in the catalogue, the LLM describes the
reader's taste from the titles, that text is embedded, and the web shows what it
understood («detectamos que te gusta…»). With an empty shelf there are no
suggestions.

## Next: closing the loop

Designed in July 2026. The feedback buttons above were phase 1. The rest is not on
`main`; see [Status](../project/status.md).

| Phase | What it adds |
| --- | --- |
| P2 | Remember what was shown (`recommendation_impressions`), and ask «¿Qué te pareció?» when the reader finishes a suggested book. Ratings of 4–5 weigh +1.2; 1–2 weigh −0.6 |
| P3 | «La Bibliotecaria», a chat that searches the catalogue (`POST /api/chat`) |
| P4 | A taste profile distilled from the chat, as one more signal (+0.8), and lists that renew as the catalogue grows |

Rules already decided:

- The chat can only recommend records returned by its search tool, and the web draws
  the cards from their ids, never from the text. It cannot invent a book.
- No model is trained on the catalogue, and none runs on the NAS.
- Chat transcripts never feed the recommender; only the distilled profile does.
- Recommendations never depend on the chat being up.

Open: whether old feedback should lose weight, and letting readers see and edit
their profile.
