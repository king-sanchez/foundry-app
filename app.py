import csv
import io
import json
import mimetypes
import os
from pathlib import Path
import re
import time
import matplotlib.pyplot as plt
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
    for attr in ("model_dump", "to_dict"):
        fn = getattr(obj, attr, None)
        if callable(fn):
            try:
                dumped = fn()
                if isinstance(dumped, dict):
                    return dumped
            except Exception:
                pass
    return {}


def _clean_sandbox_links(text: str) -> str:
    text = re.sub(r"\[([^\]]+)\]\(sandbox:[^)]+\)", r"\1", text)
    text = re.sub(r"\(\s*sandbox:[^)]+\)", "", text)
    text = re.sub(r"\bsandbox:/[^\s)\]]+", "", text)
    text = re.sub(r"\[Bar chart visualization above\]", "", text, flags=re.IGNORECASE)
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
                t = getattr(content, "text", None)
                if t:
                    parts.append(str(t))
        elif item_type == "reasoning":
            for summary in getattr(item, "summary", []) or []:
                s = getattr(summary, "text", None)
                if s:
                    parts.append(f"_Reasoning note: {s}_")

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


def _guess_filename(file_id: str, path_hint: str | None = None, mime: str | None = None) -> str:
    if path_hint:
        name = Path(path_hint).name
        if name:
            return name
    safe_id = file_id.replace("/", "_")
    if mime and mime.startswith("image/"):
        ext = mimetypes.guess_extension(mime) or ".png"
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
    if hasattr(res, "read"):
        data = res.read()
        return bytes(data) if data is not None else None
    if hasattr(res, "content"):
        data = res.content
        if callable(data):
            data = data()
        return bytes(data) if data is not None else None
    if hasattr(res, "text") and isinstance(res.text, str):
        return res.text.encode("utf-8")
    return None


def _read_file_bytes(
    openai_client,
    project_client,
    file_id: str,
    container_id: str | None = None,
) -> tuple[bytes | None, str | None]:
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
                        return data, "containers.files.content.retrieve"
                except Exception:
                    continue

    if hasattr(openai_client, "files") and hasattr(openai_client.files, "content"):
        try:
            res = openai_client.files.content(file_id)
            data = _bytes_from_response_obj(res)
            if data:
                return data, "openai.files.content"
        except Exception:
            pass

    if hasattr(project_client, "files") and hasattr(project_client.files, "get_content"):
        try:
            res = project_client.files.get_content(file_id)
            data = _bytes_from_response_obj(res)
            if data:
                return data, "project.files.get_content"
        except Exception:
            pass

    return None, None


def _list_container_files(openai_client, container_id: str) -> list[dict]:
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
    except Exception:
        pass
    return found


def _collect_refs_and_containers(
    payload: dict,
    refs: list[tuple[str, str | None, str | None, str]],
    container_ids: list[str],
    source: str,
) -> None:
    def walk(node, container_hint: str | None = None):
        if isinstance(node, dict):
            local_container = (
                node.get("container_id")
                or (node.get("container", {}) or {}).get("id")
                if isinstance(node.get("container"), dict)
                else node.get("container_id")
            ) or container_hint
            if local_container and str(local_container) not in container_ids:
                container_ids.append(str(local_container))

            node_type = str(node.get("type") or "")
            if node_type in ("container_file_citation", "file_citation", "file_path"):
                fid = node.get("file_id")
                path_hint = node.get("filename") or node.get("path")
                if fid:
                    refs.append((str(fid), local_container, path_hint, f"{source}:{node_type}"))

            if node_type in ("image_generation_call", "file_output", "container_file"):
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
                ):
                    walk(v, local_container)
        elif isinstance(node, list):
            for entry in node:
                walk(entry, container_hint)

    walk(payload)


