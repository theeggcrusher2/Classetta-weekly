"""Human-readable formatting helpers."""

UNITS = ("B", "KiB", "MiB", "GiB", "TiB", "PiB")


def format_size(value) -> str:
    """Format a byte count with binary units (1024-based)."""
    if value is None:
        return ""
    number = float(value)
    for unit in UNITS:
        if abs(number) < 1024 or unit == UNITS[-1]:
            if unit == "B":
                return f"{int(number)} B"
            text = f"{number:.1f}".rstrip("0").rstrip(".")
            return f"{text} {unit}"
        number /= 1024
    return f"{number:.0f} PiB"
