# LOC Analysis

This folder is the maintained LOC analysis workspace for `/workspace/palugu/101main`.

## Generate the report

From `/workspace/palugu`:

```sh
python3 loc_analysis/generate_loc_report.py
```

The source root defaults to `/workspace/palugu/101main`. To scan another checkout:

```sh
LOC_SOURCE_ROOT=/path/to/101main python3 loc_analysis/generate_loc_report.py
```

Outputs are written to:

- `index.html`
- `data/loc_summary.json`
- `data/loc_by_directory.csv`
- `data/loc_by_directory_levels_1_4.csv`
- `data/loc_by_component.csv`
- `data/loc_by_component.json`

The local webserver path `/var/www/html/loc_analysis` is a symlink to this folder.

## Maintaining component LOC

Component scopes live in `component_config.json`.

Use `include_paths` when ownership is clean at a directory boundary. Use `include_file_patterns` when code is mixed inside a shared folder.

For NAT, the current starting point is:

- `data-plane` as the clean data-plane include.
- NAT and xlate file patterns under `Xpix/pix`.
- NAT and xlate file patterns under `Xpix/pix/cmd`.

When control-plane ownership is refined, update `component_config.json`, rerun the generator, and review `data/loc_by_component.csv` plus the directory explorer in `index.html`.

Overlapping paths or patterns are counted once per component.