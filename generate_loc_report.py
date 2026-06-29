#!/usr/bin/env python3
"""Generate C-family LOC report artifacts with directory rollups."""

from __future__ import annotations

import csv
import json
import os
from collections import defaultdict
from dataclasses import asdict, dataclass
from datetime import date
from html import escape
from pathlib import Path

OUT_DIR = Path(__file__).resolve().parent
ROOT = Path(os.environ.get("LOC_SOURCE_ROOT", OUT_DIR.parent / "101main")).resolve()
DATA_DIR = OUT_DIR / "data"
COMPONENT_CONFIG = OUT_DIR / "component_config.json"
INCLUDED_EXTENSIONS = {".c", ".h", ".cc", ".cpp", ".cxx", ".hh", ".hpp", ".hxx"}
EXCLUDED_NAMES = {
  ".git",
  "flashpoint_analysis",
  "loc_analysis",
  "unit-test",
  "unit-tests",
  "unit_test",
  "unittest",
}
EXCLUDED_PREFIXES = ("bazel-", "obj-")
MAX_DIRECTORY_LEVEL = 4


@dataclass
class LocStats:
    files: int = 0
    physical_lines: int = 0
    code_lines: int = 0

    @property
    def removed_lines(self) -> int:
        return self.physical_lines - self.code_lines

    @property
    def code_percent(self) -> float:
        return self.code_lines * 100.0 / self.physical_lines if self.physical_lines else 0.0

    def add_stats(self, other: "LocStats") -> None:
        self.files += other.files
        self.physical_lines += other.physical_lines
        self.code_lines += other.code_lines


def should_skip(path: Path) -> bool:
  return exclusion_rule(path) is not None


def exclusion_rule(path: Path) -> str | None:
  for part in path.relative_to(ROOT).parts:
    if part in EXCLUDED_NAMES:
      return part
    for prefix in EXCLUDED_PREFIXES:
      if part.startswith(prefix):
        return f"{prefix}*"
  return None


def iter_candidate_files() -> list[Path]:
  return sorted(
    path
    for path in ROOT.rglob("*")
    if path.is_file()
    and not path.is_symlink()
    and path.suffix in INCLUDED_EXTENSIONS
  )


def iter_source_files() -> list[Path]:
    return sorted(
    path for path in iter_candidate_files() if not should_skip(path)
    )


def count_file(path: Path) -> LocStats:
    physical_lines = 0
    code_lines = 0
    in_block_comment = False

    with path.open("rb") as handle:
        for line_bytes in handle:
            physical_lines += 1
            working = line_bytes.decode(errors="ignore")
            while True:
                if in_block_comment:
                    end = working.find("*/")
                    if end == -1:
                        working = ""
                        break
                    working = working[end + 2 :]
                    in_block_comment = False
                    continue

                start = working.find("/*")
                if start == -1:
                    break

                end = working.find("*/", start + 2)
                if end == -1:
                    working = working[:start]
                    in_block_comment = True
                    break
                working = working[:start] + working[end + 2 :]

            line_comment = working.find("//")
            if line_comment != -1:
                working = working[:line_comment]

            if working.strip():
                code_lines += 1

    return LocStats(files=1, physical_lines=physical_lines, code_lines=code_lines)


def directory_chain(relative_path: Path) -> list[str]:
    parent = relative_path.parent.as_posix()
    if parent == ".":
        return ["."]
    parts = parent.split("/")
    return ["."] + ["/".join(parts[:depth]) for depth in range(1, len(parts) + 1)]


def directory_level(name: str) -> int:
    return 0 if name == "." else name.count("/") + 1


def normalize_component_path(value: str) -> str:
  return value.strip().strip("/")


def is_under_prefix(relative_path: Path, prefix: str) -> bool:
  normalized = normalize_component_path(prefix)
  if not normalized or normalized == ".":
    return True
  path_text = relative_path.as_posix()
  return path_text == normalized or path_text.startswith(f"{normalized}/")


def load_component_config() -> list[dict[str, object]]:
  if not COMPONENT_CONFIG.exists():
    return []
  with COMPONENT_CONFIG.open() as handle:
    payload = json.load(handle)
  return list(payload.get("components", []))


