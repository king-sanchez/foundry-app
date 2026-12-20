import os
import time
import streamlit as st
from azure.ai.projects import AIProjectClient
from azure.identity import DefaultAzureCredential

# ---------------------------------------------------------------------------
# 1. Credential Sync (Entra ID Service Principal -> env for DefaultAzureCredential)
# ---------------------------------------------------------------------------
for key in ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET"):
    if key in st.secrets and st.secrets[key] and key not in os.environ:
        os.environ[key] = str(st.secrets[key])

# ---------------------------------------------------------------------------
# 2. Page Config & Editorial Styling
# ---------------------------------------------------------------------------
st.set_page_config(
    page_title="Olist CX Intelligence",
    page_icon="📦",
    layout="wide",
    initial_sidebar_state="expanded",
)

st.markdown(
    """
    <style>
        .stApp {
            background: radial-gradient(circle at 12% 0%, #162232 0%, #0b1018 55%, #070a0f 100%);
            color: #eef2f7;
        }
        .hero-card {
            background: linear-gradient(135deg, rgba(28, 44, 66, 0.85), rgba(15, 23, 36, 0.92));
            border: 1px solid rgba(148, 184, 218, 0.22);
            border-radius: 16px;
            padding: 1.25rem 1.5rem;
            margin-bottom: 1rem;
        }
        .hero-kicker {
            font-size: 0.75rem;
            letter-spacing: 0.12em;
            text-transform: uppercase;
            color: #7cc4fa;
            font-weight: 700;
            margin-bottom: 0.35rem;
        }
        .hero-title {
            font-size: 1.75rem;
            font-weight: 700;
            margin: 0 0 0.35rem 0;
            color: #f8fafc;
        }
        .hero-sub {
            color: #b7c6d6;
            font-size: 0.95rem;
            margin: 0;
        }
        .pill-row {
            display: flex;
            flex-wrap: wrap;
            gap: 0.5rem;
            margin-top: 0.85rem;
        }
        .pill {
            background: rgba(124, 196, 250, 0.12);
            border: 1px solid rgba(124, 196, 250, 0.28);
            color: #d6EEff;
            border-radius: 999px;
            padding: 0.22rem 0.7rem;
            font-size: 0.78rem;
        }
        .telemetry-box {
            background: rgba(15, 23, 36, 0.75);
            border: 1px solid rgba(148, 184, 218, 0.16);
            border-radius: 12px;
            padding: 0.75rem 0.9rem;
            font-size: 0.82rem;
        }
    </style>
    """,
    unsafe_allow_html=True,
)

# ---------------------------------------------------------------------------
# 3. Optional Passcode Gate
# ---------------------------------------------------------------------------
gate = str(st.secrets.get("DEMO_PASSCODE", "") or "").strip()
if gate:
    st.markdown("### 🔒 Protected Demo Access")
    entered = st.text_input("Enter demo passcode", type="password")
    if entered != gate:
        st.info("Enter the passcode configured in Streamlit Secrets to unlock the assistant.")
        st.stop()


def get_config() -> tuple[str, str]:
    endpoint = (
        str(st.secrets.get("PROJECT_ENDPOINT") or os.environ.get("PROJECT_ENDPOINT") or "").strip()
    )
    agent_name = (
        str(
            st.secrets.get("AGENT_NAME")
            or os.environ.get("AGENT_NAME")
            or "olist-cx-agent"
        ).strip()
    )
    return endpoint, agent_name


def extract_reply(resp) -> str:
    text = (getattr(resp, "output_text", None) or "").strip()
    if text:
        return text

    parts: list[str] = []
    for item in getattr(resp, "output", []) or []:
        item_type = getattr(item, "type", None)
        if item_type == "message":
            for content in getattr(item, "content", []) or []:
                t = getattr(content, "text", None)
                if t:
                    parts.append(str(t))
        elif item_type == "reasoning":
            for summary in getattr(item, "summary", []) or []:
                s = getattr(summary, "text", None)
                if s:
                    parts.append(f"_Reasoning note: {s}_")

    if parts:
        return "\n\n".join(parts).strip()

    return (
        "The agent completed without emitting final text (Code Interpreter or tool execution "
        "may have stopped early). Try re-sending or clicking **New Thread**."
    )


def extract_meta(resp, conversation_id: str, elapsed_s: float) -> dict:
    agent_ref = getattr(resp, "agent_reference", None)
    usage = getattr(resp, "usage", None)
    meta = {
        "response_id": getattr(resp, "id", None),
        "conversation_id": conversation_id,
        "model": getattr(resp, "model", None),
        "status": getattr(resp, "status", None),
        "latency_sec": round(elapsed_s, 2),
        "tokens": {
            "input": getattr(usage, "input_tokens", None) if usage else None,
            "output": getattr(usage, "output_tokens", None) if usage else None,
            "total": getattr(usage, "total_tokens", None) if usage else None,
        },
    }
    if agent_ref is not None:
        meta["agent_reference"] = (
            agent_ref
            if isinstance(agent_ref, dict)
            else {
                "name": getattr(agent_ref, "name", None),
                "version": getattr(agent_ref, "version", None),
            }
        )
    return meta


