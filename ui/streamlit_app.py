"""Streamlit front end. Talks to the FastAPI backend over HTTP.
Run:  python -m streamlit run ui/streamlit_app.py"""

import os
import sys
from pathlib import Path

import pandas as pd
import requests
import streamlit as st

sys.path.insert(0, str(Path(__file__).resolve().parents[1]))   # so "app" can be imported
from app.charts import build_figure  # noqa: E402

API_URL = os.getenv("API_URL", "http://localhost:8000").rstrip("/")

EXAMPLES = [
    "Which region generated the highest revenue last quarter?",
    "Show the monthly revenue trend for the last 12 months",
    "Top 10 products by profit this year",
    "Revenue by category and channel",
    "Which sales reps closed the most delivered orders this year?",
    "What is the return rate by product category?",
    "How many new customers signed up each month this year?",
    "Average order value by customer segment",
]

st.set_page_config(page_title="Text-to-SQL Analytics Assistant", page_icon="📊", layout="wide")


# ---------------------------------------------------------------- talking to the API

@st.cache_data(ttl=30, show_spinner=False)
def api_get(path: str):
    try:
        r = requests.get(f"{API_URL}{path}", timeout=10)
        r.raise_for_status()
        return r.json()
    except requests.RequestException:
        return None


def api_query(question: str, history: list[dict]) -> dict:
    try:
        r = requests.post(f"{API_URL}/query", json={"question": question, "history": history}, timeout=180)
    except requests.RequestException as exc:
        return {"status": "failed", "question": question, "message": f"Could not reach the API at {API_URL} ({exc})."}
    if r.status_code != 200:
        return {"status": "failed", "question": question, "message": f"API error {r.status_code}: {r.text[:300]}"}
    return r.json()


# ---------------------------------------------------------------- showing one answer

def render_result(res: dict, key: str) -> None:
    status = res.get("status", "failed")

    if status != "success":
        labels = {"refused": "🛑 **Not answered.**", "blocked": "🔒 **Blocked for safety.**"}
        if status in labels:
            st.warning(f"{labels[status]} {res.get('message', '')}")
        else:
            st.error(f"⚠️ **Failed.** {res.get('message', '')}")
        if res.get("sql"):
            with st.expander("Generated SQL"):
                st.code(res["sql"], language="sql")
        render_attempts(res)
        return

    if res.get("explanation"):
        st.markdown(res["explanation"])

    df = pd.DataFrame(res.get("rows", []), columns=res.get("columns", []))
    chart = res.get("chart") or {"type": "table"}

    if df.empty:
        st.info(res.get("message") or "The query returned no rows.")
    elif chart["type"] == "metric":
        col = chart["y"][0]
        value = df.iloc[0][col]
        st.metric(col.replace("_", " ").capitalize(), f"{value:,.2f}" if isinstance(value, float) else f"{value:,}")
    elif chart["type"] in ("line", "bar", "scatter"):
        tab_chart, tab_table = st.tabs(["📈 Chart", "🧾 Table"])
        with tab_chart:
            x = chart.get("x")
            if chart["type"] == "line" and x in df.columns and not pd.api.types.is_numeric_dtype(df[x]):
                try:
                    df[x] = pd.to_datetime(df[x])          # dates arrive from the API as text
                except (ValueError, TypeError):
                    pass
            st.plotly_chart(build_figure(df, chart), width="stretch", theme=None, key=f"fig-{key}")
        with tab_table:
            show_table(df, key)
    else:
        show_table(df, key)

    t = res.get("timings_ms", {})
    meta = [f"{res.get('row_count', 0):,} rows", f"{t.get('total', 0) / 1000:.1f}s total",
            f"LLM {t.get('llm', 0) / 1000:.1f}s", f"DB {t.get('db', 0):.0f}ms"]
    if res.get("self_corrected"):
        meta.append(f"🔁 self-corrected after {len(res['attempts']) - 1} failed attempt(s)")
    st.caption(" · ".join(meta))

    with st.expander("SQL"):
        st.code(res.get("sql") or "", language="sql")
    render_attempts(res)


