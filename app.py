import os
import streamlit as st
from azure.ai.projects import AIProjectClient
from azure.identity import DefaultAzureCredential

# Sync Streamlit secrets into env vars for DefaultAzureCredential (Service Principal)
for key in ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET"):
    if key in st.secrets and key not in os.environ:
        os.environ[key] = st.secrets[key]

st.set_page_config(page_title="Retail Sales & CX Agent", page_icon="📦")
st.title("Retail Sales & CX Assistant")
st.caption("Bound to Foundry agent • Code Interpreter enabled • Free-tier Azure quota applies")

# Optional demo passcode gate
gate = st.secrets.get("DEMO_PASSCODE", "")
if gate:
    entered = st.text_input("Enter demo passcode", type="password")
    if entered != gate:
        st.stop()

# Sidebar controls
with st.sidebar:
    st.subheader("Controls")
    if st.button("New Thread", use_container_width=True):
        st.session_state.pop("conversation_id", None)
        st.session_state.messages = []
        st.session_state.pop("last_meta", None)
        st.rerun()

    show_meta = st.checkbox("Show response metadata", value=False)
    if show_meta and st.session_state.get("last_meta"):
        st.json(st.session_state["last_meta"])


def extract_reply(resp) -> str:
    text = (getattr(resp, "output_text", None) or "").strip()
    if text:
        return text

    parts = []
    for item in getattr(resp, "output", []) or []:
        if getattr(item, "type", None) == "message":
            for content in getattr(item, "content", []) or []:
                t = getattr(content, "text", None)
                if t:
                    parts.append(t)
    if parts:
        return "\n".join(parts).strip()

    return (
        "The agent completed without returning final text (Code Interpreter may have "
        "ended before emitting a message). Try re-sending or clicking **New Thread**."
    )


def extract_meta(resp, conversation_id: str) -> dict:
    agent_ref = getattr(resp, "agent_reference", None)
    meta = {
        "response_id": getattr(resp, "id", None),
        "conversation_id": conversation_id,
        "model": getattr(resp, "model", None),
        "status": getattr(resp, "status", None),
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


st.session_state.setdefault("messages", [])
for msg in st.session_state.messages:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])

prompt = st.chat_input("Ask about sales, revenue, categories, or trends...")
if prompt:
    st.session_state.messages.append({"role": "user", "content": prompt})
    with st.chat_message("user"):
        st.markdown(prompt)

    try:
        endpoint = st.secrets.get("PROJECT_ENDPOINT") or os.environ["PROJECT_ENDPOINT"]
        agent_name = (
            st.secrets.get("AGENT_NAME")
            or os.environ.get("AGENT_NAME")
            or "retail-agent-OO7"
        )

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
                input=[{"role": "user", "content": prompt}],
            )

            reply = extract_reply(response)
            st.session_state["last_meta"] = extract_meta(response, conversation_id)

    except Exception as exc:
        reply = f"Azure request issue: {exc}"

    st.session_state.messages.append({"role": "assistant", "content": reply})
    with st.chat_message("assistant"):
        st.markdown(reply)
