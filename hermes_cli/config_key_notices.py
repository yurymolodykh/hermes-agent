"""Notices ``hermes config set`` prints for a key path the schema does not know."""

from __future__ import annotations

from typing import Optional

from hermes_cli.colors import Colors, color


def unknown_subkey_refusal(key: str, suggestion: Optional[str]) -> str:
    """The refusal for a known key given under the wrong prefix (``gateway.discord.foo``)."""
    lines = [
        color(
            f"✗ '{key}' is not a recognized config key — nothing was written.",
            Colors.RED,
        )
    ]
    if suggestion:
        lines.append(color(f"  Did you mean: {suggestion}", Colors.YELLOW))
    lines.append(
        color(
            "  (Custom top-level keys are supported; use --force to write this path anyway.)",
            Colors.DIM,
        )
    )
    return "\n".join(lines)


def print_unknown_key_notice(
    key: str, suggestion: Optional[str], *, top_level: bool
) -> None:
    """The post-write notice for a key the schema does not know: the value IS saved.

    ``top_level`` tells whether the env bridge covers it (custom top-level keys are bridged to the
    environment for skills/external tools; an unseeded nested path such as ``stt.provider`` is
    written but never bridged, so promising the bridge there would be a false promise)."""
    print(
        color(
            f"⚠ '{key}' is not a recognized config key — it was saved anyway, "
            "but Hermes may not read it.",
            Colors.YELLOW,
        )
    )
    if suggestion:
        print(color(f"  Did you mean: {suggestion}", Colors.YELLOW))
    if top_level:
        print(
            color(
                "  (Custom top-level keys are supported and bridged to the "
                "environment for skills/external tools. Use --force to skip "
                "this notice.)",
                Colors.DIM,
            )
        )
    else:
        print(color("  (Use --force to skip this notice.)", Colors.DIM))