def extract_attachments(resp, openai_client, project_client) -> tuple[list[dict], list[dict], dict]:
    resp_dict = _to_dict(resp)
    raw_refs: list[tuple[str, str | None, str | None, str]] = []
    container_ids: list[str] = []

    for item in getattr(resp, "output", []) or []:
        item_container = getattr(item, "container_id", None)
        if item_container and str(item_container) not in container_ids:
            container_ids.append(str(item_container))

        for content in getattr(item, "content", []) or []:
            for ann in getattr(content, "annotations", []) or []:
                ann_dict = _to_dict(ann)
                nested = (
                    ann_dict.get("container_file_citation")
                    or ann_dict.get("file_citation")
                    or ann_dict
                )
                fid = nested.get("file_id") or getattr(ann, "file_id", None)
                cid = (
                    nested.get("container_id")
                    or getattr(ann, "container_id", None)
                    or item_container
                )
                if cid and str(cid) not in container_ids:
                    container_ids.append(str(cid))
                path_hint = (
                    nested.get("filename")
                    or nested.get("path")
                    or getattr(ann, "filename", None)
                    or getattr(ann, "path", None)
                )
                if fid:
                    raw_refs.append((str(fid), cid, path_hint, "sdk:annotation"))

        item_type = getattr(item, "type", None)
        if item_type in ("image_generation_call", "file_output", "container_file"):
            fid = getattr(item, "file_id", None) or getattr(item, "id", None)
            if fid:
                raw_refs.append((str(fid), item_container, None, f"sdk:{item_type}"))

    _collect_refs_and_containers(resp_dict, raw_refs, container_ids, source="dump")

    for cid in container_ids:
        for entry in _list_container_files(openai_client, cid):
            raw_refs.append((entry["file_id"], cid, entry["filename"], "container_list"))

    seen: set[tuple[str | None, str]] = set()
    attachments: list[dict] = []
    debug_refs: list[dict] = []

    for fid, cid, path_hint, source in raw_refs:
        key = (cid, fid)
        if key in seen:
            continue
        seen.add(key)

        raw_bytes, method = _read_file_bytes(
            openai_client, project_client, file_id=fid, container_id=cid
        )
        filename = _guess_filename(fid, path_hint)
        mime, _ = mimetypes.guess_type(filename)
        if not mime and raw_bytes and raw_bytes.startswith(b"\x89PNG\r\n\x1a\n"):
            mime = "image/png"
            if not filename.lower().endswith(".png"):
                filename = f"{filename}.png"

        debug_refs.append(
            {
                "source": source,
                "file_id": fid,
                "container_id": cid,
                "filename": filename,
                "downloaded": bool(raw_bytes),
                "method": method,
            }
        )

        if not raw_bytes:
            continue

        attachments.append(
            {
                "file_id": fid,
                "container_id": cid,
                "filename": filename,
                "mime": mime or "application/octet-stream",
                "data": raw_bytes,
            }
        )

    debug_payload = {
        "output_types": [getattr(i, "type", None) for i in (getattr(resp, "output", []) or [])],
        "container_ids_seen": container_ids,
        "response_excerpt": json.loads(json.dumps(resp_dict, default=str)) if resp_dict else {},
    }
    return attachments, debug_refs, debug_payload


def _extract_markdown_tables(markdown_text: str) -> list[tuple[str, list[str], list[list[str]]]]:
    lines = (markdown_text or "").splitlines()
    tables: list[tuple[str, list[str], list[list[str]]]] = []
    i = 0
    while i < len(lines) - 1:
        if "|" in lines[i] and re.match(r"^\s*\|?[\s:-]+\|[\s|:-]*$", lines[i + 1]):
            headers = [c.strip() for c in lines[i].strip().strip("|").split("|")]
            i += 2
            rows: list[list[str]] = []
            while i < len(lines) and "|" in lines[i]:
                cells = [c.strip() for c in lines[i].strip().strip("|").split("|")]
                rows.append(cells)
                i += 1
            if headers and rows:
                tables.append((f"table_{len(tables) + 1}.csv", headers, rows))
        else:
            i += 1
    return tables


def _extract_bullet_metrics(markdown_text: str) -> tuple[str, list[tuple[str, float]]]:
    """Extract (label, numeric_value) pairs from bullet lines like '- On-Time/Early: ... ≈ 4.29'."""
    metric_label = "Metric Value"
    if "review score" in (markdown_text or "").lower():
        metric_label = "Avg Review Score"
    elif "late delivery" in (markdown_text or "").lower():
        metric_label = "Late Delivery Rate"

    pairs: list[tuple[str, float]] = []
    seen_labels: set[str] = set()
    for line in (markdown_text or "").splitlines():
        m = re.match(
            r"^\s*[-*]\s+([^:\n]{2,55}):\s*.*?(?:≈|=|:|\bto\b|\bof\b)?\s*([0-9]+(?:\.[0-9]+)?)\s*%?\s*$",
            line.strip(),
        )
        if not m:
            continue
        label = m.group(1).strip()
        try:
            val = float(m.group(2))
        except ValueError:
            continue
        if label.lower() in seen_labels:
            continue
        seen_labels.add(label.lower())
        pairs.append((label, val))
    return metric_label, pairs


def _parse_numeric(val: str) -> float | None:
    cleaned = re.sub(r"[^0-9.\-]", "", val or "")
    if not cleaned or cleaned in (".", "-"):
        return None
    try:
        return float(cleaned)
    except ValueError:
        return None


