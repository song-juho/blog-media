#!/usr/bin/env python3
"""
Permanent Anti-Recurrence Media Guard for song-juho/blog-media (Wave Z-Fix-6).

HARD-FAILS (exit 2) when:
  1. ANY image (.webp/.png/.jpg/.jpeg) anywhere in blog-media exceeds 150 KiB (153,600 bytes).
  2. ANY newly staged / pushed / checked image shares an identical MD5 hash with
     another image in blog-media (prevents accidental photo copy-paste duplicates).

Usage:
  python verify_blog_media.py                 # Global <=150 KiB check
  python verify_blog_media.py --staged        # Used by .git/hooks/pre-commit
  python verify_blog_media.py --pre-push      # Used by .git/hooks/pre-push (reads stdin refs)
  python verify_blog_media.py --paths a.webp  # Check global size + duplicate MD5 for given paths
  python verify_blog_media.py --check-all-dups # Check global size + ALL repo duplicate MD5s
"""
from __future__ import annotations

import argparse
import collections
import hashlib
import json
import pathlib
import subprocess
import sys
from typing import Any

MAX_IMAGE_BYTES = 150 * 1024  # 153,600 bytes (150 KiB)
IMAGE_EXTENSIONS = frozenset({".webp", ".png", ".jpg", ".jpeg"})
ZERO_SHA = "0" * 40


def file_md5(path: pathlib.Path) -> str:
    h = hashlib.md5()
    with path.open("rb") as f:
        for chunk in iter(lambda: f.read(65536), b""):
            h.update(chunk)
    return h.hexdigest()


def norm_rel(path: pathlib.Path, repo_root: pathlib.Path) -> str:
    return path.resolve().relative_to(repo_root.resolve()).as_posix()


def iter_image_files(repo_root: pathlib.Path) -> list[pathlib.Path]:
    root = repo_root.resolve()
    out: list[pathlib.Path] = []
    for p in root.rglob("*"):
        if ".git" in p.parts:
            continue
        if p.is_file() and p.suffix.lower() in IMAGE_EXTENSIONS:
            out.append(p)
    out.sort()
    return out


def check_all_sizes(
    repo_root: pathlib.Path,
    max_bytes: int = MAX_IMAGE_BYTES,
) -> tuple[int, list[dict[str, Any]]]:
    root = repo_root.resolve()
    images = iter_image_files(root)
    oversized: list[dict[str, Any]] = []
    for p in images:
        sz = p.stat().st_size
        if sz > max_bytes:
            oversized.append({
                "path": norm_rel(p, root),
                "bytes": sz,
                "kib": round(sz / 1024.0, 2),
                "limit_bytes": max_bytes,
            })
    return len(images), oversized


def build_md5_index(repo_root: pathlib.Path) -> tuple[dict[str, str], dict[str, list[str]]]:
    root = repo_root.resolve()
    path_to_md5: dict[str, str] = {}
    md5_to_paths: dict[str, list[str]] = collections.defaultdict(list)
    for p in iter_image_files(root):
        rel = norm_rel(p, root)
        digest = file_md5(p)
        path_to_md5[rel] = digest
        md5_to_paths[digest].append(rel)
    return path_to_md5, dict(md5_to_paths)


def check_duplicate_md5s(
    repo_root: pathlib.Path,
    candidate_paths: list[str] | None = None,
    check_all: bool = False,
) -> list[dict[str, Any]]:
    root = repo_root.resolve()
    path_to_md5, md5_to_paths = build_md5_index(root)
    violations: list[dict[str, Any]] = []

    if check_all:
        for digest, paths in sorted(md5_to_paths.items()):
            if len(paths) > 1:
                violations.append({
                    "md5": digest,
                    "count": len(paths),
                    "paths": sorted(paths),
                })
        return violations

    if not candidate_paths:
        return []

    seen: set[str] = set()
    for raw in candidate_paths:
        p = pathlib.Path(raw)
        if not p.is_absolute():
            p = (root / p).resolve()
        else:
            p = p.resolve()
        if not p.is_file() or p.suffix.lower() not in IMAGE_EXTENSIONS:
            continue
        try:
            rel = norm_rel(p, root)
        except ValueError:
            continue
        if rel in seen:
            continue
        seen.add(rel)

        digest = path_to_md5.get(rel) or file_md5(p)
        others = sorted(other for other in md5_to_paths.get(digest, []) if other != rel)
        if others:
            violations.append({
                "path": rel,
                "md5": digest,
                "bytes": p.stat().st_size,
                "duplicates": others,
            })
    return violations


def _git_name_only(repo_root: pathlib.Path, args: list[str]) -> list[str]:
    proc = subprocess.run(
        ["git", "-C", str(repo_root), *args],
        capture_output=True,
        check=False,
    )
    if proc.returncode != 0:
        return []
    raw_items = [x for x in proc.stdout.decode("utf-8", errors="replace").split("\0") if x]
    return [
        item for item in raw_items
        if pathlib.Path(item).suffix.lower() in IMAGE_EXTENSIONS
    ]