def run_agent_turn(user_prompt: str) -> tuple[str, dict | None]:
    endpoint, agent_name = get_config()
    if not endpoint:
        return "Missing `PROJECT_ENDPOINT` in Streamlit Secrets or environment variables.", None

    start = time.perf_counter()
    with (
        DefaultAzureCredential() as credential,
        AIProjectClient(
            endpoint=endpoint,
            credential=credential,
            allow_preview=True,
        ) as project_client,
    ):
        openai_client = project_client.get_openai_client(agent_name=agent_name)

        conversation_id = st.session_state.get("conversation_id")
        if not conversation_id:
            conversation = openai_client.conversations.create()
            conversation_id = conversation.id
            st.session_state["conversation_id"] = conversation_id

        response = openai_client.responses.create(
            conversation=conversation_id,
            input=[{"role": "user", "content": user_prompt}],
        )

    elapsed = time.perf_counter() - start
    return extract_reply(response), extract_meta(response, conversation_id, elapsed)


# ---------------------------------------------------------------------------
# 4. Session State Initialization
# ---------------------------------------------------------------------------
st.session_state.setdefault("messages", [])
st.session_state.setdefault("pending_prompt", None)
st.session_state.setdefault("last_meta", None)

endpoint_val, agent_val = get_config()

# ---------------------------------------------------------------------------
# 5. Sidebar Controls & Assignment Checklist
# ---------------------------------------------------------------------------
with st.sidebar:
    st.markdown("### ⚙️ Control Deck")
    if st.button("🔄 New Thread", use_container_width=True):
        st.session_state.pop("conversation_id", None)
        st.session_state.messages = []
        st.session_state.last_meta = None
        st.rerun()

    show_telemetry = st.toggle("Live telemetry & JSON", value=True)

    st.divider()
    st.markdown("### 📋 Assignment Scope")
    st.caption(
        "Evaluate late deliveries, seller SLA gaps, review-score drivers, "
        "and regional fulfillment bottlenecks using grounded Code Interpreter analysis."
    )

    with st.expander("Schema & Grounding Guardrails"):
        st.markdown(
            "- Prefer exact computed metrics over mental estimates.\n"
            "- Flag missing columns (e.g., margins/payment method if absent).\n"
            "- Separate **order delay** vs. **review sentiment** causes."
        )

    if show_telemetry and st.session_state.get("last_meta"):
        st.markdown("### 📡 Last Turn")
        st.json(st.session_state["last_meta"])

# ---------------------------------------------------------------------------
# 6. Hero Header & Quick Prompts
# ---------------------------------------------------------------------------
st.markdown(
    f"""
    <div class="hero-card">
        <div class="hero-kicker">Azure AI Foundry • Multi-Turn Agent Workspace</div>
        <div class="hero-title">Olist Fulfillment &amp; CX Intelligence</div>
        <div class="hero-sub">
            Interactive evaluation console for delivery delays, seller SLA compliance,
            review-score drag, and customer experience diagnostics.
        </div>
        <div class="pill-row">
            <span class="pill">Agent: {agent_val or "unset"}</span>
            <span class="pill">Thread: {st.session_state.get("conversation_id") or "new on first turn"}</span>
            <span class="pill">Auth: Entra ID SP</span>
        </div>
    </div>
    """,
    unsafe_allow_html=True,
)

starter_prompts = [
    "Summarize dataset coverage, row count, date range, and key SLA/delay columns.",
    "Which product categories or regions show the highest late-delivery rate?",
    "Identify top seller SLA breaches and how they correlate with low review scores.",
    "Propose 3 concrete operational fixes ranked by customer-impact potential.",
]

st.markdown("**Quick Assignment Prompts**")
cols = st.columns(2)
for idx, text in enumerate(starter_prompts):
    if cols[idx % 2].button(text, key=f"starter_{idx}", use_container_width=True):
        st.session_state.pending_prompt = text

# ---------------------------------------------------------------------------
# 7. Chat Transcript
# ---------------------------------------------------------------------------
for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])
        if msg.get("meta") and show_telemetry:
            m = msg["meta"]
            st.caption(
                f"Model: `{m.get('model')}` • Status: `{m.get('status')}` • "
                f"Latency: `{m.get('latency_sec')}s` • Conv: `{m.get('conversation_id')}`"
            )

# ---------------------------------------------------------------------------
# 8. Input & Execution
# ---------------------------------------------------------------------------
typed_prompt = st.chat_input("Ask about Olist delays, seller SLAs, review scores, or cohorts...")
active_prompt = typed_prompt or st.session_state.pending_prompt
st.session_state.pending_prompt = None

if active_prompt:
    st.session_state.messages.append({"role": "user", "content": active_prompt})
    with st.chat_message("user"):
        st.markdown(active_prompt)

    with st.chat_message("assistant"):
        with st.spinner("Running Foundry agent & Code Interpreter..."):
            try:
                reply, meta = run_agent_turn(active_prompt)
            except Exception as exc:
                reply = f"Azure request issue (check RBAC, endpoint, or agent binding): `{exc}`"
                meta = None

        st.markdown(reply)
        if meta:
            st.session_state.last_meta = meta
            if show_telemetry:
                st.caption(
                    f"Model: `{meta.get('model')}` • Status: `{meta.get('status')}` • "
                    f"Latency: `{meta.get('latency_sec')}s` • Conv: `{meta.get('conversation_id')}`"
                )

    st.session_state.messages.append(
        {"role": "assistant", "content": reply, "meta": meta}
    )
