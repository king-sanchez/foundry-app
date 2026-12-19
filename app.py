import os
import streamlit as st
from azure.ai.agents import AgentsClient
from azure.identity import DefaultAzureCredential

for k in ("AZURE_TENANT_ID", "AZURE_CLIENT_ID", "AZURE_CLIENT_SECRET"):
    if k in st.secrets and k not in os.environ:
        os.environ[k] = st.secrets[k]

st.set_page_config(page_title="Olist CX Intelligence", page_icon="📦")
st.title("E-Commerce Fulfillment & CX Assistant")
st.caption("Demo wrapper • Synthetic policy docs • Free-tier Azure quota applies")

gate = st.secrets.get("DEMO_PASSCODE", "")
if gate and st.text_input("Enter demo passcode", type="password") != gate:
    st.stop()

if st.button("New Thread"):
    st.session_state.pop("thread_id", None)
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
        agent_id = st.secrets.get("AGENT_ID") or os.environ["AGENT_ID"]
        client = AgentsClient(endpoint=endpoint, credential=DefaultAzureCredential())

        if "thread_id" not in st.session_state:
            thread = client.threads.create()
            st.session_state.thread_id = thread.id
        thread_id = st.session_state.thread_id

        client.messages.create(thread_id=thread_id, role="user", content=prompt)
        client.runs.create_and_process(thread_id=thread_id, agent_id=agent_id)

        msgs = list(client.messages.list(thread_id=thread_id))
        reply = "No response returned."
        for msg in msgs:
            if msg.role == "assistant" and msg.content:
                part = msg.content[0]
                reply = getattr(getattr(part, "text", None), "value", str(part))
                break
    except Exception as e:
        reply = f"Azure request issue (likely free-tier auth/quota): {e}"

    st.session_state.messages.append({"role": "assistant", "content": reply})
    with st.chat_message("assistant"):
        st.markdown(reply)
