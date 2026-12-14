# Archive publishing protection (review proposal)

The production Pages repository is `acestarkzip/acestarkzip.github.io`, branch `main`.
The exporter repository is `acestarkzip/notion-to-github`, branch `master`.

## Default: OFF

Keep both existing Actions workflows disabled. Even if accidentally enabled,
the production job is skipped unless the exporter repository Actions variable
`NOTION_PRODUCTION_PUBLISH` is exactly `true`. Leave it unset (or false).
The legacy manual workflow has an independent `NOTION_LEGACY_MANUAL_SYNC`
switch; leave it unset. Do not run either workflow to test this proposal.

## Fail-closed production check

The final candidate is compared with the fetched production `origin/main` after
rebase and before the existing non-force push. Existing tracked article sources,
static pages, images, translation files and application/UI files may not be
modified or deleted. New files are restricted to content directories. Published
index IDs, metadata, source paths, existing SEO slug mappings and sitemap URLs
must survive. Index, slug map, sitemap, and RSS are the only mutable tracked
aggregate paths. A malformed or missing index, map or sitemap fails closed.

This is deliberately strict: even legitimate existing article edits, automated
related-post updates, homepage/archive landing changes, URL migrations or reviewed
privacy-related removals need separate review rather than automatic production
publication. Do not restore intentionally removed private assets. Use an explicit,
reviewed website PR for such changes, never bypass the guard just to make a run pass.
The guard does not validate all contents of newly added files or RSS.
A collision or normal generator rewrite may block an otherwise valid new article.
Before authorizing automatic publishing, redesign the exporter to preserve
reviewed output and test a full candidate in an isolated non-production checkout.

## Verification

`python -m unittest discover -s tests -p test_archive_publish_guard.py -v`

The tests use disposable local Git repositories and synthetic article fixtures.
They do not access Notion, production Pages, credentials, or deploy keys.

For recovery/review, compare production `main` against its recorded pre-run
commit SHA. Do not force-push or roll back unrelated concurrent website changes.
