import os
import streamlit as st
from azure.ai.projects import AIProjectClient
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
    st.session_state.pop("previous_response_id", None)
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
        agent_name = st.secrets.get("AGENT_NAME") or os.environ["AGENT_NAME"]

        credential = DefaultAzureCredential()
        with AIProjectClient(endpoint=endpoint, credential=credential) as project_client:
            openai_client = project_client.get_openai_client()

            kwargs = {
                "model": "gpt-oss-120b",
                "input": prompt,
            }
            if st.session_state.get("previous_response_id"):
                kwargs["previous_response_id"] = st.session_state["previous_response_id"]

            resp = openai_client.responses.create(**kwargs)
            st.session_state["previous_response_id"] = getattr(resp, "id", None)
            reply = getattr(resp, "output_text", None) or str(resp)
    except Exception as e:
        reply = f"Azure request issue (check SDK version / RBAC / quota): {e}"

    st.session_state.messages.append({"role": "assistant", "content": reply})
    with st.chat_message("assistant"):
        st.markdown(reply)
