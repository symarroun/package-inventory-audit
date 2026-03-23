# Contributing

Issues and pull requests are welcome.

## Development notes

- keep the project dependency-light
- do not commit real local snapshot exports
- preserve manager entries even when the manager is not installed
- keep date provenance explicit and avoid presenting inferred dates as authoritative

## Local checks

```bash
python3 -m py_compile package_inventory_report.py
python3 package_inventory_report.py --no-write
```
