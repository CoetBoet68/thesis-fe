from __future__ import annotations

import json
import time
from datetime import datetime, timezone
from typing import Any, Dict, List, Optional

import streamlit as st

from models import PhaseDebug
from services import ApiClient, BertClient, MapperClient, LlmClient, HistoryClient

st.set_page_config(
    page_title="IT Assistant",
    page_icon="./app_logo.png",
    layout="wide"
)

if "messages" not in st.session_state:
    st.session_state["messages"]: List[Dict[str, Any]] = []
if "debug_enabled" not in st.session_state:
    st.session_state["debug_enabled"] = False
if "last_debug_phases" not in st.session_state:
    st.session_state["last_debug_phases"]: List[PhaseDebug] = []
if "current_chat_id" not in st.session_state:
    st.session_state["current_chat_id"]: Optional[int] = None
if "messages_loaded_for_chat" not in st.session_state:
    st.session_state["messages_loaded_for_chat"]: Optional[int] = None
if "current_chat_name" not in st.session_state:
    st.session_state["current_chat_name"]: str = ""
if "chat_menu_open" not in st.session_state:
    st.session_state["chat_menu_open"]: Optional[int] = None
if "initialized" not in st.session_state:
    st.session_state["initialized"] = False

bert_client = BertClient()
mapper_client = MapperClient()
api_client = ApiClient()
llm_client = LlmClient()
history_client = HistoryClient()


def ensure_chat() -> List[Dict[str, Any]]:
    chats = history_client.list_chats()

    if not st.session_state["initialized"]:
        new_chat = history_client.create_chat(name="New chat")
        st.session_state["current_chat_id"] = new_chat["id"]
        st.session_state["current_chat_name"] = new_chat["name"]
        st.session_state["messages_loaded_for_chat"] = new_chat["id"]
        st.session_state["messages"] = []
        st.session_state["last_debug_phases"] = []
        st.session_state["initialized"] = True
        chats = history_client.list_chats()
        return chats

    if not chats:
        chat = history_client.create_chat(name="New chat")
        chats = [chat]

    chat_ids = {c["id"] for c in chats}
    if (
        st.session_state["current_chat_id"] is None
        or st.session_state["current_chat_id"] not in chat_ids
    ):
        first = chats[0]
        st.session_state["current_chat_id"] = first["id"]
        st.session_state["current_chat_name"] = first["name"]
        st.session_state["messages_loaded_for_chat"] = None
        st.session_state["messages"] = []
        st.session_state["last_debug_phases"] = []
    return chats


def load_messages_for_current_chat() -> None:
    chat_id = st.session_state["current_chat_id"]
    if chat_id is None:
        return
    if st.session_state["messages_loaded_for_chat"] == chat_id:
        return
    msgs = history_client.list_messages(chat_id)
    st.session_state["messages"] = [
        {"role": m["role"], "content": m["content"], "meta": m.get("meta")}
        for m in msgs
    ]
    st.session_state["messages_loaded_for_chat"] = chat_id
    st.session_state["last_debug_phases"] = []