def matches_component(relative_path: Path, component: dict[str, object]) -> bool:
  include_paths = [str(path) for path in component.get("include_paths", [])]
  include_patterns = [str(pattern) for pattern in component.get("include_file_patterns", [])]
  exclude_paths = [str(path) for path in component.get("exclude_paths", [])]
  exclude_patterns = [str(pattern) for pattern in component.get("exclude_file_patterns", [])]

  included = any(is_under_prefix(relative_path, path) for path in include_paths) or any(
    relative_path.match(pattern) for pattern in include_patterns
  )
  if not included:
    return False
  excluded = any(is_under_prefix(relative_path, path) for path in exclude_paths) or any(
    relative_path.match(pattern) for pattern in exclude_patterns
  )
  return not excluded


def row_dict(name: str, stats: LocStats, level: int | None = None) -> dict[str, object]:
    row: dict[str, object] = {
        "name": name,
        "files": stats.files,
        "physical_lines": stats.physical_lines,
        "code_lines": stats.code_lines,
        "removed_lines": stats.removed_lines,
        "code_percent": round(stats.code_percent, 2),
    }
    if level is not None:
        row["level"] = level
    return row


def fmt(value: int) -> str:
    return f"{value:,}"


def pct(value: float) -> str:
    return f"{value:.1f}%"


def write_csv(path: Path, rows: list[dict[str, object]], fieldnames: list[str]) -> None:
    with path.open("w", newline="") as handle:
        writer = csv.DictWriter(handle, fieldnames=fieldnames)
        writer.writeheader()
        writer.writerows(rows)


def build_data() -> tuple[LocStats, dict[str, LocStats], dict[str, LocStats], dict[str, LocStats], dict[str, LocStats], list[dict[str, object]]]:
  total = LocStats()
  by_extension: dict[str, LocStats] = defaultdict(LocStats)
  by_directory: dict[str, LocStats] = defaultdict(LocStats)
  by_exclusion: dict[str, LocStats] = defaultdict(LocStats)
  by_component: dict[str, LocStats] = defaultdict(LocStats)
  components = load_component_config()

  for path in iter_candidate_files():
    stats = count_file(path)
    reason = exclusion_rule(path)
    if reason:
      by_exclusion[reason].add_stats(stats)
      continue

    relative = path.relative_to(ROOT)
    total.add_stats(stats)
    by_extension[path.suffix].add_stats(stats)
    for directory in directory_chain(relative):
      by_directory[directory].add_stats(stats)
    for component in components:
      name = str(component.get("name", "")).strip()
      if name and matches_component(relative, component):
        by_component[name].add_stats(stats)

  return total, dict(by_extension), dict(by_directory), dict(by_exclusion), dict(by_component), components


def make_payload(total: LocStats, by_extension: dict[str, LocStats], by_directory: dict[str, LocStats], by_exclusion: dict[str, LocStats], by_component: dict[str, LocStats], components: list[dict[str, object]]) -> dict[str, object]:
    extension_rows = [row_dict(name, stats) for name, stats in by_extension.items()]
    extension_rows.sort(key=lambda row: (-int(row["code_lines"]), str(row["name"])))

    all_directory_rows = [row_dict(name, stats, directory_level(name)) for name, stats in by_directory.items()]
    all_directory_rows.sort(key=lambda row: (int(row["level"]), -int(row["code_lines"]), str(row["name"])))

    directory_level_rows = [
        row for row in all_directory_rows if 1 <= int(row["level"]) <= MAX_DIRECTORY_LEVEL
    ]
    directory_level_rows.sort(key=lambda row: (-int(row["code_lines"]), int(row["level"]), str(row["name"])))

    exclusion_rows = [row_dict(name, stats) for name, stats in by_exclusion.items()]
    exclusion_rows.sort(key=lambda row: (-int(row["code_lines"]), str(row["name"])))
    component_descriptions = {str(component.get("name", "")).strip(): str(component.get("description", "")) for component in components}
    component_rows = [row_dict(name, stats) | {"description": component_descriptions.get(name, "")} for name, stats in by_component.items()]
    component_rows.sort(key=lambda row: (-int(row["code_lines"]), str(row["name"])))
    excluded_total = LocStats()
    for stats in by_exclusion.values():
      excluded_total.add_stats(stats)

    summary = {
        "generated_on": date.today().isoformat(),
        "root": str(ROOT),
        "included_extensions": sorted(INCLUDED_EXTENSIONS),
        "excluded_names": sorted(EXCLUDED_NAMES),
        "excluded_prefixes": list(EXCLUDED_PREFIXES),
        "method": "Raw physical lines plus block-comment-aware code lines excluding blank lines, // comments, and /* */ comments.",
        "component_config": str(COMPONENT_CONFIG),
        "components": components,
        "totals": asdict(total) | {
            "removed_lines": total.removed_lines,
            "code_percent": round(total.code_percent, 2),
        },
        "excluded_totals": asdict(excluded_total) | {
          "removed_lines": excluded_total.removed_lines,
          "code_percent": round(excluded_total.code_percent, 2),
        },
    }
    return {
        "summary": summary,
        "extension_rows": extension_rows,
        "all_directory_rows": all_directory_rows,
        "directory_level_rows": directory_level_rows,
        "exclusion_rows": exclusion_rows,
        "component_rows": component_rows,
    }


