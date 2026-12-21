from __future__ import annotations

from datetime import date, timedelta
from pathlib import Path
import tempfile

import pandas as pd
import streamlit as st

from database.db_setup import init_db, seed_sample_data
from src.inventory import (
    add_component,
    get_component,
    get_inventory_summary,
    get_issue_logs,
    issue_component,
    list_components,
    register_student,
    return_component,
)
from src.qr_utils import (
    PROJECT_ROOT,
    QR_DIR,
    decode_qr_image,
    generate_all_component_qrs,
    generate_component_qr,
    scan_qr_from_webcam,
)

st.set_page_config(
    page_title="LabVault — Automated Lab Inventory",
    page_icon="📦",
    layout="wide",
)

# Ensure DB exists on fresh runs (safe if already initialized)
init_db()
seed_sample_data()


def _resolve_qr_path(qr_path: str | None) -> Path | None:
    if not qr_path:
        return None
    p = Path(qr_path)
    if not p.is_absolute():
        p = PROJECT_ROOT / p
    return p if p.exists() else None


def _decode_uploaded_qr(uploaded_file) -> str | None:
    suffix = Path(uploaded_file.name).suffix or ".png"
    with tempfile.NamedTemporaryFile(delete=False, suffix=suffix) as tmp:
        tmp.write(uploaded_file.getbuffer())
        tmp_path = Path(tmp.name)
    try:
        return decode_qr_image(tmp_path)
    finally:
        tmp_path.unlink(missing_ok=True)


st.title("LabVault — Lab Hardware Inventory & QR Tracker")
st.caption("VIT Pune EDI Project · SQLite + QR Utilities + Inventory Transactions")

# Sidebar quick controls
with st.sidebar:
    st.header("Quick Actions")
    if st.button("Generate Missing QRs", use_container_width=True):
        paths = generate_all_component_qrs()
        st.success(f"Generated/verified {len(paths)} QR codes.")
        st.rerun()

    st.divider()
    st.subheader("Register / Update Student")
    with st.form("register_student_form", clear_on_submit=True):
        prn = st.text_input("PRN *", placeholder="e.g., 12610045")
        student_name = st.text_input("Full Name *", placeholder="e.g., Rohan Kulkarni")
        branch = st.text_input("Branch", placeholder="e.g., ENTC")
        division = st.text_input("Division", placeholder="e.g., A")
        email = st.text_input("Email")
        phone = st.text_input("Phone")
        if st.form_submit_button("Save Student", use_container_width=True):
            try:
                rec = register_student(
                    prn=prn,
                    name=student_name,
                    branch=branch or None,
                    division=division or None,
                    email=email or None,
                    phone=phone or None,
                )
                st.success(f"Saved {rec['name']} ({rec['prn']})")
            except Exception as exc:
                st.error(str(exc))

tab_dash, tab_catalog, tab_tx, tab_logs = st.tabs(
    ["Dashboard", "Catalog & QR Codes", "Issue & Return", "Logs & Export"]
)

# --- TAB 1: DASHBOARD ---
with tab_dash:
    summary = get_inventory_summary()
    c1, c2, c3, c4, c5 = st.columns(5)
    c1.metric("Component Types", summary["component_types"])
    c2.metric("Total Units", summary["total_units"])
    c3.metric("Available Units", summary["available_units"])
    c4.metric("Active Issued", summary["issued_logs"])
    c5.metric("Overdue", summary["overdue_logs"])

    st.subheader("Active & Overdue Checkouts")
    active_logs = get_issue_logs(active_only=True)
    if active_logs:
        st.dataframe(pd.DataFrame(active_logs), use_container_width=True, hide_index=True)
    else:
        st.info("No active or overdue checkouts right now.")

# --- TAB 2: CATALOG & QR CODES ---
with tab_catalog:
    left, right = st.columns([2, 1])

    with left:
        st.subheader("Inventory Catalog")
        search_q = st.text_input("Search by ID, name, or location", key="cat_search")
        components = list_components(search=search_q or None)

        if components:
            df_comp = pd.DataFrame(components)
            st.dataframe(df_comp, use_container_width=True, hide_index=True)

            selected_id = st.selectbox(
                "Preview / Regenerate QR Label",
                options=[c["component_id"] for c in components],
            )
            qr_file = _resolve_qr_path(
                next(c["qr_path"] for c in components if c["component_id"] == selected_id)
            )
            col_qr1, col_qr2 = st.columns([1, 2])
            with col_qr1:
                if st.button("Generate / Refresh QR"):
                    qr_file = generate_component_qr(selected_id, update_db=True)
                    st.rerun()
                if qr_file and qr_file.exists():
                    st.image(str(qr_file), caption=selected_id, width=180)
                    st.download_button(
                        "Download PNG",
                        data=qr_file.read_bytes(),
                        file_name=qr_file.name,
                        mime="image/png",
                    )
            with col_qr2:
                comp_detail = get_component(selected_id)
                st.json(comp_detail)
        else:
            st.info("No matching components found.")

    with right:
        st.subheader("Add New Component")
        with st.form("add_component_form", clear_on_submit=True):
            new_id = st.text_input("Component ID *", placeholder="CMP-SRVO-01")
            new_name = st.text_input("Name *", placeholder="SG90 Servo Motor")
            new_cat = st.text_input("Category *", placeholder="Actuator")
            new_qty = st.number_input("Total Quantity", min_value=0, value=10, step=1)
            new_loc = st.text_input("Location", value="Rack A3")
            gen_qr = st.checkbox("Generate QR immediately", value=True)
            if st.form_submit_button("Add Component", use_container_width=True):
                try:
                    add_component(new_id, new_name, new_cat, int(new_qty), new_loc)
                    if gen_qr:
                        generate_component_qr(new_id, update_db=True)
                    st.success(f"Added {new_id}")
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))

