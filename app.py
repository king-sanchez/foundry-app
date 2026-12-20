import base64
import csv
import hashlib
import io
import json
import mimetypes
import os
from pathlib import Path
import re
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
            color: #d6eeff;
            border-radius: 999px;
            padding: 0.22rem 0.7rem;
            font-size: 0.78rem;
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
    endpoint = str(
        st.secrets.get("PROJECT_ENDPOINT") or os.environ.get("PROJECT_ENDPOINT") or ""
    ).strip()
    agent_name = str(
        st.secrets.get("AGENT_NAME")
        or os.environ.get("AGENT_NAME")
        or "retail-agent-OO7"
    ).strip()
    return endpoint, agent_name




def _to_dict(obj) -> dict:
    if obj is None:
        return {}
    if isinstance(obj, dict):
        return obj
    for method in ("model_dump", "to_dict", "as_dict"):
        if hasattr(obj, method):
            try:
                dumped = getattr(obj, method)()
                if isinstance(dumped, dict):
                    return dumped
            except Exception:
                pass
    return {}




def _clean_sandbox_links(text: str) -> str:
    # Remove broken markdown image embeds first so no stray "!" remains
    text = re.sub(r"!\[[^\]]*\]\(sandbox:[^)]+\)", "", text)
    text = re.sub(r"\[([^\]]+)\]\(sandbox:[^)]+\)", r"\1", text)
    text = re.sub(r"\(\s*sandbox:[^)]+\)", "", text)
    text = re.sub(r"\bsandbox:/[^\s)\]]+", "", text)
    return text.strip()




def extract_reply(resp) -> str:
    raw_text = (getattr(resp, "output_text", None) or "").strip()
    if raw_text:
        return _clean_sandbox_links(raw_text)


    parts: list[str] = []
    for item in getattr(resp, "output", []) or []:
        item_type = getattr(item, "type", None)
        if item_type == "message":
            for content in getattr(item, "content", []) or []:
                t = (
                    content.get("text")
                    if isinstance(content, dict)
                    else getattr(content, "text", None)
                )
                if t:
                    parts.append(str(t))
        elif item_type == "reasoning":
            for summary in getattr(item, "summary", []) or []:
                s = (
                    summary.get("text")
                    if isinstance(summary, dict)
                    else getattr(summary, "text", None)
                )
                if s:
                    parts.append(f"Reasoning note: {s}")


    if parts:
        return _clean_sandbox_links("\n\n".join(parts).strip())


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




def _detect_image_mime(raw_bytes: bytes | None) -> tuple[str | None, str | None]:
    if not raw_bytes:
        return None, None
    if raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
        return "image/png", ".png"
    if raw_bytes.startswith(b"\xff\xd8\xff"):
        return "image/jpeg", ".jpg"
    if raw_bytes.startswith((b"GIF87a", b"GIF89a")):
        return "image/gif", ".gif"
    if len(raw_bytes) >= 12 and raw_bytes.startswith(b"RIFF") and raw_bytes[8:12] == b"WEBP":
        return "image/webp", ".webp"
    return None, None




def _decode_data_uri(value: str | None) -> tuple[bytes | None, str | None]:
    if not value or not isinstance(value, str):
        return None, None
    m = re.match(r"^data:([^;,]+)?(;base64)?,(.*)$", value.strip(), flags=re.DOTALL)
    if not m:
        return None, None
    mime = m.group(1) or "image/png"
    is_b64 = bool(m.group(2))
    payload = m.group(3)
    try:
        raw = base64.b64decode(payload) if is_b64 else payload.encode("utf-8")
        return (raw, mime) if raw else (None, None)
    except Exception:
        return None, None




def _decode_raw_b64_image(value: str | None) -> tuple[bytes | None, str | None]:
    if not value or not isinstance(value, str) or len(value) < 64:
        return None, None
    try:
        raw = base64.b64decode(value, validate=False)
    except Exception:
        return None, None
    mime, _ = _detect_image_mime(raw)
    if mime:
        return raw, mime
    return None, None




def _guess_filename(file_id: str, path_hint: str | None = None, mime: str | None = None) -> str:
    if path_hint:
        name = Path(path_hint).name
        if name:
            return name
    safe_id = file_id.replace("/", "_")
    if mime and mime.startswith("image/"):
        ext = mimetypes.guess_extension(mime) or ".png"
        if ext == ".jpe":
            ext = ".jpg"
        if not safe_id.lower().endswith((".png", ".jpg", ".jpeg", ".webp", ".gif")):
            return f"{safe_id}{ext}"
    if "img" in safe_id.lower() and not safe_id.lower().endswith(".png"):
        return f"{safe_id}.png"
    return safe_id




