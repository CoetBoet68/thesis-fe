from __future__ import annotations

import json
from datetime import datetime, timezone
from typing import Any, Dict, List

import streamlit as st

from models import PhaseDebug
from services import ApiClient, BertClient, MapperClient


# ---------- Session state ----------

if "messages" not in st.session_state:
    st.session_state["messages"]: List[Dict[str, Any]] = []

if "debug_enabled" not in st.session_state:
    st.session_state["debug_enabled"] = False

if "last_debug_phases" not in st.session_state:
    st.session_state["last_debug_phases"]: List[PhaseDebug] = []

bert_client = BertClient()
mapper_client = MapperClient()
api_client = ApiClient()


# ---------- Header ----------

col_title, col_debug = st.columns([4, 1])
with col_title:
    st.markdown("## IT Assistant")
with col_debug:
    debug_toggle = st.toggle(
        "Debug mode",
        value=st.session_state["debug_enabled"],
        help="Show detailed pipeline inputs/outputs",
    )
    st.session_state["debug_enabled"] = debug_toggle


# ---------- Chat history ----------

for msg in st.session_state["messages"]:
    with st.chat_message(msg["role"]):
        st.markdown(msg["content"])


# ---------- Debug expander (for latest turn) ----------

if st.session_state["debug_enabled"] and st.session_state["last_debug_phases"]:
    with st.expander("Debug: pipeline details", expanded=False):
        for phase in st.session_state["last_debug_phases"]:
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


# ---------- Chat input ----------

user_input = st.chat_input("Ask the IT assistant...")

if user_input:
    # 1) Show user message
    st.session_state["messages"].append({"role": "user", "content": user_input})
    with st.chat_message("user"):
        st.markdown(user_input)

    # 2) Status indicator
    status_placeholder = st.empty()

    phases: List[PhaseDebug] = []

    try:
        # ----- Phase 1: BERT -----
        status_placeholder.markdown("_Determining intent..._")
        bert_result = bert_client.infer_intent(user_input, top_k=None)

        phases.append(
            PhaseDebug(
                name="Phase 1 – Intent detection (BERT)",
                meta={
                    "request": {
                        "text": user_input,
                        "top_k": None,
                    },
                    "response": bert_result.raw,
                    "latency_seconds": bert_result.latency_seconds,
                },
            )
        )

        if not bert_result.prediction:
            raise RuntimeError("BERT did not return a prediction")

        intent = bert_result.prediction

        # ----- Phase 2: Mapper -----
        status_placeholder.markdown("_Mapping API..._")
        ref_date = datetime.now(timezone.utc)
        mapper_result = mapper_client.infer_mapping(
            intent=intent,
            prompt=user_input,
            ref_date=ref_date,
            max_new_tokens=256,
        )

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
                    "latency_seconds": mapper_result.latency_seconds,
                },
            )
        )

        mapping_json = mapper_result.output_json
        if not mapping_json:
            reply_text = (
                "Mapper could not produce a valid JSON payload.\n\n"
                "Raw model output:\n\n"
                f"```text\n{mapper_result.raw_output}\n```"
            )
            with st.chat_message("assistant"):
                st.markdown(reply_text)
            st.session_state["messages"].append(
                {"role": "assistant", "content": reply_text}
            )

            st.session_state["last_debug_phases"] = phases
            status_placeholder.empty()
            # Rerun so the debug expander immediately shows this turn
            st.rerun()

        # ----- Phase 3: Downstream API -----
        status_placeholder.markdown("_Calling API..._")
        api_result = api_client.call_from_mapping(mapping_json)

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
                    "latency_seconds": api_result.latency_seconds,
                },
            )
        )

        pretty = json.dumps(api_result.response_json, indent=2, ensure_ascii=False)
        reply_text = (
            f"**Endpoint:** `{api_result.endpoint}`\n\n"
            f"**Status:** {api_result.status_code}\n\n"
            f"**Response:**\n```json\n{pretty}\n```"
        )

        with st.chat_message("assistant"):
            st.markdown(reply_text)

        st.session_state["messages"].append(
            {"role": "assistant", "content": reply_text}
        )
        st.session_state["last_debug_phases"] = phases

    except Exception as exc:
        status_placeholder.empty()
        error_text = f"Error while handling your request: `{type(exc).__name__}` – {exc}"
        with st.chat_message("assistant"):
            st.markdown(error_text)
        st.session_state["messages"].append(
            {"role": "assistant", "content": error_text}
        )
        st.session_state["last_debug_phases"] = phases

    finally:
        status_placeholder.empty()

    # Force a new run so the debug expander at the top
    # uses the freshly stored last_debug_phases
    st.rerun()