# --- TAB 3: ISSUE & RETURN ---
with tab_tx:
    col_issue, col_return = st.columns(2)

    with col_issue:
        st.subheader("Issue Hardware")
        if "scanned_component_id" not in st.session_state:
            st.session_state.scanned_component_id = ""

        uploaded_qr = st.file_uploader(
            "Scan QR from Image", type=["png", "jpg", "jpeg"], key="issue_qr_upload"
        )
        if uploaded_qr is not None:
            decoded = _decode_uploaded_qr(uploaded_qr)
            if decoded:
                st.session_state.scanned_component_id = decoded
                st.success(f"Decoded QR: {decoded}")
            else:
                st.warning("Could not read a QR code from that image.")

        if st.button("Scan via Webcam (20s)"):
            try:
                cam_id = scan_qr_from_webcam()
                if cam_id:
                    st.session_state.scanned_component_id = cam_id
                    st.success(f"Webcam decoded: {cam_id}")
                else:
                    st.warning("No QR code detected before timeout/cancel.")
            except Exception as exc:
                st.error(str(exc))

        with st.form("issue_form"):
            comp_id = st.text_input(
                "Component ID *",
                value=st.session_state.scanned_component_id,
                placeholder="CMP-UNO-01",
            )
            student_prn = st.text_input("Student PRN *", placeholder="12610001")
            qty = st.number_input("Quantity", min_value=1, value=1, step=1)
            due_dt = st.date_input("Due Date", value=date.today() + timedelta(days=7))
            remarks = st.text_input("Remarks (optional)")
            if st.form_submit_button("Issue Component", use_container_width=True):
                try:
                    log = issue_component(
                        component_id=comp_id,
                        student_prn=student_prn,
                        quantity=int(qty),
                        due_date=due_dt.isoformat(),
                        remarks=remarks or None,
                    )
                    st.session_state.scanned_component_id = ""
                    st.success(f"Issued! Log #{log['log_id']} due {log['due_date']}.")
                    st.rerun()
                except Exception as exc:
                    st.error(str(exc))

    with col_return:
        st.subheader("Return / Report Damaged")
        active = get_issue_logs(active_only=True)
        if not active:
            st.info("No active checkouts to return.")
        else:
            options = {
                f"#{r['log_id']} — {r['component_id']} ({r['student_prn']}, qty {r['quantity']}, {r['status']})": r[
                    "log_id"
                ]
                for r in active
            }
            with st.form("return_form"):
                chosen_label = st.selectbox("Select Active Log", list(options.keys()))
                ret_status = st.selectbox("Outcome", ["RETURNED", "DAMAGED"])
                ret_remarks = st.text_input("Inspection Remarks")
                if st.form_submit_button("Process Return", use_container_width=True):
                    try:
                        updated = return_component(
                            log_id=options[chosen_label],
                            status=ret_status,
                            remarks=ret_remarks or None,
                        )
                        st.success(f"Log #{updated['log_id']} marked as {updated['status']}.")
                        st.rerun()
                    except Exception as exc:
                        st.error(str(exc))

# --- TAB 4: LOGS & EXPORT ---
with tab_logs:
    st.subheader("Complete Issue & Return History")
    filter_mode = st.radio(
        "Filter",
        ["All", "Active Only", "Overdue Only"],
        horizontal=True,
    )
    logs = get_issue_logs(
        active_only=(filter_mode == "Active Only"),
        overdue_only=(filter_mode == "Overdue Only"),
    )
    if logs:
        df_logs = pd.DataFrame(logs)
        st.dataframe(df_logs, use_container_width=True, hide_index=True)
        st.download_button(
            "Export Logs as CSV",
            data=df_logs.to_csv(index=False).encode("utf-8"),
            file_name=f"labvault_logs_{date.today().isoformat()}.csv",
            mime="text/csv",
        )
    else:
        st.info("No logs match this filter.")