def write_data_files(payload: dict[str, object]) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    summary = payload["summary"]
    extension_rows = payload["extension_rows"]
    all_directory_rows = payload["all_directory_rows"]
    directory_level_rows = payload["directory_level_rows"]
    exclusion_rows = payload["exclusion_rows"]
    component_rows = payload["component_rows"]

    (DATA_DIR / "loc_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (DATA_DIR / "loc_by_directory.json").write_text(json.dumps(directory_level_rows, indent=2) + "\n")
    (DATA_DIR / "loc_exclusions.json").write_text(json.dumps(exclusion_rows, indent=2) + "\n")
    (DATA_DIR / "loc_by_component.json").write_text(json.dumps(component_rows, indent=2) + "\n")
    write_csv(DATA_DIR / "loc_by_extension.csv", extension_rows, ["name", "files", "physical_lines", "code_lines", "removed_lines", "code_percent"])
    write_csv(DATA_DIR / "loc_by_directory.csv", all_directory_rows, ["name", "level", "files", "physical_lines", "code_lines", "removed_lines", "code_percent"])
    write_csv(DATA_DIR / "loc_by_directory_levels_1_4.csv", directory_level_rows, ["name", "level", "files", "physical_lines", "code_lines", "removed_lines", "code_percent"])
    write_csv(DATA_DIR / "loc_exclusions.csv", exclusion_rows, ["name", "files", "physical_lines", "code_lines", "removed_lines", "code_percent"])
    write_csv(DATA_DIR / "loc_by_component.csv", component_rows, ["name", "description", "files", "physical_lines", "code_lines", "removed_lines", "code_percent"])


def html_rows(rows: list[dict[str, object]], include_level: bool = False) -> str:
    output = []
    for row in rows:
        name = escape(str(row["name"]))
        if include_level:
            select_cell = f'<td class="select-cell"><input type="checkbox" class="dir-check" data-dir="{name}" aria-label="Select {name}"></td>'
            level_cell = f'<td class="num">{row["level"]}</td>'
        else:
            select_cell = ""
            level_cell = ""
        output.append(
            "<tr>"
            f"{select_cell}"
            f"<td>{name}</td>"
            f"{level_cell}"
            f"<td class=\"num\">{fmt(int(row['files']))}</td>"
            f"<td class=\"num\">{fmt(int(row['physical_lines']))}</td>"
            f"<td class=\"num\">{fmt(int(row['code_lines']))}</td>"
            f"<td class=\"num\">{fmt(int(row['removed_lines']))}</td>"
            f"<td class=\"num\">{pct(float(row['code_percent']))}</td>"
            "</tr>"
        )
    return "\n".join(output)


def component_html_rows(rows: list[dict[str, object]]) -> str:
    output = []
    for row in rows:
        output.append(
            "<tr>"
            f"<td>{escape(str(row['name']))}</td>"
            f"<td>{escape(str(row.get('description', '')))}</td>"
            f"<td class=\"num\">{fmt(int(row['files']))}</td>"
            f"<td class=\"num\">{fmt(int(row['physical_lines']))}</td>"
            f"<td class=\"num\">{fmt(int(row['code_lines']))}</td>"
            f"<td class=\"num\">{fmt(int(row['removed_lines']))}</td>"
            f"<td class=\"num\">{pct(float(row['code_percent']))}</td>"
            "</tr>"
        )
    return "\n".join(output)


def write_html(payload: dict[str, object]) -> None:
    summary = payload["summary"]
    totals = summary["totals"]
    excluded_totals = summary["excluded_totals"]
    extension_rows = payload["extension_rows"]
    directory_rows = payload["directory_level_rows"]
    exclusion_rows = payload["exclusion_rows"]
    component_rows = payload["component_rows"]
    directory_data_json = json.dumps(directory_rows, separators=(",", ":"))
    totals_json = json.dumps(totals, separators=(",", ":"))
    total_code = int(totals["code_lines"])
    c_only = sum(int(row["code_lines"]) for row in extension_rows if row["name"] in {".c", ".h"})
    cpp_family = total_code - c_only
    code_percent = float(totals["code_percent"])
    removed_percent = 100.0 - code_percent

    page = f"""<!doctype html>
<html lang=\"en\">
<head>
  <meta charset=\"utf-8\">
  <meta name=\"viewport\" content=\"width=device-width, initial-scale=1\">
  <title>101main C/C++ LOC Analysis</title>
  <style>
    :root {{ color-scheme: light; --ink: #172033; --muted: #5d6b7a; --line: #d8e0e8; --navy: #102a43; --gold: #d69e2e; --green: #147d64; --blue: #2463a6; --bg: #eef3f7; --card: #ffffff; }}
    * {{ box-sizing: border-box; }}
    body {{ margin: 0; background: var(--bg); color: var(--ink); font-family: -apple-system, BlinkMacSystemFont, \"Segoe UI\", Arial, sans-serif; line-height: 1.45; }}
    main {{ max-width: 1240px; margin: 0 auto; min-height: 100vh; background: var(--card); box-shadow: 0 20px 60px rgba(16, 42, 67, 0.14); }}
    header {{ background: var(--navy); color: #fff; padding: 34px 38px 30px; border-bottom: 6px solid var(--gold); }}
    h1 {{ margin: 0; font-size: 34px; line-height: 1.08; letter-spacing: 0; }}
    .lead {{ margin: 10px 0 0; color: #d9e8f5; max-width: 980px; font-size: 15px; }}
    .content {{ padding: 28px 38px 42px; }}
    .metrics {{ display: grid; grid-template-columns: repeat(4, minmax(0, 1fr)); gap: 12px; margin-bottom: 22px; }}
    .metric {{ border: 1px solid var(--line); border-radius: 8px; background: #fbfdff; padding: 16px; min-height: 126px; }}
    .metric span {{ display: block; color: var(--muted); font-size: 12px; font-weight: 800; text-transform: uppercase; letter-spacing: 0; }}
    .metric strong {{ display: block; margin-top: 10px; color: var(--navy); font-size: 30px; line-height: 1; }}
    .metric small {{ display: block; margin-top: 9px; color: var(--muted); font-size: 12px; }}
    section {{ margin-top: 22px; border: 1px solid var(--line); border-radius: 8px; background: #fff; overflow: hidden; }}
    section h2 {{ margin: 0; padding: 15px 18px; color: var(--navy); font-size: 20px; background: #f7fbff; border-bottom: 1px solid var(--line); }}
    .section-body {{ padding: 18px; }}
    .two-col {{ display: grid; grid-template-columns: minmax(0, 1fr) minmax(0, 1fr); gap: 18px; align-items: stretch; }}
    .bar-stack {{ display: grid; gap: 10px; }}
    .bar-row {{ display: grid; gap: 5px; }}
    .bar-label {{ display: flex; justify-content: space-between; gap: 12px; font-size: 13px; color: var(--muted); font-weight: 700; }}
    .bar {{ height: 14px; border-radius: 999px; background: #e9eff5; overflow: hidden; }}
    .bar i {{ display: block; height: 100%; border-radius: inherit; background: var(--blue); }}
    .bar.code i {{ background: var(--green); }}
    .bar.removed i {{ background: var(--gold); }}
    .note {{ margin: 0 0 12px; color: var(--muted); font-size: 14px; }}
    .data-links {{ display: flex; flex-wrap: wrap; gap: 10px; }}
    .data-links a {{ display: inline-flex; align-items: center; min-height: 34px; padding: 7px 10px; border: 1px solid var(--line); border-radius: 7px; color: var(--navy); text-decoration: none; font-size: 13px; font-weight: 800; background: #fbfdff; }}
    .examples {{ display: grid; grid-template-columns: repeat(2, minmax(0, 1fr)); gap: 12px; }}
    .example {{ border: 1px solid var(--line); border-radius: 8px; background: #fbfdff; padding: 14px; }}
    .example strong {{ display: block; color: var(--navy); font-size: 14px; margin-bottom: 7px; }}
    .example p {{ margin: 0; color: var(--muted); font-size: 13px; }}
    .filters {{ display: grid; grid-template-columns: minmax(220px, 1fr) 150px 160px 210px; gap: 10px; margin-bottom: 12px; }}
    .filters input, .filters select {{ width: 100%; min-height: 36px; border: 1px solid var(--line); border-radius: 7px; padding: 7px 9px; font: inherit; color: var(--ink); background: #fff; }}
    .table-actions {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }}
    .table-actions button {{ min-height: 34px; border: 1px solid var(--line); border-radius: 7px; background: #fbfdff; color: var(--navy); font: inherit; font-weight: 800; padding: 7px 10px; cursor: pointer; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th {{ background: var(--navy); color: #fff; text-align: left; font-weight: 800; white-space: nowrap; }}
    th, td {{ padding: 10px 12px; border-bottom: 1px solid var(--line); vertical-align: top; }}
    tbody tr:nth-child(even) td {{ background: #fbfdff; }}
    tbody tr:last-child td {{ border-bottom: 0; }}
    td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
    .select-cell {{ width: 44px; text-align: center; }}
    .dir-check {{ width: 16px; height: 16px; cursor: pointer; }}
    .callout {{ border-left: 5px solid var(--gold); background: #fffaf0; padding: 13px 14px; border-radius: 8px; color: #4a3a16; font-size: 13px; }}
    .method code {{ display: block; white-space: pre-wrap; overflow-wrap: anywhere; background: #edf3f9; color: #12304a; border-radius: 8px; padding: 12px; font-size: 12px; line-height: 1.4; }}
    @media (max-width: 900px) {{ header, .content {{ padding-left: 22px; padding-right: 22px; }} .metrics, .two-col, .filters, .examples {{ grid-template-columns: 1fr; }} table {{ font-size: 12px; }} th, td {{ padding: 8px; }} }}
    @media print {{ body {{ background: #fff; }} main {{ max-width: none; box-shadow: none; }} section, .metric {{ break-inside: avoid; }} .filters, .table-actions {{ display: none; }} }}
  </style>
</head>
<body>
  <main>
    <header>
      <h1>101main C/C++ LOC Analysis</h1>
      <p class=\"lead\">Standalone line-of-code report for C-family files in {escape(str(summary['root']))}. Directory rollups are included for filter and exclusion planning.</p>
    </header>
    <div class=\"content\">
      <div class=\"metrics\">
        <article class=\"metric\"><span>Code lines</span><strong id=\"metricCode\">{fmt(total_code)}</strong><small id=\"metricCodeNote\">Non-comment, non-blank C-family lines.</small></article>
        <article class=\"metric\"><span>Physical lines</span><strong id=\"metricPhysical\">{fmt(int(totals['physical_lines']))}</strong><small>Raw lines including comments and blanks.</small></article>
        <article class=\"metric\"><span>Files scanned</span><strong id=\"metricFiles\">{fmt(int(totals['files']))}</strong><small>.c, .h, .cc, .cpp, .cxx, .hh, .hpp, .hxx</small></article>
        <article class=\"metric\"><span>Removed lines</span><strong id=\"metricRemoved\">{fmt(int(totals['removed_lines']))}</strong><small>Comments and blank lines removed.</small></article>
      </div>

      <section>
        <h2>Executive Summary</h2>
        <div class=\"section-body two-col\">
          <div class=\"bar-stack\">
            <div class=\"bar-row\"><div class=\"bar-label\"><span>Code lines retained</span><span id=\"codePctLabel\">{pct(code_percent)}</span></div><div class=\"bar code\"><i id=\"codePctBar\" style=\"width: {code_percent:.1f}%\"></i></div></div>
            <div class=\"bar-row\"><div class=\"bar-label\"><span>Comments / blank lines removed</span><span id=\"removedPctLabel\">{pct(removed_percent)}</span></div><div class=\"bar removed\"><i id=\"removedPctBar\" style=\"width: {removed_percent:.1f}%\"></i></div></div>
            <div class=\"bar-row\"><div class=\"bar-label\"><span>C-only code lines (.c + .h)</span><span>{fmt(c_only)}</span></div><div class=\"bar code\"><i style=\"width: {c_only * 100.0 / total_code:.1f}%\"></i></div></div>
            <div class=\"bar-row\"><div class=\"bar-label\"><span>C++-family code lines</span><span>{fmt(cpp_family)}</span></div><div class=\"bar\"><i style=\"width: {cpp_family * 100.0 / total_code:.1f}%\"></i></div></div>
          </div>
          <div class=\"callout\">Directory rollups are cumulative. Check a parent row to select its lower-level rows; adjusted totals count parent/child overlaps once.</div>
        </div>
      </section>

      <section>
        <h2>LOC By Extension</h2>
        <table>
          <thead><tr><th>Extension</th><th class=\"num\">Files</th><th class=\"num\">Physical Lines</th><th class=\"num\">Code Lines</th><th class=\"num\">Removed Comments / Blank</th><th class=\"num\">Code %</th></tr></thead>
          <tbody>{html_rows(extension_rows)}</tbody>
        </table>
      </section>

      <section>
        <h2>LOC By Maintained Component</h2>
        <div class=\"section-body\">
          <p class=\"note\">Components are defined in <code>component_config.json</code>. Use directory prefixes for clean ownership and file patterns for mixed control-plane folders.</p>
        </div>
        <table>
          <thead><tr><th>Component</th><th>Description</th><th class=\"num\">Files</th><th class=\"num\">Physical Lines</th><th class=\"num\">Code Lines</th><th class=\"num\">Removed Comments / Blank</th><th class=\"num\">Code %</th></tr></thead>
          <tbody>{component_html_rows(component_rows)}</tbody>
        </table>
      </section>

      <section>
        <h2>Directory Filter Data</h2>
        <div class=\"section-body\">
          <p class=\"note\">These project-local exports preserve directory levels and cumulative parent totals.</p>
          <div class=\"data-links\">
            <a href=\"data/loc_by_directory.csv\">Full directory CSV</a>
            <a href=\"data/loc_by_directory_levels_1_4.csv\">Levels 1-4 CSV</a>
            <a href=\"data/loc_by_directory.json\">Levels 1-4 JSON</a>
            <a href=\"data/loc_by_component.csv\">Component CSV</a>
            <a href=\"data/loc_by_component.json\">Component JSON</a>
            <a href=\"data/loc_by_extension.csv\">Extension CSV</a>
            <a href=\"data/loc_exclusions.csv\">Exclusion CSV</a>
            <a href=\"data/loc_exclusions.json\">Exclusion JSON</a>
            <a href=\"data/loc_summary.json\">Summary JSON</a>
          </div>
        </div>
      </section>

      <section>
        <h2>Usage Examples</h2>
        <div class=\"section-body examples\">
          <div class=\"example\"><strong>Maintain NAT LOC</strong><p>Edit <code>component_config.json</code>. Keep clean code as <code>include_paths</code>, and add precise <code>include_file_patterns</code> for mixed folders such as <code>Xpix/pix</code> and <code>Xpix/pix/cmd</code>.</p></div>
          <div class=\"example\"><strong>Explore control-plane folders</strong><p>Set the mode to <b>Include only checked directories</b>, search for <code>Xpix/pix/cmd</code>, then check the matching row. The KPI cards adjust to show only that directory rollup.</p></div>
        </div>
      </section>

      <section>
        <h2>Directory Rollup Explorer</h2>
        <div class=\"section-body\">
          <div class=\"filters\">
            <input id=\"dirSearch\" type=\"search\" placeholder=\"Filter directory path, for example data-plane or inspection\">
            <select id=\"levelFilter\"><option value=\"\">All levels</option><option value=\"1\">Level 1</option><option value=\"2\">Level 2</option><option value=\"3\">Level 3</option><option value=\"4\">Level 4</option></select>
            <select id=\"minCodeFilter\"><option value=\"0\">Any size</option><option value=\"10000\">10K+ code LOC</option><option value=\"100000\">100K+ code LOC</option><option value=\"500000\">500K+ code LOC</option><option value=\"1000000\">1M+ code LOC</option></select>
            <select id=\"modelMode\"><option value=\"exclude\">Exclude checked directories</option><option value=\"include\">Include only checked directories</option></select>
          </div>
          <div class=\"table-actions\"><button type=\"button\" id=\"clearChecked\">Clear checked</button><button type=\"button\" id=\"checkVisible\">Check visible rows</button></div>
          <div class=\"callout\" id=\"modelSummary\">No directories checked. Totals show the full scanned scope.</div>
          <table id=\"directoryTable\">
            <thead><tr><th class=\"select-cell\">Use</th><th>Directory</th><th class=\"num\">Level</th><th class=\"num\">Files</th><th class=\"num\">Physical Lines</th><th class=\"num\">Code Lines</th><th class=\"num\">Removed</th><th class=\"num\">Code %</th></tr></thead>
            <tbody>{html_rows(directory_rows, include_level=True)}</tbody>
          </table>
        </div>
      </section>

      <section>
        <h2>Scope And Method</h2>
        <div class=\"section-body method\">
          <p class=\"note\">Scope includes C-family regular files under {escape(str(summary['root']))}. Excluded paths: .git, bazel-* and obj-* output directories, unit-test/unit_test/unittest trees, flashpoint_analysis, and loc_analysis. Symlinked source files are excluded to match find -type f behavior.</p>
          <p class=\"note\">The code-line counter removes blank lines, // comments, and C-style /* ... */ block comments before counting lines with remaining non-whitespace content. It is an engineering LOC estimate, not a compiler AST metric.</p>
          <code>python3 loc_analysis/generate_loc_report.py
LOC_SOURCE_ROOT=/workspace/palugu/101main python3 loc_analysis/generate_loc_report.py</code>
        </div>
      </section>

      <section>
        <h2>Exclusion Data</h2>
        <div class=\"section-body\">
          <p class=\"note\">Excluded C-family files are kept out of the primary LOC totals above. This rollup is provided for completeness and auditability.</p>
          <div class=\"metrics\">
            <article class=\"metric\"><span>Excluded code lines</span><strong>{fmt(int(excluded_totals['code_lines']))}</strong><small>Code LOC removed by exclusion rules.</small></article>
            <article class=\"metric\"><span>Excluded physical lines</span><strong>{fmt(int(excluded_totals['physical_lines']))}</strong><small>Raw excluded lines.</small></article>
            <article class=\"metric\"><span>Excluded files</span><strong>{fmt(int(excluded_totals['files']))}</strong><small>C-family files in excluded trees.</small></article>
            <article class=\"metric\"><span>Excluded removed lines</span><strong>{fmt(int(excluded_totals['removed_lines']))}</strong><small>Comments and blanks in excluded trees.</small></article>
          </div>
        </div>
        <table>
          <thead><tr><th>Exclusion Rule</th><th class=\"num\">Files</th><th class=\"num\">Physical Lines</th><th class=\"num\">Code Lines</th><th class=\"num\">Removed Comments / Blank</th><th class=\"num\">Code %</th></tr></thead>
          <tbody>{html_rows(exclusion_rows)}</tbody>
        </table>
      </section>
    </div>
  </main>
  <script>
    const LOC_TOTALS = {totals_json};
    const DIRECTORY_DATA = {directory_data_json};
    const rows = Array.from(document.querySelectorAll('#directoryTable tbody tr'));
    const checks = Array.from(document.querySelectorAll('.dir-check'));
    const search = document.getElementById('dirSearch');
    const level = document.getElementById('levelFilter');
    const minCode = document.getElementById('minCodeFilter');
    const modelMode = document.getElementById('modelMode');
    const modelSummary = document.getElementById('modelSummary');
    const numberFormat = new Intl.NumberFormat('en-US');
    const pctFormat = new Intl.NumberFormat('en-US', {{ minimumFractionDigits: 1, maximumFractionDigits: 1 }});
    const directoryByName = new Map(DIRECTORY_DATA.map(row => [row.name, row]));

    function numeric(text) {{ return Number(text.replace(/[^0-9.]/g, '')) || 0; }}
    function isChildPath(child, parent) {{ return child !== parent && child.startsWith(`${{parent}}/`); }}
    function isAncestorPath(parent, child) {{ return parent !== child && child.startsWith(`${{parent}}/`); }}
    function checkedNames() {{ return checks.filter(check => check.checked).map(check => check.dataset.dir); }}
    function normalizedSelection(names) {{
      const sorted = [...new Set(names)].sort((left, right) => left.length - right.length || left.localeCompare(right));
      return sorted.filter((name, index) => !sorted.slice(0, index).some(parent => isChildPath(name, parent)));
    }}
    function selectedRows() {{ return normalizedSelection(checkedNames()).map(name => directoryByName.get(name)).filter(Boolean); }}
    function sumRows(rowsToSum) {{
      return rowsToSum.reduce((total, row) => {{
        total.files += row.files;
        total.physical_lines += row.physical_lines;
        total.code_lines += row.code_lines;
        total.removed_lines += row.removed_lines;
        return total;
      }}, {{ files: 0, physical_lines: 0, code_lines: 0, removed_lines: 0 }});
    }}
    function updateMetricDisplay(totals, selected) {{
      const safeFiles = Math.max(0, totals.files);
      const safePhysical = Math.max(0, totals.physical_lines);
      const safeCode = Math.max(0, totals.code_lines);
      const safeRemoved = Math.max(0, totals.removed_lines);
      const codePct = safePhysical ? safeCode * 100 / safePhysical : 0;
      const removedPct = safePhysical ? safeRemoved * 100 / safePhysical : 0;
      document.getElementById('metricCode').textContent = numberFormat.format(safeCode);
      document.getElementById('metricPhysical').textContent = numberFormat.format(safePhysical);
      document.getElementById('metricFiles').textContent = numberFormat.format(safeFiles);
      document.getElementById('metricRemoved').textContent = numberFormat.format(safeRemoved);
      document.getElementById('codePctLabel').textContent = `${{pctFormat.format(codePct)}}%`;
      document.getElementById('removedPctLabel').textContent = `${{pctFormat.format(removedPct)}}%`;
      document.getElementById('codePctBar').style.width = `${{Math.min(100, codePct).toFixed(1)}}%`;
      document.getElementById('removedPctBar').style.width = `${{Math.min(100, removedPct).toFixed(1)}}%`;
      document.getElementById('metricCodeNote').textContent = selected.length ? 'Adjusted by checked directory rows.' : 'Non-comment, non-blank C-family lines.';
    }}
    function updateTotals() {{
      const selected = selectedRows();
      const selectedTotals = sumRows(selected);
      const includeMode = modelMode.value === 'include';
      const adjusted = includeMode
        ? selectedTotals
        : {{
            files: LOC_TOTALS.files - selectedTotals.files,
            physical_lines: LOC_TOTALS.physical_lines - selectedTotals.physical_lines,
            code_lines: LOC_TOTALS.code_lines - selectedTotals.code_lines,
            removed_lines: LOC_TOTALS.removed_lines - selectedTotals.removed_lines,
          }};
      updateMetricDisplay(adjusted, selected);
      if (!selected.length) {{
        modelSummary.textContent = includeMode ? 'Include mode: check directory rows to build an included LOC total.' : 'No directories checked. Totals show the full scanned scope.';
        return;
      }}
      const selectedText = selected.map(row => row.name).join(', ');
      const modeText = includeMode ? 'Including only' : 'Excluding';
      modelSummary.textContent = `${{modeText}} ${{selected.length}} non-overlapping director${{selected.length === 1 ? 'y' : 'ies'}}: ${{selectedText}}. Adjusted code LOC: ${{numberFormat.format(Math.max(0, adjusted.code_lines))}}.`;
    }}
    function setCascade(sourceName, checked) {{
      checks.forEach(check => {{
        const name = check.dataset.dir;
        if (name === sourceName || isChildPath(name, sourceName)) {{
          check.checked = checked;
        }}
        if (!checked && isAncestorPath(name, sourceName)) {{
          check.checked = false;
        }}
      }});
      updateTotals();
    }}
    function applyFilters() {{
      const query = search.value.trim().toLowerCase();
      const wantedLevel = level.value;
      const wantedMin = Number(minCode.value);
      rows.forEach(row => {{
        const cells = row.children;
        const name = cells[1].textContent.toLowerCase();
        const rowLevel = cells[2].textContent.trim();
        const codeLines = numeric(cells[5].textContent);
        const visible = (!query || name.includes(query)) && (!wantedLevel || rowLevel === wantedLevel) && codeLines >= wantedMin;
        row.style.display = visible ? '' : 'none';
      }});
    }}
    checks.forEach(check => check.addEventListener('change', event => setCascade(event.target.dataset.dir, event.target.checked)));
    [search, level, minCode].forEach(input => input.addEventListener('input', applyFilters));
    modelMode.addEventListener('change', updateTotals);
    document.getElementById('clearChecked').addEventListener('click', () => {{
      checks.forEach(check => {{ check.checked = false; }});
      updateTotals();
    }});
    document.getElementById('checkVisible').addEventListener('click', () => {{
      rows.filter(row => row.style.display !== 'none').forEach(row => {{
        const check = row.querySelector('.dir-check');
        if (check) setCascade(check.dataset.dir, true);
      }});
      updateTotals();
    }});
    applyFilters();
    updateTotals();
  </script>
</body>
</html>
"""
    (OUT_DIR / "index.html").write_text(page)


def main() -> None:
    total, by_extension, by_directory, by_exclusion, by_component, components = build_data()
    payload = make_payload(total, by_extension, by_directory, by_exclusion, by_component, components)
    write_data_files(payload)
    write_html(payload)
    print(f"Generated {OUT_DIR / 'index.html'}")
    print(f"Generated data files under {DATA_DIR}")
    print(f"Files: {total.files:,}")
    print(f"Physical LOC: {total.physical_lines:,}")
    print(f"Code LOC: {total.code_lines:,}")


if __name__ == "__main__":
    main()
