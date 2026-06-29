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
EXCLUDED_PATHS = {
  # existing audited subtrees
  "Xpix/cloud_cli_proxy",
  "Xpix/data-plane",
  "Xpix/devsanity",
  "Xpix/test_script",
  # Tier A: vendored SDKs / drivers (Xpix/unicorn/contrib intentionally kept)
  "Xpix/bcm",
  "Xpix/octeon-sdk",
  "Xpix/linux",
  "Xpix/qdma_drv",
  "Xpix/vitesse_drv",
  # Tier B: vendored crypto / SNMP (folder-level NetSNMP replaces stale net-snmp-5.7.2)
  "Xpix/libssl_33",
  "Xpix/libssl_30",
  "Xpix/libssl_111",
  "Xpix/libssl_111_sp",
  "ccs/libssl",
  "Xpix/snmp/NetSNMP",
  "Xpix/snmp/SR_old",
  # Tier C: legacy non-Bazel first-party modules
  "ap",
  "inspection",
  "pylib",
}
MAX_DIRECTORY_LEVEL = 4

EXCLUSION_REASONS = {
  # tests
  "unittest": "Unit test code",
  "unit-test": "Unit test code",
  "unit-tests": "Unit test code",
  "unit_test": "Unit test code",
  # build / meta
  "bazel-*": "Bazel build output",
  "obj-*": "Build output",
  ".git": "VCS metadata",
  "loc_analysis": "LOC tooling (this report)",
  "flashpoint_analysis": "Analysis tooling",
  # existing audited subtrees
  "Xpix/cloud_cli_proxy": "Audited subtree exclusion",
  "Xpix/data-plane": "Audited subtree exclusion",
  "Xpix/devsanity": "Dev sanity scripts",
  "Xpix/test_script": "Test scripts",
  # Tier A: vendored SDKs / drivers
  "Xpix/bcm": "Third-party SDK (Broadcom)",
  "Xpix/octeon-sdk": "Third-party SDK (Marvell/Cavium OCTEON)",
  "Xpix/linux": "Third-party (Linux workspace)",
  "Xpix/qdma_drv": "Third-party driver (Xilinx QDMA)",
  "Xpix/vitesse_drv": "Third-party driver (Vitesse/Microsemi PHY)",
  # Tier B: vendored crypto / SNMP
  "Xpix/libssl_33": "Third-party crypto (OpenSSL fork)",
  "Xpix/libssl_30": "Third-party crypto (OpenSSL fork)",
  "Xpix/libssl_111": "Third-party crypto (OpenSSL fork)",
  "Xpix/libssl_111_sp": "Third-party crypto (OpenSSL fork)",
  "ccs/libssl": "Third-party crypto (CiscoSSL)",
  "Xpix/snmp/NetSNMP": "Third-party (Net-SNMP)",
  "Xpix/snmp/SR_old": "Third-party (SNMP Research, legacy)",
  # Tier C: legacy non-Bazel first-party modules
  "ap": "Legacy non-Bazel module (CMake)",
  "inspection": "Legacy non-Bazel module (CMake)",
  "pylib": "Legacy non-Bazel module (CMake)",
}


def exclusion_reason(rule: str) -> str:
  return EXCLUSION_REASONS.get(rule, "Excluded")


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
  relative = path.relative_to(ROOT)
  relative_posix = relative.as_posix()
  for excluded_path in EXCLUDED_PATHS:
    if relative_posix == excluded_path or relative_posix.startswith(f"{excluded_path}/"):
      return excluded_path
  for part in relative.parts:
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


def parent_name(name: str) -> str:
  parent = Path(name).parent.as_posix()
  return "" if parent == "." else parent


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