def _build_bar_png(
    labels: list[str], values: list[float], title: str, xlabel: str
) -> bytes:
    fig, ax = plt.subplots(figsize=(9, max(3.6, 0.55 * len(labels) + 1.4)))
    fig.patch.set_facecolor("#0f1724")
    ax.set_facecolor("#0f1724")
    bars = ax.barh(labels[::-1], values[::-1], color="#7cc4fa")
    ax.set_xlabel(xlabel, color="#eef2f7")
    ax.set_title(title, color="#f8fafc", pad=12)
    ax.tick_params(colors="#d6eeff")
    for spine in ("top", "right"):
        ax.spines[spine].set_visible(False)
    for spine in ("bottom", "left"):
        ax.spines[spine].set_color("#334155")
    ax.bar_label(bars, fmt="%.2f", padding=4, color="#eef2f7", fontsize=8.5)
    plt.tight_layout()
    buf = io.BytesIO()
    fig.savefig(buf, format="png", dpi=160)
    plt.close(fig)
    return buf.getvalue()


def _render_fallback_chart_and_exports(reply_text: str, key_prefix: str) -> None:
    tables = _extract_markdown_tables(reply_text)
    chart_rendered = False
    csv_buttons: list[tuple[str, bytes]] = []

    for t_idx, (t_name, headers, rows) in enumerate(tables[:2]):
        buf = io.StringIO()
        writer = csv.writer(buf)
        writer.writerow(headers)
        writer.writerows(rows)
        csv_buttons.append((t_name, buf.getvalue().encode("utf-8")))

        if len(headers) >= 2 and len(rows) >= 2:
            numeric_col = None
            for col_i in range(1, len(headers)):
                vals = [_parse_numeric(r[col_i]) for r in rows if len(r) > col_i]
                if sum(v is not None for v in vals) >= max(2, len(rows) // 2):
                    numeric_col = col_i
                    break
            if numeric_col is not None:
                labels = [r[0][:30] for r in rows[:15] if r]
                values = [_parse_numeric(r[numeric_col]) or 0.0 for r in rows[:15] if r]
                png_bytes = _build_bar_png(
                    labels,
                    values,
                    title=f"Rendered Chart — {headers[numeric_col]}",
                    xlabel=headers[numeric_col],
                )
                st.image(
                    png_bytes,
                    caption=f"Frontend-rendered chart ({headers[numeric_col]})",
                    use_container_width=True,
                )
                st.download_button(
                    label=f"Download Chart PNG ({t_idx + 1})",
                    data=png_bytes,
                    file_name=f"olist_chart_{t_idx + 1}.png",
                    mime="image/png",
                    key=f"{key_prefix}_png_table_{t_idx}",
                )
                chart_rendered = True

    if not chart_rendered and reply_text:
        metric_label, pairs = _extract_bullet_metrics(reply_text)
        if len(pairs) >= 2:
            labels = [p[0][:30] for p in pairs[:15]]
            values = [p[1] for p in pairs[:15]]
            png_bytes = _build_bar_png(
                labels,
                values,
                title=f"Rendered Chart — {metric_label}",
                xlabel=metric_label,
            )
            st.image(
                png_bytes,
                caption=f"Frontend-rendered chart from extracted metrics ({metric_label})",
                use_container_width=True,
            )
            st.download_button(
                label="Download Chart PNG",
                data=png_bytes,
                file_name="olist_metrics_chart.png",
                mime="image/png",
                key=f"{key_prefix}_png_bullets",
            )
            # Also offer a CSV of the extracted metrics
            m_buf = io.StringIO()
            m_writer = csv.writer(m_buf)
            m_writer.writerow(["Bucket / Item", metric_label])
            m_writer.writerows(pairs)
            csv_buttons.append(("extracted_metrics.csv", m_buf.getvalue().encode("utf-8")))
            chart_rendered = True

    if reply_text:
        cols = st.columns(min(4, 1 + len(csv_buttons)))
        cols[0].download_button(
            label="Download Report (MD)",
            data=reply_text.encode("utf-8"),
            file_name="olist_cx_report.md",
            mime="text/markdown",
            key=f"{key_prefix}_md_fallback",
        )
        for c_idx, (c_name, c_bytes) in enumerate(csv_buttons[:3], start=1):
            cols[c_idx].download_button(
                label=f"Download {c_name}",
                data=c_bytes,
                file_name=c_name,
                mime="text/csv",
                key=f"{key_prefix}_csv_fallback_{c_idx}",
            )

    if not chart_rendered:
        st.caption(
            "Foundry returned no container file IDs, Markdown tables, or numeric bullets to plot."
        )


def render_attachments(
    attachments: list[dict], reply_text: str, key_prefix: str
) -> None:
    if attachments:
        for idx, att in enumerate(attachments):
            filename = att["filename"]
            data = att["data"]
            mime = att.get("mime", "")
            if mime.startswith("image/") or filename.lower().endswith(
                (".png", ".jpg", ".jpeg", ".webp", ".gif")
            ):
                st.image(data, caption=filename, use_container_width=True)
            st.download_button(
                label=f"Download {filename}",
                data=data,
                file_name=filename,
                mime=mime or "application/octet-stream",
                key=f"{key_prefix}_{idx}_{att['file_id']}",
            )
        return

    _render_fallback_chart_and_exports(reply_text, key_prefix=key_prefix)


def run_agent_turn(user_prompt: str) -> tuple[str, dict | None, list[dict], dict]:
    endpoint, agent_name = get_config()
    if not endpoint:
        return (
            "Missing `PROJECT_ENDPOINT` in Streamlit Secrets or environment variables.",
            None,
            [],
            {},
        )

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

        try:
            response = openai_client.responses.create(
                conversation=conversation_id,
                input=[{"role": "user", "content": user_prompt}],
                include=["code_interpreter_call.outputs"],
            )
        except TypeError:
            response = openai_client.responses.create(
                conversation=conversation_id,
                input=[{"role": "user", "content": user_prompt}],
            )

        reply = extract_reply(response)
        attachments, debug_refs, debug_payload = extract_attachments(
            response, openai_client, project_client
        )

    elapsed = time.perf_counter() - start
    meta = extract_meta(response, conversation_id, elapsed)
    meta["attachment_refs"] = debug_refs
    return reply, meta, attachments, debug_payload


# ---------------------------------------------------------------------------
# 4. Session State Initialization
# ---------------------------------------------------------------------------
st.session_state.setdefault("messages", [])
st.session_state.setdefault("pending_prompt", None)
st.session_state.setdefault("last_meta", None)
st.session_state.setdefault("last_debug", None)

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
        st.session_state.last_debug = None
        st.rerun()

    show_telemetry = st.toggle("Live telemetry & JSON", value=True)
    show_raw_debug = st.toggle("Inspect raw response payload", value=False)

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

    if show_raw_debug and st.session_state.get("last_debug"):
        st.markdown("### 🧪 Raw Response Debug")
        st.json(st.session_state["last_debug"])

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
    "Show a Markdown table of the top 10 sellers by late delivery rate and also attach a PNG chart.",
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
for i, msg in enumerate(st.session_state.messages):
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])
        if msg["role"] == "assistant":
            render_attachments(
                msg.get("attachments", []),
                msg.get("content", ""),
                key_prefix=f"hist_{i}",
            )
        if msg.get("meta") and show_telemetry:
            m = msg["meta"]
            st.caption(
                f"Model: `{m.get('model')}` • Status: `{m.get('status')}` • "
                f"Latency: `{m.get('latency_sec')}s` • Conv: `{m.get('conversation_id')}`"
            )