def _bytes_from_response_obj(res) -> bytes | None:
    if res is None:
        return None
    if isinstance(res, (bytes, bytearray)):
        return bytes(res)
    if isinstance(res, memoryview):
        return res.tobytes()
    if hasattr(res, "read"):
        data = res.read()
        return bytes(data) if data is not None else None
    if hasattr(res, "content"):
        data = res.content
        if callable(data):
            data = data()
        if isinstance(data, (bytes, bytearray)):
            return bytes(data)
    if hasattr(res, "text") and isinstance(res.text, str):
        return res.text.encode("utf-8")
    # Handle chunk iterators/generators (common in azure-ai-projects get_content)
    if hasattr(res, "__iter__") and not isinstance(res, (str, dict)):
        try:
            chunks = list(res)
            if chunks and all(isinstance(c, (bytes, bytearray)) for c in chunks):
                return b"".join(chunks)
        except Exception:
            pass
    return None




def _read_file_bytes(
    openai_client,
    project_client,
    file_id: str,
    container_id: str | None = None,
) -> tuple[bytes | None, str | None, list[str]]:
    errors: list[str] = []


    if container_id and hasattr(openai_client, "containers"):
        containers_api = openai_client.containers
        files_api = getattr(containers_api, "files", None)
        content_api = getattr(files_api, "content", None) if files_api else None
        if content_api and hasattr(content_api, "retrieve"):
            for kwargs in (
                {"file_id": file_id, "container_id": container_id},
                {"container_id": container_id, "file_id": file_id},
            ):
                try:
                    res = content_api.retrieve(**kwargs)
                    data = _bytes_from_response_obj(res)
                    if data:
                        return data, "containers.files.content.retrieve", errors
                except Exception as exc:
                    errors.append(f"containers.retrieve({list(kwargs.keys())}): {exc}")


    if hasattr(openai_client, "files") and hasattr(openai_client.files, "content"):
        try:
            res = openai_client.files.content(file_id)
            data = _bytes_from_response_obj(res)
            if data:
                return data, "openai.files.content", errors
        except Exception as exc:
            errors.append(f"openai.files.content: {exc}")


    if hasattr(project_client, "files") and hasattr(project_client.files, "get_content"):
        try:
            res = project_client.files.get_content(file_id)
            data = _bytes_from_response_obj(res)
            if data:
                return data, "project.files.get_content", errors
        except Exception as exc:
            errors.append(f"project.files.get_content: {exc}")


    agents_api = getattr(project_client, "agents", None)
    agents_files = getattr(agents_api, "files", None) if agents_api else None
    if agents_files and hasattr(agents_files, "get_content"):
        try:
            res = agents_files.get_content(file_id)
            data = _bytes_from_response_obj(res)
            if data:
                return data, "project.agents.files.get_content", errors
        except Exception as exc:
            errors.append(f"project.agents.files.get_content: {exc}")


    return None, None, errors




def _list_container_files(
    openai_client,
    container_id: str,
    errors_out: list[str] | None = None,
) -> list[dict]:
    found: list[dict] = []
    if not container_id or not hasattr(openai_client, "containers"):
        return found
    files_api = getattr(openai_client.containers, "files", None)
    if not files_api or not hasattr(files_api, "list"):
        return found
    try:
        listing = files_api.list(container_id=container_id)
        items = getattr(listing, "data", None) or listing or []
        for entry in items:
            d = _to_dict(entry)
            fid = d.get("id") or d.get("file_id") or getattr(entry, "id", None)
            path = d.get("path") or d.get("filename") or getattr(entry, "path", None)
            if fid:
                found.append(
                    {
                        "file_id": str(fid),
                        "container_id": container_id,
                        "filename": Path(str(path)).name if path else str(fid),
                    }
                )
    except Exception as exc:
        if errors_out is not None:
            errors_out.append(f"containers.files.list({container_id}): {exc}")
    return found




