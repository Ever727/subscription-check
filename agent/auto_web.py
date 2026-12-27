"""Bind UI choices to a preview. Web intent is the model's job, after consent."""

from urllib.parse import urlsplit

from web_tools import submitted_links


def prepare_scope(data, scope, message, *, demo=False, allow_web=True):
    """scope is normalized by storage.local._scope, never supplied verbatim.

    A manual grant and permission to *propose* research are different capabilities.
    No public search terms or authorized hosts are inferred from conversation text.
    """
    if not allow_web or demo:
        return {**scope, "web": False, "topics": [], "domains": []}
    if scope["web"]:
        links = [url for url in submitted_links(message) if urlsplit(url).hostname in scope["domains"]]
        return {**scope, "seed_links": links} if links else scope
    if data.get("auto_web") is not True:
        return scope
    return {**scope, "auto": True, "seed_links": submitted_links(message)}


def isolate_auto_history(session, params, scope):
    """Never carry the old selection across an explicit subscription change."""
    if not scope.get("auto") or params.get("mode", "normal") != "normal":
        return params
    old = session["tasks"][session["active_task"]]["scope"]
    if any(scope.get(k) and old.get(k) and scope[k].casefold() != old[k].casefold()
           for k in ("service", "region", "channel", "plan")):
        return {**params, "mode": "switch", "history_selection": [], "correction_selection": []}
    return params
