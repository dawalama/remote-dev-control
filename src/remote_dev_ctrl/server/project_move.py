"""Project and workstream reassignment shared by the CLI and HTTP API."""

from datetime import datetime

from .db.connection import get_db_manager
from .db.models import Project


def repair_channel_collection(
    db, channel_id: str, channel_coll: str | None, remaining_projects: list[dict]
) -> str:
    """Repairs a channel's collection_id based on remaining projects."""
    colls = [(p["collection_id"] or "general") for p in remaining_projects]
    if len(set(colls)) == 1:
        target_id = colls[0]
        db.execute("UPDATE channels SET collection_id = ? WHERE id = ?", (target_id, channel_id))
        return target_id

    current_coll = channel_coll or "general"
    if current_coll in colls:
        target_id = current_coll
        for p in remaining_projects:
            if (p["collection_id"] or "general") != target_id:
                db.execute(
                    "DELETE FROM channel_projects WHERE channel_id = ? AND project_id = ?",
                    (channel_id, p["id"]),
                )
        db.execute("UPDATE channels SET collection_id = ? WHERE id = ?", (target_id, channel_id))
        return target_id

    from collections import Counter

    counts = Counter(colls)
    sorted_colls = sorted(counts.keys(), key=lambda c: (-counts[c], c))
    target_id = sorted_colls[0]
    for p in remaining_projects:
        if (p["collection_id"] or "general") != target_id:
            db.execute(
                "DELETE FROM channel_projects WHERE channel_id = ? AND project_id = ?",
                (channel_id, p["id"]),
            )
    db.execute("UPDATE channels SET collection_id = ? WHERE id = ?", (target_id, channel_id))
    return target_id


def move_project_to_collection(db_proj: Project, dest_id: str) -> dict:
    """Move a project, repair workstream links, and reconcile knowledge pages."""
    channels_moved: list[str] = []
    links_dropped: list[str] = []
    repaired: list[str] = []
    session_dest: dict[str, str] = {}

    with get_db_manager().transaction("rdc") as db:
        ch_rows = db.execute(
            """SELECT c.id, c.type, c.collection_id FROM channels c
               JOIN channel_projects cp ON c.id = cp.channel_id
               WHERE cp.project_id = ?""",
            (db_proj.id,),
        ).fetchall()
        for ch in ch_rows:
            ch_id = ch["id"]
            ch_type = ch["type"]
            if ch_type == "system" or ch_id == "ch-system":
                db.execute(
                    "DELETE FROM channel_projects WHERE channel_id = ? AND project_id = ?",
                    (ch_id, db_proj.id),
                )
                continue

            repaired.append(ch_id)
            other_rows = db.execute(
                """SELECT p.id, p.collection_id FROM projects p
                   JOIN channel_projects cp ON cp.project_id = p.id
                   WHERE cp.channel_id = ? AND p.id != ?""",
                (ch_id, db_proj.id),
            ).fetchall()
            others = [{"id": r["id"], "collection_id": r["collection_id"]} for r in other_rows]
            if not others:
                db.execute("UPDATE channels SET collection_id = ? WHERE id = ?", (dest_id, ch_id))
                channels_moved.append(ch_id)
            else:
                db.execute(
                    "DELETE FROM channel_projects WHERE channel_id = ? AND project_id = ?",
                    (ch_id, db_proj.id),
                )
                links_dropped.append(ch_id)
                repair_channel_collection(db, ch_id, ch["collection_id"], others)

        session_ch_rows = db.execute(
            "SELECT DISTINCT channel_id FROM sessions "
            "WHERE project IN (?, ?) AND channel_id IS NOT NULL",
            (db_proj.name, db_proj.id),
        ).fetchall()
        for s_row in session_ch_rows:
            s_ch_id = s_row["channel_id"]
            if not s_ch_id or s_ch_id == "ch-system" or s_ch_id in repaired:
                continue
            ch_info = db.execute(
                "SELECT id, type, collection_id FROM channels WHERE id = ?", (s_ch_id,)
            ).fetchone()
            if not ch_info or ch_info["id"] == "ch-system" or ch_info["type"] == "system":
                continue

            linked_rows = db.execute(
                """SELECT p.id, p.collection_id FROM projects p
                   JOIN channel_projects cp ON cp.project_id = p.id
                   WHERE cp.channel_id = ?""",
                (s_ch_id,),
            ).fetchall()
            if not linked_rows:
                continue
            linked = [{"id": r["id"], "collection_id": r["collection_id"]} for r in linked_rows]
            session_dest[s_ch_id] = repair_channel_collection(
                db, s_ch_id, ch_info["collection_id"], linked
            )

        if db_proj.collection_id != dest_id:
            db.execute(
                "UPDATE projects SET collection_id = ?, updated_at = ? WHERE id = ?",
                (dest_id, datetime.now().isoformat(), db_proj.id),
            )

    knowledge_warning = None
    from .config import Config

    cfg = Config.load()
    if cfg.knowledge.enabled:
        from .knowledge_bridge import (
            forget_pending_workstream,
            move_pages,
            pending_workstream_ids,
            reconcile_workstream_page,
            remember_pending_workstream,
        )

        try:
            move_pages(db_proj.id, dest_id)
        except Exception:
            knowledge_warning = "pages_not_moved"

        # repaired and pending reconcile to the post-commit row
        pending = pending_workstream_ids(db_proj.id)
        reconcile_targets = list(repaired)
        for pid in pending:
            if pid not in reconcile_targets:
                reconcile_targets.append(pid)

        from .channel_manager import get_channel_manager

        ch_mgr = get_channel_manager()
        for ch_id in reconcile_targets:
            ch_obj = ch_mgr.get_channel(ch_id)
            if not ch_obj or ch_obj.id == "ch-system" or ch_obj.type == "system":
                forget_pending_workstream(db_proj.id, ch_id)
                continue
            current_coll = ch_obj.collection_id or "general"
            try:
                if reconcile_workstream_page(ch_id, current_coll):
                    forget_pending_workstream(db_proj.id, ch_id)
                else:
                    remember_pending_workstream(db_proj.id, ch_id)
                    knowledge_warning = "pages_not_moved"
            except Exception:
                remember_pending_workstream(db_proj.id, ch_id)
                knowledge_warning = "pages_not_moved"

        # session-only: the page follows the id repair stored, which is the committed row
        for ch_id, stored in session_dest.items():
            try:
                if reconcile_workstream_page(ch_id, stored):
                    forget_pending_workstream(db_proj.id, ch_id)
                else:
                    remember_pending_workstream(db_proj.id, ch_id)
                    knowledge_warning = "pages_not_moved"
            except Exception:
                remember_pending_workstream(db_proj.id, ch_id)
                knowledge_warning = "pages_not_moved"

    return {
        "success": True,
        "project": db_proj.name,
        "collection_id": dest_id,
        "channels_moved": channels_moved,
        "links_dropped": links_dropped,
        "knowledge_warning": knowledge_warning,
    }
