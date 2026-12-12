"""Streamlit UI for caseworkers (chat + feedback) and supervisors (approval queue).

    # terminal 1: python -m insurance_agent.mock_claims --port 9000
    # terminal 2: uvicorn serve:app --port 8080
    # terminal 3: BACKEND_URL=http://localhost:8080 streamlit run frontend/streamlit_app.py

Sign in with an API key in the sidebar (press "Sign in"). The backend tells the UI who the key belongs to; switching
to another key shows that user's own conversation. The key is kept in session state only (never written to
disk). Each user keeps their own conversation while the browser tab stays open (reloading the page starts over;
the runs themselves stay in the backend). With AUTH_DISABLED=true on the backend (local development only) the key can stay empty.
"""
import os
import sys

import requests
import streamlit as st

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
from ui_helpers import annotate_pending, build_history, display_text, error_message, message_from_response  # noqa: E402

BACKEND_URL = os.getenv("BACKEND_URL", "http://localhost:8080")
st.set_page_config(page_title="Coverage Assistant", page_icon="🏥", layout="centered")

st.session_state.setdefault("messages", [])
st.session_state.setdefault("feedback", {})       # run_id -> "up" | "down"
st.session_state.setdefault("flash", None)
st.session_state.setdefault("api_key", "")          # the key of the SIGNED-IN user (not just typed text)
st.session_state.setdefault("identity", None)       # {"user": ..., "role": ...} once signed in
st.session_state.setdefault("chats", {})            # user name -> that user's conversation (kept while the browser tab lives)


def api(method: str, path: str, **kw):
    return requests.request(method, f"{BACKEND_URL}{path}", headers={"X-API-Key": st.session_state.api_key},
                            timeout=60, **kw)


def detail(resp) -> str:
    try:
        return str(resp.json().get("detail", resp.text))
    except ValueError:
        return resp.text


def send_feedback(run_id: str, rating: str) -> None:
    """on_click callback: runs before the page reruns, so the click is never lost."""
    try:
        r = api("POST", "/v1/feedback", json={"run_id": run_id, "rating": rating})
        if r.ok:
            st.session_state.feedback[run_id] = rating
            st.session_state.flash = "Thanks for the feedback."
        else:
            st.session_state.flash = f"Feedback not saved: {detail(r)}"
    except requests.RequestException as exc:
        st.session_state.flash = f"Feedback not saved: {exc}"


def refresh_run(idx: int) -> None:
    """on_click callback: fetch the final state of a run that was waiting for approval."""
    m = st.session_state.messages[idx]
    try:
        r = api("GET", f"/v1/runs/{m['run_id']}")
    except requests.RequestException as exc:
        st.session_state.flash = f"Backend not reachable: {exc}"
        return
    if not r.ok:
        st.session_state.flash = f"Could not refresh: {detail(r)}"
        return
    data = r.json()
    if data.get("status") in ("pending_approval", "resuming", "running"):
        st.session_state.flash = "Still waiting for the supervisor."
        return
    st.session_state.messages[idx] = message_from_response(data)


def stash_current_chat() -> None:
    """Remember the active user's conversation so it is still there when they sign in again."""
    who = (st.session_state.identity or {}).get("user")
    if who:
        st.session_state.chats[who] = st.session_state.messages


def sign_in(key: str) -> None:
    """Ask the backend who this key belongs to. Only on success does the UI switch user. Each user has their own
    conversation: switching saves the current one and shows the new user's (empty the first time)."""
    key = key.strip()
    try:
        r = requests.get(f"{BACKEND_URL}/v1/me", headers={"X-API-Key": key}, timeout=10)
    except requests.RequestException as exc:
        st.session_state.flash = f"Backend not reachable: {exc}"
        return
    if not r.ok:
        st.session_state.flash = f"Sign-in failed: {detail(r)}"
        return
    who = r.json()
    stash_current_chat()
    st.session_state.api_key = key
    st.session_state.identity = who
    st.session_state.messages = st.session_state.chats.get(who["user"], [])
    st.session_state.flash = f"Signed in as {who['user']} ({who['role']})."


def sign_out() -> None:
    stash_current_chat()
    st.session_state.api_key = ""
    st.session_state.identity = None
    st.session_state.messages = []


identity = st.session_state.identity
with st.sidebar:
    st.header("Access")
    if identity:
        st.success(f"Signed in as **{identity['user']}** ({identity['role']})")
        if st.button("Sign out"):
            sign_out()
            st.rerun()
    else:
        st.warning("Not signed in")
    with st.form("signin", clear_on_submit=False):
        typed_key = st.text_input("API key", type="password",
                                  help="Paste a key and press Sign in (or Enter). Leave empty only if the backend "
                                       "runs with AUTH_DISABLED=true (local development).")
        if st.form_submit_button("Switch user" if identity else "Sign in", type="primary"):
            sign_in(typed_key)
            st.rerun()
    try:
        ok = requests.get(f"{BACKEND_URL}/health", timeout=3).ok
    except requests.RequestException:
        ok = False
    st.caption(f"Backend {BACKEND_URL}: {'🟢 reachable' if ok else '🔴 not reachable'}")
    st.caption("Demo corpus is synthetic. This tool does not replace advice from a qualified advisor.")
    if st.button("Clear conversation"):
        st.session_state.messages = []
        if identity:
            st.session_state.chats.pop(identity["user"], None)
        st.rerun()

