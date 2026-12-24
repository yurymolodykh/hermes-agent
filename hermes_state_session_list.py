"""Session-list page projection for ``SessionDB.list_sessions_rich``."""
from typing import Any


def session_unread(session_row: dict[str, Any]) -> bool:
    """Unread = a user-VISIBLE message postdates the ``last_read_at`` watermark (NULL = read).

    ``last_visible_message_at`` (carried by the list projections) is the newest row the
    transcript paints: a machine line — internal notification, ops-notify, cron summary,
    tool row, empty tool-call-only assistant row, or a bare ``touch_session_activity``
    heartbeat — advances ``last_active`` but must NOT raise the badge, or the owner opens
    the chat and sees nothing new (owner report 23.12). Rows from a projection without the
    column keep the historical raw-activity rule. ``last_read_at`` NULL = never tracked =
    read; 0 = explicit mark-unread (always unread).
    """
    last_read = session_row.get("last_read_at")
    if last_read is None:
        return False
    if float(last_read) == 0.0:
        return True  # explicit mark-unread stamp (0 = unread), not a watermark
    if "last_visible_message_at" in session_row:
        last_visible = session_row.get("last_visible_message_at")
        return last_visible is not None and float(last_visible) > float(last_read)
    last_active = session_row.get("last_active") or session_row.get("started_at")
    return float(last_active or 0) > float(last_read)


def project_compression_tips(db, sessions: list[dict[str, Any]], compact_rows: bool) -> list[dict[str, Any]]:
    """Replace each compression root's surfaced fields with its live tip's (root ``started_at`` kept
    for stable ordering), one batched query. ``_lineage_ids`` carries every chain id (a tile may
    hold a MIDDLE segment's id)."""
    chain_by_root: dict[str, list[str]] = {}  # only roots whose tip differs from themselves
    for s in sessions:
        if s.get("end_reason") == "compression":
            chain = db.get_compression_chain(s["id"])
            if chain and chain[-1] != s["id"]:
                chain_by_root[s["id"]] = chain
    tip_rows = (
        db._get_session_rich_rows_batch(
            {chain[-1] for chain in chain_by_root.values()}, compact_rows=compact_rows,
        ) if chain_by_root else {}
    )
    projected = []
    for s in sessions:
        chain = chain_by_root.get(s["id"])
        tip_row = tip_rows.get(chain[-1]) if chain else None
        if not tip_row:
            projected.append(s)
            continue
        merged = dict(s)
        for key in (
            "id", "ended_at", "end_reason", "message_count", "tool_call_count", "title", "last_active",
            "last_visible_message_at",
            "preview", "model", "system_prompt", "cwd", "git_branch", "git_repo_root",
        ):
            if key in tip_row:
                merged[key] = tip_row[key]
        if merged.get("title") is None:
            # The title is carried root->tip AFTER the publish transaction; a rotation cut off in
            # between leaves it on the ended root, and exact-title lookups (`hermes peer dm` ->
            # canonical "Bot Chat") must still see the lineage under its name (#106165).
            merged["title"] = s.get("title")
        merged["_lineage_root_id"] = s["id"]
        merged["_lineage_ids"] = chain
        # #121148: the projected row IS an automatic continuation, not a fresh conversation and
        # not a user branch. The server already classifies the edge (_COMPRESSION_CHILD_SQL) but
        # only ever used it to hide rows — surface the kind so clients can label the provenance
        # instead of rendering a sealed-and-rotated chat as a brand-new session.
        merged["continuation_kind"] = "compression"
        projected.append(merged)
    return projected
