# Learn v1

This file explains the background knowledge behind the project so later versions can be extended without re-deriving the logic from scratch.

## Problem framing

The user goal is not only to list what is installed right now, but also to answer two broader questions:

1. what package ecosystems are in use on this machine
2. what changed between one inventory point and the next

That means the project needs two layers:

- a collector layer that inventories the current state
- a snapshot layer that stores results over time and computes diffs

The export layer now has three audience types:

- JSON for machine-readable archival data
- TXT for direct human reading
- CSV for spreadsheet analysis

Each run now gets its own timestamped export directory so related files do not get visually mixed together in one flat folder.

## Why Python was chosen

Python is a better fit than shell for v1 because it can:

- call many command-line tools consistently
- parse JSON where available
- normalize heterogeneous results into one schema
- write machine-readable snapshots
- compare current and previous snapshots cleanly
- emit multiple output formats from one normalized schema

Shell would be faster to sketch, but it becomes brittle once diffing, structured output, and per-manager parsing are added.

## Package-manager realities

There is no single universal package database on macOS for all developer tools.

Each ecosystem stores different kinds of metadata:

- Homebrew has structured metadata and predictable install roots
- npm and pnpm expose global package trees
- pip exposes package lists but package-path discovery is more variable
- Cargo exposes installed crates and binary names
- RubyGems exposes gem names and gem install roots
- Go often exposes binaries rather than a package receipt history
- `mas` exposes installed App Store apps but not necessarily local bundle paths in a simple form

Because of that, v1 standardizes on a common package record and fills what it can.

## Why zero-count managers are included

The script intentionally records managers even when they are absent.

That matters because:

- the output schema stays stable for downstream tools
- comparisons between snapshots remain easier
- future versions can add logic without changing the shape of the report
- counts of active ecosystems become meaningful over time

## Meaning of `first_seen_at`

The hard truth is that "first installed date" is not universally recoverable after the fact.

Possible date sources, best to worst:

1. manager receipts or package database timestamps
2. log files
3. filesystem birth time
4. filesystem modification time
5. shell history showing an install command

v1 mainly uses 3 and 4, because they are available locally and do not depend on log retention.

This means:

- the date is often useful
- the date is not always authoritative
- reinstallations, migrations, restores, and copied directories can distort it

Future versions could store:

- `date_confidence`
- `date_authority`
- `first_install_command_at`

## Snapshot comparison design

The diff logic compares package names inside each manager bucket.

v1 treats:

- a missing current package as `removed`
- a newly present package as `added`
- a same-name package with different version as `version_changed`

This is simple and practical for a first pass.

Tradeoff:

- if a package rename happens upstream, it appears as remove plus add
- if one manager changes output formatting, package identity may shift

## Notes on specific collectors

### Homebrew

The script uses `brew info --json=v2 --installed` because it returns structured data for both formulae and casks.

Path inference:

- formulae: `brew --cellar/<name>`
- casks: `brew --prefix/Caskroom/<token>`

### npm and pnpm

The script uses:

- root command to locate the global package directory
- JSON list command to enumerate dependencies

This is much cleaner than scraping plain-text output.

### Yarn

Yarn global listing varies more in format, so v1 relies on the global directory and reads package folders directly.

### pip and pip3

The script asks `pip list --format=json` and then `pip show <name>` to find package locations.

This is not the fastest approach, but it is understandable and portable for a first version.

### uv

`uv tool list` output can vary across versions, so the v1 parser is intentionally conservative.

### Cargo

`cargo install --list` is reliable enough for installed crate inventory. The script maps crate names to likely binaries in `~/.cargo/bin`.

### Go

Go installation tracking is weak unless extra tooling is used. v1 records executable files in `GOPATH/bin` as the practical local snapshot.

## Extension directions

Useful v2 or later work:

- add SQLite outputs
- cache expensive package-path lookups
- deduplicate overlapping `pip` and `pip3` environments
- parse shell history for earliest install-command evidence
- add launch counts or first-use evidence from shell history where meaningful
- add per-manager plugins rather than keeping everything in one file
- add tests with mocked command outputs

## Maintenance guidance

If future edits change command parsing, preserve these rules:

- do not fail the whole snapshot because one manager is missing
- do not drop managers from the schema when unavailable
- keep date provenance explicit
- keep snapshot files append-only
- compare against the latest previous snapshot by default