def show_table(df: pd.DataFrame, key: str) -> None:
    st.dataframe(df, width="stretch", hide_index=True)
    st.download_button("Download CSV", df.to_csv(index=False).encode(), file_name="result.csv",
                       mime="text/csv", key=f"dl-{key}")


def render_attempts(res: dict) -> None:
    attempts = res.get("attempts") or []
    if len(attempts) <= 1 and res.get("status") == "success":
        return
    with st.expander(f"How it got here ({len(attempts)} attempts)"):
        for a in attempts:
            outcome = "✅ worked" if a["stage"] == "ok" else f"❌ failed at {a['stage']}"
            st.markdown(f"**Attempt {a['number']}**: {outcome}")
            if a.get("sql"):
                st.code(a["sql"], language="sql")
            if a.get("error"):
                st.caption(a["error"])


# ---------------------------------------------------------------- sidebar

if "messages" not in st.session_state:
    st.session_state.messages = []
if "pending" not in st.session_state:
    st.session_state.pending = None

with st.sidebar:
    st.header("📊 Analytics Assistant")
    health = api_get("/health")
    if health:
        st.caption(f"API online · database {'connected' if health.get('database') else 'unreachable'} · {health.get('llm_model')}")
    else:
        st.error(f"API not reachable at {API_URL}. Start it with `python -m uvicorn app.main:app`.")

    use_context = st.toggle("Follow-up questions use earlier answers", value=True)

    st.subheader("Try asking")
    for i, q in enumerate(EXAMPLES):
        if st.button(q, key=f"ex-{i}", width="stretch"):
            st.session_state.pending = q

    if st.button("Clear conversation"):
        st.session_state.messages = []
        st.rerun()

    schema = api_get("/schema")
    if schema:
        st.subheader("Database tables")
        for name, info in schema.items():
            with st.expander(f"{name} · {info.get('rows', 0):,} rows"):
                for c in info["columns"]:
                    tag = " 🔑" if c["primary_key"] else (f" → {c['references']}" if c["references"] else "")
                    st.markdown(f"`{c['name']}` *{c['type']}*{tag}")

    m = api_get("/metrics")
    if m and m.get("total_queries"):
        st.subheader("Live metrics")
        c1, c2 = st.columns(2)
        c1.metric("Queries", m["total_queries"])
        c2.metric("Success", f"{m['success_rate']:.0%}")
        c1.metric("Self-corrected", m["self_corrected"])
        c2.metric("Avg time", f"{m['avg_latency_ms'] / 1000:.1f}s")


# ---------------------------------------------------------------- main chat

st.title("Ask your data")
st.caption("Type a business question in plain English. The assistant writes the SQL, checks it's safe, runs it and charts the answer.")

for i, msg in enumerate(st.session_state.messages):
    with st.chat_message(msg["role"]):
        if msg["role"] == "user":
            st.markdown(msg["content"])
        else:
            render_result(msg["result"], key=str(i))

typed = st.chat_input("e.g. Which region generated the highest revenue last quarter?")
question = typed or st.session_state.pending
st.session_state.pending = None

if question:
    context = []
    if use_context:
        context = [
            {"question": m["result"]["question"], "sql": m["result"].get("sql")}
            for m in st.session_state.messages
            if m["role"] == "assistant" and m["result"].get("status") == "success"
        ][-3:]

    st.session_state.messages.append({"role": "user", "content": question})
    with st.chat_message("user"):
        st.markdown(question)
    with st.chat_message("assistant"):
        with st.spinner("Writing and running the query..."):
            result = api_query(question, context)
        render_result(result, key=str(len(st.session_state.messages)))
    st.session_state.messages.append({"role": "assistant", "result": result})
    api_get.clear()   # refresh the metrics