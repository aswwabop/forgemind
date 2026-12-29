#!/usr/bin/env python3
"""Build and validate the Agensi skill zip from skill/forgemind/.

Checks mirror the marketplace rules we can verify locally: SKILL.md
frontmatter (name + description), no external links in listing text,
no secret-shaped strings, no caches, size/file-count limits.
"""
import re
import sys
import zipfile
from pathlib import Path

ROOT = Path(__file__).resolve().parents[1]
SKILL = ROOT / "skill" / "forgemind"
OUT = ROOT / "dist" / "forgemind-skill.zip"
SECRET = re.compile(r"(sk-[A-Za-z0-9]{16,}|ghp_[A-Za-z0-9]{16,}|AKIA[0-9A-Z]{16}|-----BEGIN [A-Z ]*PRIVATE KEY-----)")


def validate(files):
    errors = []
    names = [f.relative_to(SKILL).as_posix() for f in files]
    if "SKILL.md" not in names:
        errors.append("SKILL.md missing at zip root")
    if len(files) > 100:
        errors.append(f"too many files: {len(files)} > 100")
    total = sum(f.stat().st_size for f in files)
    if total > 5 * 1024 * 1024:
        errors.append(f"bundle too large: {total} bytes > 5MB")
    for f in files:
        rel = f.relative_to(SKILL).as_posix()
        if "__pycache__" in rel or rel.endswith((".pyc", ".env", ".db")):
            errors.append(f"forbidden file in bundle: {rel}")
            continue
        text = f.read_text(encoding="utf-8", errors="strict")
        if SECRET.search(text):
            errors.append(f"secret-shaped string in {rel}")
        if "http://" in text or "https://" in text:
            errors.append(f"external link in {rel} (listing text must not link out)")
    skill_md = (SKILL / "SKILL.md").read_text(encoding="utf-8")
    m = re.match(r"^---\n(.*?)\n---\n", skill_md, re.S)
    if not m:
        errors.append("SKILL.md frontmatter missing")
    else:
        for field in ("name:", "description:"):
            if field not in m.group(1):
                errors.append(f"SKILL.md frontmatter missing {field}")
    return errors


def main():
    files = sorted(p for p in SKILL.rglob("*") if p.is_file())
    errors = validate(files)
    if errors:
        print("INVALID skill bundle:", file=sys.stderr)
        for e in errors:
            print(" -", e, file=sys.stderr)
        return 1
    OUT.parent.mkdir(exist_ok=True)
    with zipfile.ZipFile(OUT, "w", zipfile.ZIP_DEFLATED) as z:
        for f in files:
            info = zipfile.ZipInfo(f.relative_to(SKILL).as_posix(), date_time=(2026, 1, 1, 0, 0, 0))
            info.external_attr = 0o644 << 16
            z.writestr(info, f.read_bytes())
    print(f"OK {OUT} ({OUT.stat().st_size} bytes, {len(files)} files)")
    for f in files:
        print(" ", f.relative_to(SKILL).as_posix())
    return 0


if __name__ == "__main__":
    raise SystemExit(main())
