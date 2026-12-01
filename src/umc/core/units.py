"""Human-readable sizes, using 1 MB = 1,000,000 bytes everywhere in UMC.

Decimal units match --size (25MB means 25,000,000 bytes), macOS Finder and
most websites' upload limits.
"""


def format_size(num_bytes: int) -> str:
    """Return a size such as '512 B', '84.12 KB', '2.36 MB' or '1.20 GB'."""
    size = float(num_bytes)

    for unit in ("B", "KB", "MB"):
        if size < 1000:
            return f"{size:.0f} {unit}" if unit == "B" else f"{size:.2f} {unit}"
        size /= 1000

    return f"{size:.2f} GB"


def size_change(before: int, after: int) -> str:
    """'49.73 MB → 12.10 MB (−76%)'."""
    text = f"{format_size(before)} → {format_size(after)}"

    if before > 0:
        percent = round((after - before) / before * 100)
        sign = "+" if percent > 0 else "−" if percent < 0 else "±"
        text += f" ({sign}{abs(percent)}%)"

    return text
