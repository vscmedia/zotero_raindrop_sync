# zotero-raindrop-sync

Personal tooling for synchronising URL-based sources between Zotero and Raindrop.io.

The sync side of the repo is designed around a shared comparison plan:

- `sync/scripts/query_zotero.py` fetches and normalises Zotero items
- `sync/scripts/query_raindrop.py` fetches and normalises Raindrop items
- `sync/scripts/sync_plan.py` contains the shared comparison and routing logic
- `sync/scripts/dry_run_sync.py` prints the plan without writing anything
- `sync/scripts/sync.py --apply` executes the same plan for real

## Repository layout

- `sync/` - bookmark/source sync scripts, config, and local output data
- `shared/` - reference TOML pattern files kept for possible future rule/config work

## Requirements

- Python 3.11+ recommended
- Raindrop API token
- Zotero API key and user ID

If your server, workstation, or background runner already has a suitable Python 3 environment, you can install the dependencies directly there.

If you want an isolated local environment, create a virtual environment and install the sync dependencies with:

```sh
python3 -m venv .venv
.venv/bin/pip install -r sync/requirements.txt
```

You can also install them without a virtual environment:

```sh
python3 -m pip install -r sync/requirements.txt
```

Copy `.env.example` to `.env` and fill in your own credentials. `.env` is intentionally ignored by Git.

The command examples below use `python3`. If you are using a virtual environment, replace `python3` with `.venv/bin/python`.

## Project config

Project routing lives in [`sync/config/sync_projects.toml`](sync/config/sync_projects.toml).

The file defines:

- the Zotero Sync Inbox collection key
- the Raindrop Sync Inbox collection ID
- project mappings from `proj_*` Raindrop tags to Zotero collection keys

## Control tags vs descriptive tags

The sync code treats tags in two families.

### Control tags

Tags beginning with `_` are operational markers. They are not copied as ordinary descriptive metadata between systems.

Current important control tags:

- `_zs` - promote a Raindrop item for Zotero sync
- `_fixurl` - mark an item whose URL matched a suspicious pattern and should be reviewed

The control-tag prefix defaults to `_`, and extra control tags can be added through `SYNC_CONTROL_TAGS` in `.env`.

### Project tags

Tags beginning with `proj_` are treated as project context.

They are different from underscore control tags:

- they remain copyable metadata
- on Raindrop, they also promote an item for Zotero sync
- on Zotero, collection membership can map back to a `proj_*` tag when copying to Raindrop

Project mappings are configured in `sync/config/sync_projects.toml`.

## Current sync rules

### Raindrop -> Zotero

A Raindrop item is eligible for Zotero if it has a normalisable URL fingerprint and at least one of these is true:

- it is in the `Academic Sources` collection
- it has the `_zs` tag
- it has one or more `proj_*` tags

Destination logic:

- if a matching `proj_*` tag maps to a Zotero collection in config, create the item there
- if it has a project tag but no configured Zotero collection, create it in Zotero `Sync Inbox`
- if it has no project routing, create it in Zotero `Sync Inbox`

When creating the Zotero item:

- copy descriptive tags
- add `_fixurl` if the URL matches a suspicious pattern
- if the Raindrop item has a four-digit numeric tag between `1700` and `current year + 20`, use that as the Zotero `date`

### Zotero -> Raindrop

A Zotero item is eligible for Raindrop only if it has a literal URL. Items with only DOI-derived comparison URLs do not get sent to Raindrop.

Destination logic:

- if the Zotero item has a DOI or ISBN, create it in Raindrop `Academic Sources`
- otherwise create it in Raindrop `Sync Inbox`

Project routing is additive, not a replacement for the general rule:

- if the Zotero item belongs to a configured project collection, the mapped `proj_*` tag is added on the Raindrop side
- project items without DOI/ISBN still go to Raindrop `Sync Inbox`
- project items with DOI/ISBN still go to Raindrop `Academic Sources`

Year tagging:

- first use the Zotero item `date` metadata if it contains a year
- otherwise look for a year pattern in the URL path such as `/2024/` or `/2024-06-18/`
- when found, add that year as a Raindrop tag

## URL review logic

Suspicious URL patterns live in [`sync/scripts/normalise.py`](sync/scripts/normalise.py).

If a URL matches one of those patterns, the plan proposes adding `_fixurl` and includes the warning reason in the dry-run or apply report.

Current examples include:

- Elsevier LinkingHub forwarding URLs
- `archive.is` snapshot URLs
- `archive.ph` snapshot URLs

## Running the scripts

Run a live dry run:

```sh
python3 sync/scripts/dry_run_sync.py > sync/data/dry-run-latest.json
```

Query each service separately:

```sh
python3 sync/scripts/query_zotero.py > sync/data/zotero.json
python3 sync/scripts/query_raindrop.py > sync/data/raindrop.json
```

Run a dry run from saved query data:

```sh
python3 sync/scripts/dry_run_sync.py --from-files > sync/data/dry-run-latest.json
```

Apply the sync for real:

```sh
python3 sync/scripts/sync.py --apply > sync/data/sync-apply-latest.json
```

## Notes

- `sync/scripts/old/` contains earlier iterations kept for reference.
- Local JSON outputs under `sync/data/` are ignored by Git.
- `shared/` is not currently required by the sync scripts.