def render_sidebar(chats: List[Dict[str, Any]]) -> None:
    with st.sidebar:
        if st.button("New chat", use_container_width=True, key="new_chat_btn"):
            chat = history_client.create_chat(name="New chat")
            st.session_state["current_chat_id"] = chat["id"]
            st.session_state["current_chat_name"] = chat["name"]
            st.session_state["messages"] = []
            st.session_state["messages_loaded_for_chat"] = chat["id"]
            st.session_state["chat_menu_open"] = None
            st.session_state["last_debug_phases"] = []
            st.rerun()

        st.caption("Chats")

        for chat in chats:
            row = st.container()
            with row:
                c1, c2 = st.columns([5, 1])
                label = chat["name"] or f"Chat {chat['id']}"
                with c1:
                    if st.button(
                        label,
                        key=f"chat_select_{chat['id']}",
                        use_container_width=True,
                    ):
                        st.session_state["current_chat_id"] = chat["id"]
                        st.session_state["current_chat_name"] = chat["name"]
                        st.session_state["messages_loaded_for_chat"] = None
                        st.session_state["chat_menu_open"] = None
                        st.session_state["messages"] = []
                        st.session_state["last_debug_phases"] = []
                        st.rerun()
                with c2:
                    if st.button("⋯", key=f"chat_menu_btn_{chat['id']}"):
                        if st.session_state["chat_menu_open"] == chat["id"]:
                            st.session_state["chat_menu_open"] = None
                        else:
                            st.session_state["chat_menu_open"] = chat["id"]

                if st.session_state["chat_menu_open"] == chat["id"]:
                    new_name = st.text_input(
                        "Rename chat",
                        value=chat["name"],
                        key=f"chat_rename_{chat['id']}",
                    )
                    cc1, cc2 = st.columns(2)
                    with cc1:
                        if st.button("Rename", key=f"chat_do_rename_{chat['id']}"):
                            if new_name and new_name != chat["name"]:
                                updated = history_client.update_chat_name(
                                    chat["id"], new_name
                                )
                                chat["name"] = updated["name"]
                                if st.session_state["current_chat_id"] == chat["id"]:
                                    st.session_state["current_chat_name"] = updated[
                                        "name"
                                    ]
                                st.session_state["chat_menu_open"] = None
                                st.rerun()
                    with cc2:
                        if st.button("Delete", key=f"chat_do_delete_{chat['id']}"):
                            history_client.delete_chat(chat["id"])
                            if st.session_state["current_chat_id"] == chat["id"]:
                                st.session_state["current_chat_id"] = None
                                st.session_state["current_chat_name"] = ""
                                st.session_state["messages"] = []
                                st.session_state["messages_loaded_for_chat"] = None
                                st.session_state["last_debug_phases"] = []
                            st.session_state["chat_menu_open"] = None
                            st.rerun()


def render_header() -> None:
    col_left, col_debug = st.columns([4, 1])
    with col_left:
        st.markdown("## IT Assistant")
        name = st.session_state["current_chat_name"] or "New chat"
        current_id = st.session_state["current_chat_id"]
        key = (
            f"chat_name_input_{current_id}"
            if current_id is not None
            else "chat_name_input_new"
        )
        new_name = st.text_input(
            "Chat name",
            value=name,
            key=key,
        )
        if (
            new_name
            and new_name != name
            and st.session_state["current_chat_id"] is not None
        ):
            updated = history_client.update_chat_name(
                st.session_state["current_chat_id"],
                new_name,
            )
            st.session_state["current_chat_name"] = updated["name"]
            st.rerun()
    with col_debug:
        st.session_state["debug_enabled"] = st.toggle(
            "Debug mode",
            value=st.session_state["debug_enabled"],
        )


def render_messages() -> None:
    for msg in st.session_state["messages"]:
        with st.chat_message(msg["role"]):
            st.markdown(msg["content"])


def render_debug_panel() -> None:
    if not st.session_state["debug_enabled"]:
        return
    if not st.session_state["last_debug_phases"]:
        return
    with st.expander("Debug: pipeline details", expanded=False):
        for idx, phase in enumerate(st.session_state["last_debug_phases"]):
            st.markdown(f"### {phase.name}")
            meta = phase.meta
            req = meta.get("request")
            if req is not None:
                st.markdown("**Request**")
                st.json(req)
            resp = meta.get("response")
            if resp is not None:
                st.markdown("**Response**")
                st.json(resp)
            extra = {k: v for k, v in meta.items() if k not in {"request", "response"}}
            if extra:
                st.markdown("**Meta**")
                st.json(extra)
            if "Intent detection" in phase.name and resp is not None:
                st.markdown("---")
                st.markdown("**Label this BERT example**")
                predicted_label = resp.get("prediction")
                label_input = st.text_input(
                    "Label to store",
                    value=predicted_label or "",
                    key=f"bert_label_{idx}",
                )
                if st.button("➕ Add to BERT training set", key=f"bert_train_{idx}"):
                    text = (req or {}).get("text", "")
                    if text and label_input:
                        try:
                            saved = bert_client.add_training_example(
                                prompt=text,
                                label=label_input,
                                source="chat",
                            )
                            st.success(
                                f"Stored BERT training example (id={saved.get('id')})."
                            )
                        except Exception as exc:
                            st.error(f"{exc}")
            if "API mapping" in phase.name and resp is not None:
                st.markdown("---")
                st.markdown("**Store this mapper example**")
                req_intent = (req or {}).get("intent") or resp.get("intent")
                req_prompt = (req or {}).get("prompt") or ""
                req_ref_date = resp.get("ref_date") or (req or {}).get("ref_date")
                target = resp.get("output_json")
                if target:
                    st.json(target)
                else:
                    st.warning("Mapper did not produce output_json.")
                if st.button(
                    "➕ Add to mapper training set",
                    key=f"mapper_train_{idx}",
                    disabled=not (req_intent and target),
                ):
                    try:
                        saved = mapper_client.add_training_example(
                            ref_date=req_ref_date or datetime.now(timezone.utc),
                            intent=req_intent,
                            prompt=req_prompt,
                            target=target,
                            source="chat",
                        )
                        st.success(
                            f"Stored mapper training example (id={saved.get('id')})."
                        )
                    except Exception as exc:
                        st.error(f"{exc}")