def build_data() -> tuple[LocStats, dict[str, LocStats], dict[str, LocStats], dict[str, LocStats], dict[str, LocStats]]:
  total = LocStats()
  by_extension: dict[str, LocStats] = defaultdict(LocStats)
  by_directory: dict[str, LocStats] = defaultdict(LocStats)
  by_exclusion: dict[str, LocStats] = defaultdict(LocStats)
  by_file: dict[str, LocStats] = {}

  for path in iter_candidate_files():
    stats = count_file(path)
    reason = exclusion_rule(path)
    if reason:
      by_exclusion[reason].add_stats(stats)
      continue

    relative = path.relative_to(ROOT)
    total.add_stats(stats)
    by_extension[path.suffix].add_stats(stats)
    by_file[relative.as_posix()] = stats
    for directory in directory_chain(relative):
      by_directory[directory].add_stats(stats)

  return total, dict(by_extension), dict(by_directory), dict(by_exclusion), by_file


def make_payload(total: LocStats, by_extension: dict[str, LocStats], by_directory: dict[str, LocStats], by_exclusion: dict[str, LocStats], by_file: dict[str, LocStats]) -> dict[str, object]:
    extension_rows = [row_dict(name, stats) for name, stats in by_extension.items()]
    extension_rows.sort(key=lambda row: (-int(row["code_lines"]), str(row["name"])))

    all_directory_rows = [row_dict(name, stats, directory_level(name)) for name, stats in by_directory.items()]
    all_directory_rows.sort(key=lambda row: (int(row["level"]), -int(row["code_lines"]), str(row["name"])))

    directory_level_rows = [
        row for row in all_directory_rows if 1 <= int(row["level"]) <= MAX_DIRECTORY_LEVEL
    ]
    directory_level_rows.sort(key=lambda row: (-int(row["code_lines"]), int(row["level"]), str(row["name"])))

    file_rows = [row_dict(name, stats, directory_level(name)) | {"kind": "file", "parent": parent_name(name)} for name, stats in by_file.items()]
    file_rows.sort(key=lambda row: str(row["name"]))

    tree_rows = [
      row | {"kind": "dir", "parent": parent_name(str(row["name"]))}
      for row in all_directory_rows
      if row["name"] != "."
    ] + file_rows
    tree_rows.sort(key=lambda row: (str(row["name"]).lower(), 1 if row["kind"] == "file" else 0, str(row["name"])))

    exclusion_rows = [
        row_dict(name, stats) | {"reason": exclusion_reason(name)}
        for name, stats in by_exclusion.items()
    ]
    exclusion_rows.sort(key=lambda row: (-int(row["code_lines"]), str(row["name"])))
    excluded_total = LocStats()
    for stats in by_exclusion.values():
      excluded_total.add_stats(stats)

    summary = {
        "generated_on": date.today().isoformat(),
        "root": str(ROOT),
        "included_extensions": sorted(INCLUDED_EXTENSIONS),
        "excluded_names": sorted(EXCLUDED_NAMES),
        "excluded_prefixes": list(EXCLUDED_PREFIXES),
        "excluded_paths": sorted(EXCLUDED_PATHS),
        "method": "Raw physical lines plus block-comment-aware code lines excluding blank lines, // comments, and /* */ comments.",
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
        "file_rows": file_rows,
        "tree_rows": tree_rows,
        "exclusion_rows": exclusion_rows,
    }


def write_data_files(payload: dict[str, object]) -> None:
    DATA_DIR.mkdir(exist_ok=True)
    summary = payload["summary"]
    extension_rows = payload["extension_rows"]
    all_directory_rows = payload["all_directory_rows"]
    directory_level_rows = payload["directory_level_rows"]
    file_rows = payload["file_rows"]
    tree_rows = payload["tree_rows"]
    exclusion_rows = payload["exclusion_rows"]

    (DATA_DIR / "loc_summary.json").write_text(json.dumps(summary, indent=2) + "\n")
    (DATA_DIR / "loc_by_directory.json").write_text(json.dumps(directory_level_rows, indent=2) + "\n")
    (DATA_DIR / "loc_by_file.json").write_text(json.dumps(file_rows, indent=2) + "\n")
    (DATA_DIR / "loc_tree.json").write_text(json.dumps(tree_rows, indent=2) + "\n")
    (DATA_DIR / "loc_exclusions.json").write_text(json.dumps(exclusion_rows, indent=2) + "\n")
    write_csv(DATA_DIR / "loc_by_extension.csv", extension_rows, ["name", "files", "physical_lines", "code_lines", "removed_lines", "code_percent"])
    write_csv(DATA_DIR / "loc_by_directory.csv", all_directory_rows, ["name", "level", "files", "physical_lines", "code_lines", "removed_lines", "code_percent"])
    write_csv(DATA_DIR / "loc_by_directory_levels_1_4.csv", directory_level_rows, ["name", "level", "files", "physical_lines", "code_lines", "removed_lines", "code_percent"])
    write_csv(DATA_DIR / "loc_by_file.csv", file_rows, ["name", "kind", "parent", "level", "files", "physical_lines", "code_lines", "removed_lines", "code_percent"])
    write_csv(DATA_DIR / "loc_tree.csv", tree_rows, ["name", "kind", "parent", "level", "files", "physical_lines", "code_lines", "removed_lines", "code_percent"])
    write_csv(DATA_DIR / "loc_exclusions.csv", exclusion_rows, ["name", "reason", "files", "physical_lines", "code_lines", "removed_lines", "code_percent"])


