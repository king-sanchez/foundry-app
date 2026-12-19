import os
import streamlit as st
from azure.ai.projects import AIProjectClient
from azure.identity import DefaultAzureCredential

for k in ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET"):
    if k in st.secrets and k not in os.environ:
        os.environ[k] = st.secrets[k]

st.set_page_config(page_title="Olist CX Intelligence", page_icon="📦")
st.title("E-Commerce Fulfillment & CX Assistant")
st.caption("Demo wrapper • Bound to retail-agent-OO7 • Free-tier Azure quota applies")

gate = st.secrets.get("DEMO_PASSCODE", "")
if gate and st.text_input("Enter demo passcode", type="password") != gate:
    st.stop()

if st.button("New Thread"):
    st.session_state.pop("conversation_id", None)
    st.session_state.messages = []

st.session_state.setdefault("messages", [])
for m in st.session_state.messages:
    with st.chat_message(m["role"]):
        st.markdown(m["content"])

prompt = st.chat_input("Ask about delays, sellers, reviews, or SLA gaps...")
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
            reply = getattr(response, "output_text", None) or str(response)
    except Exception as e:
        reply = f"Azure request issue: {e}"

    st.session_state.messages.append({"role": "assistant", "content": reply})
    with st.chat_message("assistant"):
        st.markdown(reply)