if st.session_state.flash:
    st.toast(st.session_state.flash)
    st.session_state.flash = None

chat_tab, approvals_tab = st.tabs(["Ask", "Approvals (supervisors)"])

with chat_tab:
    if identity:
        st.caption(f"Chatting as **{identity['user']}** ({identity['role']})")
    else:
        st.info("Sign in with an API key in the sidebar to start.")
    st.caption("Ask about the policy documents or a claim (e.g. CLM-2026-0003). Supervisors: pending approval "
               "requests are in the **Approvals** tab, not in this chat.")
    for i, m in enumerate(st.session_state.messages):
        with st.chat_message(m["role"]):
            st.markdown(display_text(m))
            if m["role"] != "assistant" or m.get("error"):
                continue
            data = m.get("data", {})
            if m.get("pending"):
                st.button("Check approval status", key=f"refresh-{i}", on_click=refresh_run, args=(i,))
            elif data.get("run_id"):
                given = st.session_state.feedback.get(data["run_id"])
                c1, c2, _ = st.columns([1, 1, 8])
                c1.button("👍", key=f"up-{i}", on_click=send_feedback, args=(data["run_id"], "up"),
                          disabled=given is not None, type="primary" if given == "up" else "secondary")
                c2.button("👎", key=f"down-{i}", on_click=send_feedback, args=(data["run_id"], "down"),
                          disabled=given is not None, type="primary" if given == "down" else "secondary")
            if data.get("tool_calls"):
                with st.expander("How this answer was produced"):
                    for n, tc in enumerate(data["tool_calls"], 1):
                        st.markdown(f"**{n}. `{tc['tool']}`**: {tc.get('status')}, {tc.get('latency_ms')} ms")
                        st.json(tc.get("tool_input", {}))
                        st.text((tc.get("observation") or "")[:1500])
                    u = data.get("usage", {})
                    st.caption(f"{u.get('input_tokens', 0)} in / {u.get('output_tokens', 0)} out tokens · "
                               f"{data.get('latency_ms')} ms · trace `{data.get('trace_id')}`")

    if question := st.chat_input("e.g. What is the deadline to file a claim?", disabled=identity is None):
        history = build_history(st.session_state.messages)
        st.session_state.messages.append({"role": "user", "raw": question})
        try:
            with st.spinner("Searching policy documents…"):
                r = api("POST", "/v1/ask", json={"question": question, "history": history})
            reply = message_from_response(r.json()) if r.ok else error_message(detail(r))
        except requests.RequestException as exc:
            reply = error_message(f"Could not reach the backend at {BACKEND_URL}: {exc}")
        st.session_state.messages.append(reply)
        st.rerun()          # re-render everything through the single loop above

with approvals_tab:
    role = (identity or {}).get("role")
    if identity is None:
        st.info("Sign in as a supervisor to see pending approval requests.")
        st.stop()
    if role not in ("supervisor", "admin"):
        st.info(f"{identity['user']} is a {role}: only supervisors can review approval requests. "
                "Your own requests show their result in the Ask tab (\"Check approval status\").")
        st.stop()
    if role == "admin":
        st.caption("Admins can view the queue but cannot approve or reject.")
    st.button("Refresh", key="refresh-queue")
    try:
        r = api("GET", "/v1/approvals/pending")
    except requests.RequestException as exc:
        st.error(f"Backend not reachable: {exc}")
    else:
        if not r.ok:
            st.info(f"Not available for this key: {detail(r)}")
        else:
            pending = r.json()["pending"]
            st.write(f"{len(pending)} pending request(s)")
            for p in annotate_pending(pending):
                rid = p["run_id"]
                with st.container(border=True):
                    st.markdown(f"#### {p['title']}")
                    st.caption(f"Requested by `{p['requested_by']}` · {p['when']} · ref `{rid[:8]}`")
                    for label, value in p["details"]:
                        st.markdown(f"**{label}**")
                        st.text(value)          # plain text: the value is user-supplied
                    if p["duplicate_of"]:
                        st.warning(f"Looks like a duplicate of request `{p['duplicate_of'][:8]}` (same user, "
                                   "same action, same details). Approve one and reject the others.")
                    with st.expander("Technical details"):
                        st.json(p["raw"])
                    if role != "supervisor":
                        continue
                    own = p["requested_by"] == identity["user"]
                    if own:
                        st.caption("You requested this yourself: the four-eyes rule means another supervisor must decide.")
                    comment = st.text_input("Comment", key=f"c-{rid}",
                                            value="Duplicate request" if p["duplicate_of"] else "")
                    c1, c2 = st.columns(2)
                    for col, decision in ((c1, "approve"), (c2, "reject")):
                        if col.button(decision.capitalize(), key=f"{decision}-{rid}", disabled=own and decision == "approve"):
                            try:
                                d = api("POST", f"/v1/approvals/{rid}/decision",
                                        json={"decision": decision, "comment": comment})
                                st.session_state.flash = (f"Request {rid[:8]} {decision}d." if d.ok else detail(d))
                            except requests.RequestException as exc:
                                st.session_state.flash = f"Backend not reachable: {exc}"
                            st.rerun()