def html_rows(rows: list[dict[str, object]], include_level: bool = False, include_reason: bool = False) -> str:
    output = []
    for row in rows:
        name = escape(str(row["name"]))
        if include_level:
            select_cell = f'<td class="select-cell"><input type="checkbox" class="dir-check" data-dir="{name}" aria-label="Select {name}"></td>'
            level_cell = f'<td class="num">{row["level"]}</td>'
        else:
            select_cell = ""
            level_cell = ""
        reason_cell = f'<td>{escape(str(row.get("reason", "")))}</td>' if include_reason else ""
        output.append(
            "<tr>"
            f"{select_cell}"
            f"<td>{name}</td>"
            f"{reason_cell}"
            f"{level_cell}"
            f"<td class=\"num\">{fmt(int(row['files']))}</td>"
            f"<td class=\"num\">{fmt(int(row['physical_lines']))}</td>"
            f"<td class=\"num\">{fmt(int(row['code_lines']))}</td>"
            f"<td class=\"num\">{fmt(int(row['removed_lines']))}</td>"
            f"<td class=\"num\">{pct(float(row['code_percent']))}</td>"
            "</tr>"
        )
    return "\n".join(output)


def tree_html_rows(rows: list[dict[str, object]]) -> str:
    output = []
    for row in rows:
        name = escape(str(row["name"]), quote=True)
        kind = escape(str(row["kind"]), quote=True)
        parent = escape(str(row["parent"]), quote=True)
        level = int(row["level"])
        label = Path(str(row["name"])).name
        indent = max(0, level - 1) * 18
        initial_style = '' if level == 1 else ' style="display: none"'
        output.append(
          f'<tr data-name="{name}" data-parent="{parent}" data-kind="{kind}" data-level="{level}"{initial_style}>'
            f'<td class="select-cell"><input type="checkbox" class="tree-check" data-name="{name}" aria-label="Select {name}"></td>'
            f'<td><div class="tree-name" style="padding-left: {indent}px"><button type="button" class="tree-toggle" aria-label="Expand {name}">+</button><span class="kind-badge">{kind}</span><span title="{name}">{escape(label)}</span></div></td>'
            f'<td class="num">{level}</td>'
            f'<td class="num">{fmt(int(row["files"]))}</td>'
            f'<td class="num">{fmt(int(row["physical_lines"]))}</td>'
            f'<td class="num">{fmt(int(row["code_lines"]))}</td>'
            f'<td class="num">{fmt(int(row["removed_lines"]))}</td>'
            f'<td class="num">{pct(float(row["code_percent"]))}</td>'
            "</tr>"
        )
    return "\n".join(output)


