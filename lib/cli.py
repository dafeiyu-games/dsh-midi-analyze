#!/usr/bin/env python3
# -*- coding: utf-8 -*-
"""CLI for the upgraded MIDI analysis engine.

The default output is a compact batch summary.  ``--full`` keeps a readable
full report for one file, and ``--notes`` retains the old note dump for
debugging.  Full JSON/Markdown reports are written only when ``--out`` is
given; the DSH tool always supplies an output directory.
"""

import argparse
import json
import os
import sys

import analyzer as A
import assessment as S


def _print_json(value):
    print(json.dumps(value, ensure_ascii=False, indent=2))


def _resolve_manifest_entry(path):
    source = os.path.abspath(path)
    if not os.path.isfile(source):
        return None
    index = S.build_manifest_index(source, recursive=True)
    return index.get(S._norm_path(source))


def main(argv=None):
    parser = argparse.ArgumentParser(
        description="Analyze Standard MIDI Files with compact engineering-health summaries.")
    parser.add_argument("path", help="a .mid/.midi file or a directory")
    parser.add_argument("--json", action="store_true", help="emit machine-readable JSON")
    parser.add_argument("--brief", action="store_true", help="shorter summary lines (no report paths)")
    parser.add_argument("--full", action="store_true", help="full report for one file (keeps the old long report)")
    parser.add_argument("--notes", action="store_true", help="dump every note (debugging only, one file)")
    parser.add_argument("--out", help="write full per-file JSON/Markdown and summary files to this directory")
    parser.add_argument("--overwrite", action="store_true", help="reuse --out even when it is not empty")
    parser.add_argument("--top", type=int, default=10, help="ranking rows per group in stdout (default 10)")
    parser.add_argument("--no-recursive", action="store_true", help="scan only the given directory, not subfolders")
    parser.add_argument("--tool", action="store_true", help=argparse.SUPPRESS)
    args = parser.parse_args(argv)
    if args.top < 1:
        parser.error("--top must be at least 1")

    if args.notes:
        if os.path.isdir(args.path):
            parser.error("--notes accepts one file, not a directory")
        try:
            result = A.analyze(os.path.abspath(args.path))
            print(A.fmt_notes(result))
            return 0
        except Exception as error:
            print("error: %s" % error, file=sys.stderr)
            return 1

    source_is_file = os.path.isfile(args.path)
    if args.full and not source_is_file:
        parser.error("--full accepts one MIDI file; use --out for batch full reports")

    try:
        summary, records = S.run_batch(
            args.path,
            out_dir=args.out,
            overwrite=args.overwrite,
            recursive=not args.no_recursive,
        )
    except Exception as error:
        print("error: %s" % error, file=sys.stderr)
        return 2

    if args.full:
        first = records[0] if records else None
        if not first or first.get("result") is None:
            print("error: %s" % (first.get("error") if first else "no MIDI file"), file=sys.stderr)
            return 1
        result = first["result"]
        if args.json:
            _print_json(S._public(result))
        else:
            print(S.format_full_report(result))
        return 0 if result.get("status") != "fail" else 1

    if args.tool:
        _print_json(S.tool_payload(summary, top=args.top, brief=args.brief))
        return 0
    if args.json:
        _print_json(S.limit_summary(summary, args.top))
        return 0 if summary.get("failed", 0) == 0 else 1
    print(S.format_summary_text(
        summary,
        brief=args.brief,
        top=args.top,
    ))
    return 0 if summary.get("failed", 0) == 0 else 1


if __name__ == "__main__":
    raise SystemExit(main())
