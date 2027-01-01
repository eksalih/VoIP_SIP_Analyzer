"""
Roles and permissions (v2.3.0).

  admin       everything (users, settings, deletion)
  supervisor  all calls, play and download recordings, upload/analyse captures. An admin can limit a
              supervisor to some departments (then only those extensions, no uploads or global pages)
              and decide per supervisor whether they may listen to live calls.
  user        only calls involving their own extensions; may play (not download) those recordings

A role is just a set of permissions, so adding a role or moving a permission is a one-line change.
"""
from fastapi import HTTPException
from sqlalchemy import false, or_

from app.models.call import Call

ROLE_PERMISSIONS: dict[str, set[str]] = {
    "admin": {"*"},
    "supervisor": {"calls.view_all", "recordings.play", "recordings.download", "analysis.use", "alerts.view"},
    "user": {"calls.view_own", "recordings.play"},
}


def effective_permissions(user) -> set[str]:
    """What this person may do: their role, adjusted for department limits and the live-listening switch."""
    perms = set(ROLE_PERMISSIONS.get(user.role, set()))
    if user.role == "supervisor":
        if getattr(user, "can_listen", False):
            perms.add("calls.listen")
        if user.is_dept_scoped:
            perms -= {"calls.view_all", "analysis.use"}
            perms.add("calls.view_own")
    if getattr(user, "is_api_token", False):                       # keys read data only; recordings need an explicit yes
        perms -= {"analysis.use", "calls.listen"}
        if not getattr(user, "token_recordings", False):
            perms -= {"recordings.play", "recordings.download"}
    return perms


def has_permission(user, permission: str) -> bool:
    perms = effective_permissions(user)
    return "*" in perms or permission in perms


async def attach_scope(db, user) -> None:
    """Load the extensions of a department supervisor's departments onto the user object (once per request)."""
    if not user.is_dept_scoped:
        return
    from sqlalchemy import select
    from app.models.department import Department
    rows = (await db.execute(select(Department).where(Department.id.in_(user.department_id_list)))).scalars().all()
    user.dept_extensions = sorted({e for d in rows for e in d.extension_list})


def call_scope(user):
    """
    SQL condition limiting calls to what the user may see, or None for no limit.
    Raises 403 for a role that may not view calls at all.
    """
    if has_permission(user, "calls.view_all"):
        return None
    if has_permission(user, "calls.view_own"):
        exts = user.visible_extensions
        return or_(Call.caller.in_(exts), Call.called.in_(exts)) if exts else false()
    raise HTTPException(status_code=403, detail="Not allowed to view calls")


def can_access_call(user, call: Call) -> bool:
    if has_permission(user, "calls.view_all"):
        return True
    if has_permission(user, "calls.view_own"):
        exts = set(user.visible_extensions)
        return call.caller in exts or call.called in exts
    return False