# ---------------------------------------------------------------------------
# 8. Input & Execution
# ---------------------------------------------------------------------------
typed_prompt = st.chat_input(
    "Ask about Olist delays, seller SLAs, review scores, or charts..."
)
active_prompt = typed_prompt or st.session_state.pending_prompt
st.session_state.pending_prompt = None

if active_prompt:
    st.session_state.messages.append({"role": "user", "content": active_prompt})
    with st.chat_message("user"):
        st.markdown(active_prompt)

    turn_idx = len(st.session_state.messages)
    with st.chat_message("assistant"):
        with st.spinner("Running Foundry agent & Code Interpreter..."):
            try:
                reply, meta, attachments, debug_payload = run_agent_turn(active_prompt)
            except Exception as exc:
                reply = (
                    f"Azure request issue (check RBAC, endpoint, or agent binding): `{exc}`"
                )
                meta = None
                attachments = []
                debug_payload = {}

        st.markdown(reply)
        render_attachments(attachments, reply, key_prefix=f"live_{turn_idx}")
        if meta:
            st.session_state.last_meta = meta
            st.session_state.last_debug = debug_payload
            if show_telemetry:
                st.caption(
                    f"Model: `{meta.get('model')}` • Status: `{meta.get('status')}` • "
                    f"Latency: `{meta.get('latency_sec')}s` • Conv: `{meta.get('conversation_id')}`"
                )

    st.session_state.messages.append(
        {
            "role": "assistant",
            "content": reply,
            "meta": meta,
            "attachments": attachments,
        }
    )