def _collect_refs_and_containers(
    payload: dict,
    refs: list[tuple[str, str | None, str | None, str]],
    container_ids: list[str],
    inline_images: list[tuple[bytes, str, str, str]],
    source: str,
) -> None:
    def walk(node, container_hint: str | None = None):
        if isinstance(node, dict):
            container_field = node.get("container")
            local_container = (
                node.get("container_id")
                or (container_field.get("id") if isinstance(container_field, dict) else None)
                or container_hint
            )
            if local_container and str(local_container) not in container_ids:
                container_ids.append(str(local_container))


            node_type = str(node.get("type") or "")


            if node_type in ("container_file_citation", "file_citation", "file_path"):
                fid = node.get("file_id")
                path_hint = node.get("filename") or node.get("path")
                if fid:
                    refs.append((str(fid), local_container, path_hint, f"{source}:{node_type}"))


            if node_type in ("image_file", "output_image", "image"):
                img_obj = node.get("image_file") if isinstance(node.get("image_file"), dict) else {}
                fid = node.get("file_id") or img_obj.get("file_id")
                path_hint = node.get("filename") or node.get("path")
                if fid:
                    refs.append((str(fid), local_container, path_hint, f"{source}:{node_type}"))


                url_val = node.get("url") or node.get("image_url")
                if isinstance(url_val, dict):
                    url_val = url_val.get("url")
                raw, mime = _decode_data_uri(url_val)
                if raw:
                    inline_images.append((raw, mime or "image/png", path_hint or "chart.png", f"{source}:{node_type}:data_uri"))


            if node_type == "image_generation_call":
                raw, mime = _decode_raw_b64_image(node.get("result"))
                if not raw:
                    raw, mime = _decode_data_uri(node.get("result"))
                if raw:
                    inline_images.append((raw, mime or "image/png", "generated_image.png", f"{source}:image_generation_call"))
                elif node.get("file_id"):
                    refs.append((str(node["file_id"]), local_container, node.get("filename"), f"{source}:image_generation_call"))


            if node_type in ("file_output", "container_file"):
                fid = node.get("file_id") or node.get("id")
                path_hint = node.get("filename") or node.get("path")
                if fid:
                    refs.append((str(fid), local_container, path_hint, f"{source}:{node_type}"))


            if "file_ids" in node and isinstance(node["file_ids"], list):
                for fid in node["file_ids"]:
                    if fid:
                        refs.append((str(fid), local_container, None, f"{source}:file_ids"))


            for k, v in node.items():
                if k in (
                    "container_file_citation",
                    "file_citation",
                    "annotations",
                    "content",
                    "output",
                    "outputs",
                    "result",
                    "results",
                    "container",
                    "tools",
                    "code_interpreter_call",
                    "image_file",
                    "files",
                    "file",
                    "tool_outputs",
                    "details",
                ):
                    walk(v, local_container)
        elif isinstance(node, list):
            for entry in node:
                walk(entry, container_hint)


    walk(payload)




def _redact_large_b64(obj):
    if isinstance(obj, dict):
        return {k: _redact_large_b64(v) for k, v in obj.items()}
    if isinstance(obj, list):
        return [_redact_large_b64(v) for v in obj]
    if isinstance(obj, str) and (
        obj.startswith("data:image/") or (len(obj) > 500 and re.fullmatch(r"[A-Za-z0-9+/=\r\n]+", obj))
    ):
        return f"<base64 redacted ({len(obj)} chars)>"
    return obj




def extract_attachments(resp, openai_client, project_client) -> tuple[list[dict], list[dict], dict]:
    resp_dict = _to_dict(resp)
    raw_refs: list[tuple[str, str | None, str | None, str]] = []
    inline_images: list[tuple[bytes, str, str, str]] = []
    container_ids: list[str] = []
    container_list_errors: list[str] = []


    for item in getattr(resp, "output", []) or []:
        item_container = getattr(item, "container_id", None)
        if not item_container:
            c_obj = getattr(item, "container", None)
            item_container = (
                c_obj.get("id") if isinstance(c_obj, dict) else getattr(c_obj, "id", None)
            )
        if item_container and str(item_container) not in container_ids:
            container_ids.append(str(item_container))


        item_type = getattr(item, "type", None)


        # Direct Code Interpreter outputs (data URIs / inline images)
        if item_type == "code_interpreter_call":
            for out in getattr(item, "outputs", []) or []:
                od = _to_dict(out)
                otype = od.get("type") or getattr(out, "type", None)
                url_val = od.get("url") or getattr(out, "url", None) or od.get("image_url")
                if isinstance(url_val, dict):
                    url_val = url_val.get("url")
                if otype == "image" or (isinstance(url_val, str) and url_val.startswith("data:image/")):
                    raw, mime = _decode_data_uri(url_val)
                    if raw:
                        inline_images.append((raw, mime or "image/png", "chart.png", "sdk:code_interpreter_output"))
                fid = od.get("file_id") or getattr(out, "file_id", None)
                if fid:
                    raw_refs.append((str(fid), item_container, od.get("filename"), "sdk:code_interpreter_output"))


        # Image generation tool output (base64 result)
        if item_type == "image_generation_call":
            res_val = getattr(item, "result", None)
            raw, mime = _decode_raw_b64_image(res_val)
            if not raw:
                raw, mime = _decode_data_uri(res_val)
            if raw:
                inline_images.append((raw, mime or "image/png", "generated_image.png", "sdk:image_generation_call"))
            elif getattr(item, "file_id", None):
                raw_refs.append((str(item.file_id), item_container, None, "sdk:image_generation_call"))


        if item_type in ("file_output", "container_file"):
            fid = getattr(item, "file_id", None) or getattr(item, "id", None)
            if fid:
                raw_refs.append((str(fid), item_container, None, f"sdk:{item_type}"))


        for content in getattr(item, "content", []) or []:
            cd = _