def write_html(payload: dict[str, object]) -> None:
    summary = payload["summary"]
    totals = summary["totals"]
    excluded_totals = summary["excluded_totals"]
    extension_rows = payload["extension_rows"]
    directory_rows = payload["directory_level_rows"]
    tree_rows = payload["tree_rows"]
    exclusion_rows = payload["exclusion_rows"]
    tree_data_json = json.dumps(tree_rows, separators=(",", ":"))
    totals_json = json.dumps(totals, separators=(",", ":"))
    total_code = int(totals["code_lines"])
    c_only = sum(int(row["code_lines"]) for row in extension_rows if row["name"] in {".c", ".h"})
    cpp_family = total_code - c_only
    code_percent = float(totals["code_percent"])
    removed_percent = 100.0 - code_percent
    excluded_paths_text = ", ".join(escape(path) for path in summary["excluded_paths"])
    exclusion_total_row = (
        "<tr class=\"total-row\">"
        "<td><strong>Total (all exclusions)</strong></td>"
        "<td></td>"
        f"<td class=\"num\"><strong>{fmt(int(excluded_totals['files']))}</strong></td>"
        f"<td class=\"num\"><strong>{fmt(int(excluded_totals['physical_lines']))}</strong></td>"
        f"<td class=\"num\"><strong>{fmt(int(excluded_totals['code_lines']))}</strong></td>"
        f"<td class=\"num\"><strong>{fmt(int(excluded_totals['removed_lines']))}</strong></td>"
        f"<td class=\"num\"><strong>{pct(float(excluded_totals['code_percent']))}</strong></td>"
        "</tr>"
    )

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
    .filters {{ display: grid; grid-template-columns: minmax(220px, 1fr) 150px 150px 160px 210px; gap: 10px; margin-bottom: 12px; }}
    .filters input, .filters select {{ width: 100%; min-height: 36px; border: 1px solid var(--line); border-radius: 7px; padding: 7px 9px; font: inherit; color: var(--ink); background: #fff; }}
    .table-actions {{ display: flex; flex-wrap: wrap; gap: 8px; margin-bottom: 12px; }}
    .table-actions button {{ min-height: 34px; border: 1px solid var(--line); border-radius: 7px; background: #fbfdff; color: var(--navy); font: inherit; font-weight: 800; padding: 7px 10px; cursor: pointer; }}
    table {{ width: 100%; border-collapse: collapse; font-size: 13px; }}
    th {{ background: var(--navy); color: #fff; text-align: left; font-weight: 800; white-space: nowrap; }}
    th, td {{ padding: 10px 12px; border-bottom: 1px solid var(--line); vertical-align: top; }}
    tbody tr:nth-child(even) td {{ background: #fbfdff; }}
    tbody tr:last-child td {{ border-bottom: 0; }}
    tfoot td {{ background: #f7fbff; border-top: 2px solid var(--navy); color: var(--navy); }}
    tr.total-row td {{ font-variant-numeric: tabular-nums; }}
    td.num, th.num {{ text-align: right; font-variant-numeric: tabular-nums; }}
    .select-cell {{ width: 44px; text-align: center; }}
    .tree-check {{ width: 16px; height: 16px; cursor: pointer; }}
    .tree-name {{ display: flex; align-items: center; gap: 7px; min-width: 260px; }}
    .tree-toggle {{ width: 22px; height: 22px; border: 1px solid var(--line); border-radius: 5px; background: #fff; color: var(--navy); font: inherit; font-weight: 900; line-height: 18px; cursor: pointer; }}
    .tree-toggle.empty {{ visibility: hidden; }}
    .kind-badge {{ min-width: 34px; padding: 2px 6px; border-radius: 999px; background: #edf3f9; color: var(--muted); font-size: 10px; font-weight: 900; text-transform: uppercase; text-align: center; }}
    tr[data-kind="file"] .kind-badge {{ background: #fff4d8; color: #76550d; }}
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
          <div class=\"callout\">Primary scope is first-party C-family source. Vendored third-party SDKs/crypto, legacy non-Bazel modules, and test trees are moved to Exclusion Data ({fmt(int(excluded_totals['code_lines']))} excluded code LOC).</div>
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
        <h2>Directory Filter Data</h2>
        <div class=\"section-body\">
          <p class=\"note\">These project-local exports preserve directory levels and cumulative parent totals.</p>
          <div class=\"data-links\">
            <a href=\"data/loc_by_directory.csv\">Full directory CSV</a>
            <a href=\"data/loc_by_directory_levels_1_4.csv\">Levels 1-4 CSV</a>
            <a href=\"data/loc_by_directory.json\">Levels 1-4 JSON</a>
            <a href=\"data/loc_tree.csv\">Tree CSV</a>
            <a href=\"data/loc_tree.json\">Tree JSON</a>
            <a href=\"data/loc_by_file.csv\">File CSV</a>
            <a href=\"data/loc_by_file.json\">File JSON</a>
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
          <div class=\"example\"><strong>Select a directory branch</strong><p>Expand <code>Xpix</code>, then <code>pix</code>, then <code>cmd</code>. Checking a directory uses that directory rollup for adjusted totals.</p></div>
          <div class=\"example\"><strong>Select individual files</strong><p>Search for a file such as <code>nat.c</code> or expand its parent folders, then check the file row. File selections can be combined with directory selections.</p></div>
        </div>
      </section>

      <section>
        <h2>Directory Rollup Explorer</h2>
        <div class=\"section-body\">
          <div class=\"callout\">Directory rows are cumulative. File rows are selectable leaves. Adjusted totals count parent/child overlaps once.</div>
          <div class=\"filters\">
            <input id=\"dirSearch\" type=\"search\" placeholder=\"Filter path, for example Xpix/pix/cmd or nat.c\">
            <select id=\"kindFilter\"><option value=\"\">Directories and files</option><option value=\"dir\">Directories only</option><option value=\"file\">Files only</option></select>
            <select id=\"levelFilter\"><option value=\"\">All levels</option><option value=\"1\">Level 1</option><option value=\"2\">Level 2</option><option value=\"3\">Level 3</option><option value=\"4\">Level 4</option><option value=\"5\">Level 5</option><option value=\"6\">Level 6</option></select>
            <select id=\"minCodeFilter\"><option value=\"0\">Any size</option><option value=\"10000\">10K+ code LOC</option><option value=\"100000\">100K+ code LOC</option><option value=\"500000\">500K+ code LOC</option><option value=\"1000000\">1M+ code LOC</option></select>
            <select id=\"modelMode\"><option value=\"exclude\">Exclude checked directories</option><option value=\"include\">Include only checked directories</option></select>
          </div>
          <div class=\"table-actions\"><button type=\"button\" id=\"clearChecked\">Clear checked</button><button type=\"button\" id=\"expandAll\">Expand all visible</button><button type=\"button\" id=\"collapseAll\">Collapse all</button><button type=\"button\" id=\"checkVisible\">Check visible rows</button></div>
          <div class=\"callout\" id=\"modelSummary\">No directories checked. Totals show the full scanned scope.</div>
          <table id=\"directoryTable\">
            <thead><tr><th class=\"select-cell\">Use</th><th>Path</th><th class=\"num\">Level</th><th class=\"num\">Files</th><th class=\"num\">Physical Lines</th><th class=\"num\">Code Lines</th><th class=\"num\">Removed</th><th class=\"num\">Code %</th></tr></thead>
            <tbody>{tree_html_rows(tree_rows)}</tbody>
          </table>
        </div>
      </section>

      <section>
        <h2>Scope And Method</h2>
        <div class=\"section-body method\">
          <p class=\"note\">Scope includes C-family regular files under {escape(str(summary['root']))}. General exclusions: .git, bazel-* and obj-* output directories, unit-test/unit_test/unittest trees, flashpoint_analysis, and loc_analysis. Audited path exclusions: {excluded_paths_text}. Symlinked source files are excluded to match find -type f behavior.</p>
          <p class=\"note\">The code-line counter removes blank lines, // comments, and C-style /* ... */ block comments before counting lines with remaining non-whitespace content. It is an engineering LOC estimate, not a compiler AST metric.</p>
          <code>python3 loc_analysis/generate_loc_report.py</code>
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
          <thead><tr><th>Exclusion Rule</th><th>Reason</th><th class=\"num\">Files</th><th class=\"num\">Physical Lines</th><th class=\"num\">Code Lines</th><th class=\"num\">Removed Comments / Blank</th><th class=\"num\">Code %</th></tr></thead>
          <tbody>{html_rows(exclusion_rows, include_reason=True)}</tbody>
          <tfoot>{exclusion_total_row}</tfoot>
        </table>
      </section>
    </div>
  </main>
  <script>
    const LOC_TOTALS = {totals_json};
    const TREE_DATA = {tree_data_json};
    const rows = Array.from(document.querySelectorAll('#directoryTable tbody tr'));
    const checks = Array.from(document.querySelectorAll('.tree-check'));
    const search = document.getElementById('dirSearch');
    const kindFilter = document.getElementById('kindFilter');
    const level = document.getElementById('levelFilter');
    const minCode = document.getElementById('minCodeFilter');
    const modelMode = document.getElementById('modelMode');
    const modelSummary = document.getElementById('modelSummary');
    const numberFormat = new Intl.NumberFormat('en-US');
    const pctFormat = new Intl.NumberFormat('en-US', {{ minimumFractionDigits: 1, maximumFractionDigits: 1 }});
    if ('scrollRestoration' in history) history.scrollRestoration = 'manual';
    const rowByName = new Map(TREE_DATA.map(row => [row.name, row]));
    const htmlRowByName = new Map(rows.map(row => [row.dataset.name, row]));
    const childrenByParent = new Map();
    const expanded = new Set();
    TREE_DATA.forEach(row => {{
      if (!childrenByParent.has(row.parent)) childrenByParent.set(row.parent, []);
      childrenByParent.get(row.parent).push(row.name);
    }});

    function numeric(text) {{ return Number(text.replace(/[^0-9.]/g, '')) || 0; }}
    function isChildPath(child, parent) {{ return child !== parent && child.startsWith(`${{parent}}/`); }}
    function checkedNames() {{ return checks.filter(check => check.checked).map(check => check.dataset.name); }}
    function normalizedSelection(names) {{
      const sorted = [...new Set(names)].sort((left, right) => left.length - right.length || left.localeCompare(right));
      return sorted.filter((name, index) => !sorted.slice(0, index).some(parent => isChildPath(name, parent)));
    }}
    function selectedRows() {{ return normalizedSelection(checkedNames()).map(name => rowByName.get(name)).filter(Boolean); }}
    function ancestors(name) {{
      const result = [];
      let parent = rowByName.get(name)?.parent || '';
      while (parent) {{
        result.push(parent);
        parent = rowByName.get(parent)?.parent || '';
      }}
      return result;
    }}
    function pathOpen(name) {{ return ancestors(name).every(parent => expanded.has(parent)); }}
    function hasChildren(name) {{ return childrenByParent.has(name); }}
    function checkForName(name) {{ return htmlRowByName.get(name)?.querySelector('.tree-check') || null; }}
    function descendants(name) {{
      const result = [];
      const stack = [...(childrenByParent.get(name) || [])];
      while (stack.length) {{
        const child = stack.shift();
        result.push(child);
        stack.push(...(childrenByParent.get(child) || []));
      }}
      return result;
    }}
    function updateAncestorStates(name) {{
      ancestors(name).forEach(parent => {{
        const parentCheck = checkForName(parent);
        const childNames = childrenByParent.get(parent) || [];
        const childChecks = childNames.map(checkForName).filter(Boolean);
        if (!parentCheck || !childChecks.length) return;
        const allChecked = childChecks.every(check => check.checked && !check.indeterminate);
        const someChecked = childChecks.some(check => check.checked || check.indeterminate);
        parentCheck.checked = allChecked;
        parentCheck.indeterminate = !allChecked && someChecked;
      }});
    }}
    function setCheckedCascade(name, checked) {{
      [name, ...descendants(name)].forEach(childName => {{
        const check = checkForName(childName);
        if (check) {{
          check.checked = checked;
          check.indeterminate = false;
        }}
      }});
      updateAncestorStates(name);
      updateTotals();
    }}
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
      document.getElementById('metricCodeNote').textContent = selected.length ? 'Adjusted by checked tree rows.' : 'Non-comment, non-blank C-family lines.';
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
        modelSummary.textContent = includeMode ? 'Include mode: check directory or file rows to build an included LOC total.' : 'No directories or files checked. Totals show the full scanned scope.';
        return;
      }}
      const selectedText = selected.map(row => row.name).join(', ');
      const modeText = includeMode ? 'Including only' : 'Excluding';
      modelSummary.textContent = `${{modeText}} ${{selected.length}} non-overlapping row${{selected.length === 1 ? '' : 's'}}: ${{selectedText}}. Adjusted code LOC: ${{numberFormat.format(Math.max(0, adjusted.code_lines))}}.`;
    }}
    function applyFilters() {{
      const query = search.value.trim().toLowerCase();
      const wantedKind = kindFilter.value;
      const wantedLevel = level.value;
      const wantedMin = Number(minCode.value);
      const matchingNames = new Set();
      if (query) {{
        TREE_DATA.forEach(row => {{
          if (row.name.toLowerCase().includes(query)) {{
            matchingNames.add(row.name);
            ancestors(row.name).forEach(parent => matchingNames.add(parent));
          }}
        }});
      }}
      rows.forEach(row => {{
        const name = row.dataset.name;
        const rowKind = row.dataset.kind;
        const rowLevel = row.dataset.level;
        const cells = row.children;
        const codeLines = numeric(cells[5].textContent);
        const hierarchyVisible = query ? matchingNames.has(name) : rowLevel === '1' || pathOpen(name);
        const visible = hierarchyVisible && (!wantedKind || rowKind === wantedKind) && (!wantedLevel || rowLevel === wantedLevel) && codeLines >= wantedMin;
        row.style.display = visible ? '' : 'none';
        const toggle = row.querySelector('.tree-toggle');
        if (toggle) {{
          toggle.classList.toggle('empty', !hasChildren(name));
          toggle.textContent = expanded.has(name) ? '-' : '+';
        }}
      }});
    }}
    rows.forEach(row => {{
      const toggle = row.querySelector('.tree-toggle');
      const treeName = row.querySelector('.tree-name');
      const toggleRow = () => {{
        const name = row.dataset.name;
        if (!hasChildren(name)) return;
        if (expanded.has(name)) expanded.delete(name); else expanded.add(name);
        applyFilters();
      }};
      if (toggle) toggle.addEventListener('click', event => {{ event.stopPropagation(); toggleRow(); }});
      if (treeName) treeName.addEventListener('click', toggleRow);
    }});
    checks.forEach(check => check.addEventListener('change', event => setCheckedCascade(event.target.dataset.name, event.target.checked)));
    [search, kindFilter, level, minCode].forEach(input => input.addEventListener('input', applyFilters));
    modelMode.addEventListener('change', updateTotals);
    document.getElementById('clearChecked').addEventListener('click', () => {{
      checks.forEach(check => {{ check.checked = false; check.indeterminate = false; }});
      updateTotals();
    }});
    document.getElementById('expandAll').addEventListener('click', () => {{
      rows.filter(row => row.style.display !== 'none').forEach(row => {{
        if (hasChildren(row.dataset.name)) expanded.add(row.dataset.name);
      }});
      applyFilters();
    }});
    document.getElementById('collapseAll').addEventListener('click', () => {{
      expanded.clear();
      applyFilters();
    }});
    document.getElementById('checkVisible').addEventListener('click', () => {{
      rows.filter(row => row.style.display !== 'none').forEach(row => {{
        setCheckedCascade(row.dataset.name, true);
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
    total, by_extension, by_directory, by_exclusion, by_file = build_data()
    payload = make_payload(total, by_extension, by_directory, by_exclusion, by_file)
    write_data_files(payload)
    write_html(payload)
    print(f"Generated {OUT_DIR / 'index.html'}")
    print(f"Generated data files under {DATA_DIR}")
    print(f"Files: {total.files:,}")
    print(f"Physical LOC: {total.physical_lines:,}")
    print(f"Code LOC: {total.code_lines:,}")


if __name__ == "__main__":
    main()