def get_staged_images(repo_root: pathlib.Path) -> list[str]:
    return _git_name_only(
        repo_root,
        ["diff", "--cached", "--diff-filter=ACMR", "--name-only", "-z"],
    )


def get_push_images(repo_root: pathlib.Path, stdin_lines: list[str]) -> list[str]:
    files: set[str] = set()
    for line in stdin_lines:
        parts = line.strip().split()
        if len(parts) < 4:
            continue
        _local_ref, local_sha, _remote_ref, remote_sha = parts[:4]
        if local_sha == ZERO_SHA:
            continue
        if remote_sha == ZERO_SHA:
            # New branch push: check files in commits not reachable from any remote ref
            items = _git_name_only(
                repo_root,
                ["diff-tree", "--no-commit-id", "--name-only", "-r", "--diff-filter=ACMR", "-z", local_sha],
            )
        else:
            items = _git_name_only(
                repo_root,
                ["diff", "--diff-filter=ACMR", "--name-only", "-z", f"{remote_sha}..{local_sha}"],
            )
        files.update(items)
    return sorted(files)


def verify_repo(
    repo_root: pathlib.Path,
    max_bytes: int = MAX_IMAGE_BYTES,
    candidate_paths: list[str] | None = None,
    check_all_dups: bool = False,
) -> dict[str, Any]:
    total_images, oversized = check_all_sizes(repo_root, max_bytes=max_bytes)
    dup_violations = check_duplicate_md5s(
        repo_root,
        candidate_paths=candidate_paths,
        check_all=check_all_dups,
    )
    passed = (len(oversized) == 0) and (len(dup_violations) == 0)
    return {
        "repo": str(repo_root.resolve()),
        "total_images": total_images,
        "max_bytes": max_bytes,
        "oversized_count": len(oversized),
        "oversized": oversized,
        "checked_candidates_count": len(candidate_paths or []),
        "duplicate_md5_violations_count": len(dup_violations),
        "duplicate_md5_violations": dup_violations,
        "passed": passed,
    }


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description="Verify blog-media <=150 KiB and no duplicate-MD5 images")
    ap.add_argument("--repo", type=pathlib.Path, default=pathlib.Path(__file__).resolve().parent)
    ap.add_argument("--max-bytes", type=int, default=MAX_IMAGE_BYTES)
    ap.add_argument("--staged", action="store_true", help="Check staged git images for duplicate MD5")
    ap.add_argument("--pre-push", action="store_true", help="Read git pre-push refs from stdin")
    ap.add_argument("--paths", nargs="*", default=[], help="Explicit image paths to check for duplicate MD5")
    ap.add_argument("--check-all-dups", action="store_true", help="Flag ALL duplicate MD5 groups across repo")
    ap.add_argument("--json", action="store_true", help="Output JSON report")
    args = ap.parse_args(argv)

    candidates: list[str] = list(args.paths)
    if args.staged:
        candidates.extend(get_staged_images(args.repo))
    if args.pre_push:
        stdin_lines = sys.stdin.read().splitlines() if not sys.stdin.isatty() else []
        candidates.extend(get_push_images(args.repo, stdin_lines))

    report = verify_repo(
        repo_root=args.repo,
        max_bytes=args.max_bytes,
        candidate_paths=candidates,
        check_all_dups=args.check_all_dups,
    )

    if args.json:
        print(json.dumps(report, ensure_ascii=False, indent=2))
    else:
        status = "PASS" if report["passed"] else "FAIL"
        print(
            f"[verify_blog_media] {status} | images={report['total_images']} | "
            f"oversized(>{report['max_bytes']}B)={report['oversized_count']} | "
            f"dup_md5={report['duplicate_md5_violations_count']} "
            f"(checked={report['checked_candidates_count']})"
        )
        for item in report["oversized"]:
            print(f"  FAIL [>150KB] {item['path']} = {item['bytes']:,} B ({item['kib']} KiB > 150.00 KiB)")
        for item in report["duplicate_md5_violations"]:
            if "path" in item:
                dups_preview = ", ".join(item["duplicates"][:5])
                extra = f" (+{len(item['duplicates']) - 5} more)" if len(item["duplicates"]) > 5 else ""
                print(
                    f"  FAIL [DUP-MD5] {item['path']} (md5={item['md5'][:12]}) "
                    f"matches existing image(s): {dups_preview}{extra}"
                )
            else:
                print(f"  FAIL [DUP-MD5-GROUP] md5={item['md5'][:12]} ({item['count']} files): {item['paths'][:5]}")

    return 0 if report["passed"] else 2


if __name__ == "__main__":
    if hasattr(sys.stdout, "reconfigure"):
        sys.stdout.reconfigure(encoding="utf-8")  # type: ignore[union-attr]
    raise SystemExit(main())
