
import streamlit as st

from dashboard import services


def _load_scenarios() -> list[dict]:
    """Load only the public scenario information."""
    try:
        result = services.get_chaos_scenarios()
    except Exception as exc:
        st.error(f"Could not load chaos scenarios: {type(exc).__name__}")
        return []

    if not isinstance(result, dict) or not result.get("ok"):
        message = result.get("message", "The scenario service returned an error.") \
            if isinstance(result, dict) else "Invalid scenario response."
        st.error(message)
        return []

    scenarios = result.get("scenarios", [])
    if not isinstance(scenarios, list):
        st.error("The scenario service returned an invalid scenario list.")
        return []

    return [
        item for item in scenarios
        if isinstance(item, dict)
        and item.get("scenario_id")
        and item.get("title")
    ]


def _load_status() -> dict | None:
    """Read current active-run status."""
    try:
        result = services.get_chaos_status()
    except Exception as exc:
        st.error(f"Could not retrieve chaos status: {type(exc).__name__}")
        return None

    if not isinstance(result, dict) or not result.get("ok"):
        message = result.get("message", "The status service returned an error.") \
            if isinstance(result, dict) else "Invalid status response."
        st.error(message)
        return None

    return result


def _show_action_result(result: dict, action: str) -> None:
    """Display the public result returned by the injector."""
    if not isinstance(result, dict):
        st.error(f"{action} returned an invalid response.")
        return

    if result.get("ok"):
        if action == "Injection":
            st.success(
                f"Failure injection started. Run ID: {result.get('run_id', '—')}"
            )
            if result.get("injection_timestamp"):
                st.caption(f"Started: {result['injection_timestamp']}")
        else:
            if result.get("reset"):
                st.success(
                    f"Failure reset successfully. Run ID: {result.get('run_id', '—')}"
                )
                st.caption(
                    f"Time to healthy: "
                    f"{result.get('seconds_to_healthy', '—')} seconds"
                )
            else:
                st.info(result.get("message", "No active failure needed resetting."))
        return

    error_code = result.get("error_code", "UNKNOWN_ERROR")
    message = result.get("message", "The operation could not be completed.")
    st.error(f"{action} failed ({error_code}): {message}")


def render() -> None:
    st.header("Chaos Testing")
    st.caption(
        "Controlled failure injection for project testing. "
        "Use only when the team is ready to run an experiment."
    )

    st.warning(
        "Chaos testing can temporarily stop or affect project services. "
        "Coordinate with the team before starting an injection."
    )

    if st.button("Refresh chaos status", key="refresh_chaos_status"):
        st.rerun()

    status = _load_status()

    if status is None:
        st.info("The current run status is unavailable.")
        active = None
        active_run_id = None
    else:
        active = bool(status.get("active"))
        active_run_id = status.get("run_id")

        if active:
            st.error("An active or incomplete chaos run exists.")
            st.write(f"**Run ID:** {active_run_id or 'Not provided'}")
            st.caption(
                "Reset this run before starting another injection. "
                "If reset fails, investigate the reported error before retrying."
            )
        else:
            st.success("No active chaos run. The injector reports an idle state.")

    st.divider()
    st.subheader("Available scenarios")

    scenarios = _load_scenarios()
    if not scenarios:
        st.info("No scenarios are currently available.")
        return

    scenario_titles = {
        item["scenario_id"]: item["title"]
        for item in scenarios
    }
    scenario_ids = list(scenario_titles)

    selected_scenarios = st.multiselect(
        "Select scenario(s)",
        options=scenario_ids,
        format_func=lambda scenario_id: (
            f"{scenario_titles[scenario_id]} ({scenario_id})"
        ),
        key="chaos_selected_scenarios",
        disabled=(active is not False),
    )

    custom_run_id = st.text_input(
        "Run ID (optional)",
        placeholder="Leave blank to generate automatically",
        key="chaos_custom_run_id",
        disabled=(active is not False),
        help="Use a unique ID containing only letters, numbers, periods, underscores, or hyphens.",
    ).strip()

    confirm_injection = st.checkbox(
        "I have coordinated with the team and confirm that these failures may affect running services.",
        key="confirm_chaos_injection",
        disabled=(active is not False),
    )

    if st.button(
        "Inject selected failure(s)",
        key="inject_chaos_failure",
        type="primary",
        disabled=(
            active is not False
            or not selected_scenarios
            or not confirm_injection
        ),
    ):
        try:
            result = services.inject_chaos_failure(
                selected_scenarios,
                custom_run_id or None,
            )
        except Exception as exc:
            st.error(f"Injection request failed: {type(exc).__name__}")
        else:
            _show_action_result(result, "Injection")

        updated_status = _load_status()

        if updated_status is None:
            active = None
            active_run_id = None
        else:
            active = bool(updated_status.get("active"))
            active_run_id = updated_status.get("run_id")

        if active is True:
            st.error(
                f"Active run: {active_run_id or 'ID unavailable'}"
            )

    st.divider()
    st.subheader("Reset failure")

    if active is True:
        confirm_reset = st.checkbox(
            "I confirm that the active chaos run should be reset.",
            key="confirm_chaos_reset",
        )

        if st.button(
            "Reset active failure",
            key="reset_chaos_failure",
            disabled=not confirm_reset,
        ):
            try:
                result = services.reset_chaos_failure(active_run_id)
            except Exception as exc:
                st.error(f"Reset request failed: {type(exc).__name__}")
            else:
                _show_action_result(result, "Reset")

            updated_status = _load_status()

            if updated_status is None:
                active = None
                active_run_id = None
            else:
                active = bool(updated_status.get("active"))
                active_run_id = updated_status.get("run_id")

            if active is True:
                st.warning(
                    "The injector still reports an active or incomplete run. "
                    "Do not start another injection."
                )
            elif active is False:
                st.success("The injector now reports no active run.")

    elif active is False:
        st.info("There is no active run to reset.")

    else:
        st.info("Reset is unavailable until the injector status can be checked.")