def run_pipeline(user_input: str) -> None:
    status_placeholder = st.empty()
    phases: List[PhaseDebug] = []
    current_phase: Optional[str] = None
    intent: Optional[str] = None
    ref_date_iso: Optional[str] = None

    bert_error: Optional[str] = None
    mapper_error: Optional[str] = None
    api_error: Optional[str] = None
    llm_error: Optional[str] = None

    bert_latency: Optional[float] = None
    mapper_latency: Optional[float] = None
    api_latency: Optional[float] = None
    llm_latency: Optional[float] = None

    api_response_body: Any = None
    api_endpoint: Optional[str] = None
    api_status_code: Optional[int] = None
    mapping_json: Optional[Dict[str, Any]] = None

    full_text = ""

    try:
        current_phase = "bert"
        status_placeholder.markdown("_Determining intent..._")
        bert_result = bert_client.infer_intent(user_input, top_k=None)
        bert_latency = bert_result.latency_seconds
        phases.append(
            PhaseDebug(
                name="Phase 1 – Intent detection (BERT)",
                meta={
                    "request": {"text": user_input, "top_k": None},
                    "response": bert_result.raw,
                    "latency_seconds": bert_latency,
                },
            )
        )
        if not bert_result.prediction:
            bert_error = "BERT did not return a prediction"
            raise RuntimeError(bert_error)
        intent = bert_result.prediction

        current_phase = "mapper"
        status_placeholder.markdown("_Mapping API..._")
        ref_date = datetime.now(timezone.utc)
        ref_date_iso = ref_date.isoformat().replace("+00:00", "Z")
        mapper_result = mapper_client.infer_mapping(
            intent=intent,
            prompt=user_input,
            ref_date=ref_date,
            max_new_tokens=256,
        )
        mapper_latency = mapper_result.latency_seconds
        phases.append(
            PhaseDebug(
                name="Phase 2 – API mapping (Mapper)",
                meta={
                    "request": {
                        "intent": intent,
                        "prompt": user_input,
                        "ref_date": mapper_result.ref_date_iso,
                        "max_new_tokens": 256,
                    },
                    "response": mapper_result.raw,
                    "latency_seconds": mapper_latency,
                },
            )
        )
        ref_date_iso = mapper_result.ref_date_iso or ref_date_iso
        mapping_json = mapper_result.output_json
        if not mapping_json:
            mapper_error = "Mapper did not produce output_json."
            raise RuntimeError(mapper_error)

        current_phase = "api"
        status_placeholder.markdown("_Calling API..._")
        api_result = api_client.call_from_mapping(mapping_json)
        api_latency = api_result.latency_seconds
        phases.append(
            PhaseDebug(
                name="Phase 3 – Downstream API call",
                meta={
                    "request": {
                        "endpoint": api_result.endpoint,
                        "url": api_result.url,
                        "body": api_result.request_body,
                    },
                    "response": {
                        "status_code": api_result.status_code,
                        "body": api_result.response_json,
                    },
                    "latency_seconds": api_latency,
                },
            )
        )
        api_endpoint = api_result.endpoint
        api_status_code = api_result.status_code
        api_response_body = api_result.response_json.get("upstream")

        training_payload: Dict[str, Any] = {
            "input": {
                "prompt": user_input,
                "ref_date": ref_date_iso,
                "intent": intent,
                "errors": {
                    "bert": bert_error,
                    "mapper": mapper_error,
                    "api": api_error,
                },
                "api": {
                    "response": api_response_body,
                    "endpoint": api_endpoint,
                    "status_code": api_status_code,
                },
            },
            "output": "",
        }
        phases.append(
            PhaseDebug(
                name="Phase 4 – LLM summarization input",
                meta={
                    "request": training_payload,
                },
            )
        )

        current_phase = "llm"
        status_placeholder.markdown("_Summarizing with LLM..._")
        llm_start = time.perf_counter()
        with st.chat_message("assistant"):
            text_placeholder = st.empty()
            try:
                for chunk in llm_client.stream_summarization(training_payload):
                    full_text += chunk
                    text_placeholder.markdown(full_text)
            except Exception as exc:
                llm_error = f"{type(exc).__name__}: {exc}"
                full_text = f"[LLM error: {llm_error}]"
                text_placeholder.markdown(full_text)
        llm_latency = time.perf_counter() - llm_start

        st.session_state["messages"].append(
            {"role": "assistant", "content": full_text}
        )
        st.session_state["last_debug_phases"] = phases

        chat_id = st.session_state["current_chat_id"]
        if chat_id is not None:
            user_meta = {
                "type": "user",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
            history_client.create_message(
                chat_id=chat_id,
                role="user",
                content=user_input,
                meta=user_meta,
            )
            assistant_meta = {
                "bert": {
                    "latency_seconds": bert_latency,
                    "error": bert_error,
                    "intent": intent,
                },
                "mapper": {
                    "latency_seconds": mapper_latency,
                    "error": mapper_error,
                    "ref_date": ref_date_iso,
                    "mapping": mapping_json,
                },
                "api": {
                    "latency_seconds": api_latency,
                    "error": api_error,
                    "endpoint": api_endpoint,
                    "status_code": api_status_code,
                },
                "llm": {
                    "latency_seconds": llm_latency,
                    "error": llm_error,
                },
            }
            history_client.create_message(
                chat_id=chat_id,
                role="assistant",
                content=full_text,
                meta=assistant_meta,
            )
            st.session_state["messages_loaded_for_chat"] = chat_id

    except Exception as exc:
        if current_phase == "bert":
            bert_error = bert_error or f"{type(exc).__name__}: {exc}"
        elif current_phase == "mapper":
            mapper_error = mapper_error or f"{type(exc).__name__}: {exc}"
        elif current_phase == "api":
            api_error = api_error or f"{type(exc).__name__}: {exc}"
        elif current_phase == "llm":
            llm_error = llm_error or f"{type(exc).__name__}: {exc}"
        else:
            api_error = api_error or f"{type(exc).__name__}: {exc}"

        training_payload = {
            "input": {
                "prompt": user_input,
                "ref_date": ref_date_iso,
                "intent": intent,
                "errors": {
                    "bert": bert_error,
                    "mapper": mapper_error,
                    "api": api_error,
                },
                "api": {
                    "response": api_response_body,
                    "endpoint": api_endpoint,
                    "status_code": api_status_code,
                },
            },
            "output": "",
        }
        json_str = json.dumps(training_payload, indent=2, ensure_ascii=False)
        with st.chat_message("assistant"):
            st.code(json_str, language="json")
        st.session_state["messages"].append(
            {"role": "assistant", "content": f"```json\n{json_str}\n```"}
        )
        st.session_state["last_debug_phases"] = phases

        chat_id = st.session_state["current_chat_id"]
        if chat_id is not None:
            user_meta = {
                "type": "user",
                "timestamp": datetime.now(timezone.utc).isoformat(),
            }
            history_client.create_message(
                chat_id=chat_id,
                role="user",
                content=user_input,
                meta=user_meta,
            )
            assistant_meta = {
                "error": {
                    "phase": current_phase,
                    "detail": f"{type(exc).__name__}: {exc}",
                }
            }
            history_client.create_message(
                chat_id=chat_id,
                role="assistant",
                content=f"```json\n{json_str}\n```",
                meta=assistant_meta,
            )
            st.session_state["messages_loaded_for_chat"] = chat_id

    finally:
        status_placeholder.empty()


chats_state = ensure_chat()
load_messages_for_current_chat()
render_sidebar(chats_state)
render_header()
render_messages()
render_debug_panel()

user_input_value = st.chat_input("Ask the IT assistant...")
if user_input_value:
    st.session_state["messages"].append(
        {"role": "user", "content": user_input_value}
    )
    with st.chat_message("user"):
        st.markdown(user_input_value)
    run_pipeline(user_input_value)
    st.rerun()
