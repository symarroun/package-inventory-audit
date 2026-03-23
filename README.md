# Package Inventory Audit

Package Inventory Audit is a small Python utility for taking timestamped snapshots of packages installed through common package managers on macOS.

It is designed for two practical jobs:

- show what is installed right now
- compare the current snapshot to the last snapshot so you can see what was added, removed, or changed

## Features

- tracks common package managers even when some are not installed
- writes one export folder per run to keep outputs grouped together
- produces human-readable `.txt` summaries
- produces `.csv` exports for spreadsheet analysis
- keeps a `.json` archive as the machine-readable source of truth
- infers first-seen package dates from local filesystem metadata

## Supported managers in v1

- Homebrew formulae
- Homebrew casks
- npm global packages
- pnpm global packages
- Yarn global packages
- pip3 packages
- pip packages
- uv tools
- RubyGems
- Cargo installs
- Go binaries from `GOPATH/bin`
- Mac App Store apps via `mas`

## Requirements

- macOS
- Python 3.9 or later
- no third-party Python dependencies

## Quick start

```bash
python3 package_inventory_report.py
```

This creates a folder like:

```text
snapshots_v1/export_2026-03-23T08-00-00Z/
```

Inside that folder:

- `snapshot_*.json`
- `summary_*.txt`
- `packages_*.csv`
- `changes_*.csv`

## Notes

- install dates are inferred from local metadata and should not be treated as authoritative package-manager receipts
- if a manager is not installed, it is still included in the report with zero packages so the schema remains stable
- no real machine snapshots are included in this repository by default

## Included docs

- `LEARN.md`: background knowledge and design notes
- `CONTRIBUTING.md`: contributor notes
- `CHANGELOG.md`: release history

## License

MIT
