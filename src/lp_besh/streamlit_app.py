"""Streamlit dashboard for customer hourly-pricing comparisons."""

from __future__ import annotations

import logging
import re
from pathlib import Path

import altair as alt
import pandas as pd
import streamlit as st

from lp_besh.customer_usage import CustomerUsage, read_customer_usage
from lp_besh.dashboard_analysis import (
    calculate_scenario,
    combine_hourly_results,
    combine_missing_pairs,
    daily_cost_frame,
    hourly_price_profile,
    load_price_dataframe,
    load_rows_to_dataframe,
    meter_cost_frame,
    monthly_cost_frame,
)
from lp_besh.parsers import CsvDataError


PROJECT_ROOT = Path(__file__).resolve().parents[2]
REALTIME_PRICE_FILE = PROJECT_ROOT / "comed_realtime_hourly_pricing.csv"
DAY_AHEAD_PRICE_FILE = PROJECT_ROOT / "comed_day_ahead_hourly_pricing.csv"
LOGGER = logging.getLogger(__name__)


def main() -> None:
    st.set_page_config(
        page_title="ComEd Hourly Pricing Calculator",
        layout="wide",
    )
    st.title("ComEd Hourly Pricing Calculator")
    st.caption(
        "Compare a customer's estimated energy cost "
        "against ComEd day-ahead and settled real-time hourly prices."
    )

    _render_sidebar_status()

    with st.sidebar:
        st.caption("On-peak rule: weekdays HE 7-23, excluding NERC holidays.")

    uploaded_files = st.file_uploader(
        "Upload the customer's ComEd usage files (CSV)",
        type=["csv"],
        accept_multiple_files=True,
        help="The format is detected from each file's contents, so file names don't matter.",
    )
    if not uploaded_files:
        _render_empty_state()
        return

    try:
        usage = read_customer_usage((file.name, file.getvalue()) for file in uploaded_files)
    except CsvDataError as exc:
        st.error(plain_text(str(exc)))
        return

    load_df = load_rows_to_dataframe(usage.combined)
    try:
        price_frames = {
            "Day-ahead": load_price_dataframe(DAY_AHEAD_PRICE_FILE),
            "Real-time": load_price_dataframe(REALTIME_PRICE_FILE),
        }
        results = [
            calculate_scenario(label=label, load_df=load_df, price_df=price_df)
            for label, price_df in price_frames.items()
        ]
        meter_costs = meter_cost_frame(usage.meters, price_frames)
    except Exception as exc:
        LOGGER.exception("Could not calculate dashboard scenarios")
        st.error(plain_text(f"Could not calculate scenarios: {exc}"))
        return

    _render_upload_notices(usage)
    _render_load_context(load_df, usage)
    _render_coverage_warnings(results)
    _render_pair_coverage(results)

    overview_tab, charts_tab, detail_tab = st.tabs(["Overview", "Charts", "Hourly detail"])
    with overview_tab:
        _render_overview(results)
        _render_meters(meter_costs)
    with charts_tab:
        _render_charts(results)
    with detail_tab:
        _render_detail(results)


def _render_sidebar_status() -> None:
    with st.sidebar:
        st.header("Price sources")
        for label, path in [
            ("Real-time", REALTIME_PRICE_FILE),
            ("Day-ahead", DAY_AHEAD_PRICE_FILE),
        ]:
            if path.exists():
                size_mb = path.stat().st_size / (1024 * 1024)
                st.success(f"{label}: {size_mb:.1f} MB")
            else:
                st.error(f"{label}: missing")


def _render_empty_state() -> None:
    st.info("Upload one or more files to see costs. Two ComEd formats are recognised:")
    col1, col2 = st.columns(2)
    with col1:
        st.subheader("AI interval usage")
        st.caption("One row per meter per day. If you upload one, DEMAND files are left out.")
        st.code("METER_NBR,RECORDING_DT,CHANNEL_NBR,KW_INTERVAL_1,...", language="csv")
    with col2:
        st.subheader("DEMAND")
        st.caption("One row per half hour. You can upload several periods together.")
        st.code("Type,Meter,Date,Start Time,Demand,Demand Unit,...", language="csv")


def _render_upload_notices(usage: CustomerUsage) -> None:
    for file in usage.rejected_files:
        st.warning(plain_text(f"Not used: {file.name}. {file.reason}"))
    for notice in usage.notices:
        st.info(plain_text(notice))


def _render_load_context(load_df: pd.DataFrame, usage: CustomerUsage) -> None:
    first = load_df["interval_start"].min().strftime("%Y-%m-%d %H:%M")
    last = load_df["interval_start"].max().strftime("%Y-%m-%d %H:%M")
    total_kwh = load_df["kwh"].sum()

    st.subheader("Uploaded usage")
    st.caption(plain_text(f"{usage.format.value.upper()} format: {', '.join(usage.used_files)}"))
    col1, col2, col3, col4 = st.columns(4)
    col1.metric("Meters", f"{len(usage.meters):,}")
    col2.metric("Hours of usage", f"{len(load_df):,}")
    col3.metric("Uploaded kWh", f"{total_kwh:,.0f}")
    col4.metric("Date range", f"{first} to {last}")


def _render_coverage_warnings(results) -> None:
    messages = []
    for result in results:
        missing = int(result.summary["missing_price_hours"] or 0)
        if missing:
            coverage = float(result.summary["coverage_pct"] or 0.0)
            messages.append(f"{result.label}: {missing:,} load hours did not match a price row ({coverage:.1f}% coverage).")
        if "price_quality" in result.hourly.columns:
            imputed = int((result.hourly["price_quality"] == "imputed_missing_hour").sum())
            if imputed:
                messages.append(f"{result.label}: {imputed:,} matched hours use imputed prices because no source price points were available.")
    if messages:
        st.warning(" ".join(messages))


def _render_pair_coverage(results) -> None:
    rows = []
    for result in results:
        summary = result.summary
        rows.append(
            {
                "Scenario": result.label,
                "Requested load-price pairs": int(summary["total_load_hours"] or 0),
                "Calculated pairs": int(summary["matched_hours"] or 0),
                "Skipped missing-price pairs": int(summary["missing_price_hours"] or 0),
                "Coverage": f"{float(summary['coverage_pct'] or 0.0):.1f}%",
                "On-peak calculated pairs": int(summary["on_peak_matched_hours"] or 0),
                "Off-peak calculated pairs": int(summary["off_peak_matched_hours"] or 0),
            }
        )

    st.subheader("Pair coverage")
    st.dataframe(pd.DataFrame(rows), use_container_width=True, hide_index=True)

    missing = combine_missing_pairs(results)
    if missing.empty:
        return

    detail = missing[
        _available_columns(
            missing,
            [
                "scenario",
                "interval_start",
                "date",
                "hour_ending",
                "period",
                "kwh",
            ],
        )
    ].sort_values(["interval_start", "scenario"])
    with st.expander("Missing load-price pairs excluded from cost totals", expanded=True):
        st.dataframe(detail, use_container_width=True, hide_index=True)
        st.download_button(
            "Download missing pairs CSV",
            data=detail.to_csv(index=False).encode("utf-8"),
            file_name="missing_load_price_pairs.csv",
            mime="text/csv",
        )


def _render_overview(results) -> None:
    st.subheader("Scenario totals")
    cols = st.columns(len(results))
    for col, result in zip(cols, results, strict=False):
        summary = result.summary
        with col:
            st.metric(f"{result.label} cost", _money(float(summary["total_cost"] or 0.0)))
            st.metric("Effective price", _rate(float(summary["effective_price_per_kwh"] or 0.0)))
            st.caption(
                f"{int(summary['matched_hours'] or 0):,} matched hours; "
                f"{float(summary['coverage_pct'] or 0.0):.1f}% coverage"
            )

    st.subheader("On-peak vs off-peak")
    peak_rows = []
    for result in results:
        frame = result.peak_summary.copy()
        frame.insert(0, "scenario", result.label)
        peak_rows.append(frame)
    peak_df = pd.concat(peak_rows, ignore_index=True) if peak_rows else pd.DataFrame()
    if peak_df.empty:
        st.info("No matched priced hours available for peak/off-peak summary.")
    else:
        display = peak_df.copy()
        display["cost"] = display["cost"].map(_money)
        display["kwh"] = display["kwh"].map(lambda value: f"{value:,.0f}")
        display["effective_price_per_kwh"] = display["effective_price_per_kwh"].map(_rate)
        display = display.rename(
            columns={
                "scenario": "Scenario",
                "period": "Period",
                "kwh": "kWh",
                "cost": "Cost",
                "effective_price_per_kwh": "Effective price",
                "hours": "Calculated pairs",
            }
        )
        st.dataframe(display, use_container_width=True, hide_index=True)


def _render_meters(meter_costs: pd.DataFrame) -> None:
    st.subheader("Cost by meter")
    display = pd.DataFrame(
        {
            "Meter": meter_costs["meter"],
            "Scenario": meter_costs["scenario"],
            "kWh": meter_costs["kwh"].map(lambda value: f"{value:,.0f}"),
            "Cost": meter_costs["cost"].map(_money),
            "Effective price": meter_costs["effective_price_per_kwh"].map(_rate),
            "Hours without a price": meter_costs["missing_price_hours"],
        }
    )
    st.dataframe(display, use_container_width=True, hide_index=True)


def _render_charts(results) -> None:
    monthly = monthly_cost_frame(results)
    if not monthly.empty:
        st.subheader("Monthly cost")
        st.altair_chart(
            alt.Chart(monthly)
            .mark_line(point=False)
            .encode(
                x=alt.X("month:T", title="Month"),
                y=alt.Y("cost:Q", title="Cost ($)"),
                color=alt.Color("scenario:N", title="Scenario"),
                tooltip=[
                    alt.Tooltip("month:T", title="Month", format="%Y-%m"),
                    alt.Tooltip("scenario:N", title="Scenario"),
                    alt.Tooltip("cost:Q", title="Cost", format="$,.2f"),
                    alt.Tooltip("kwh:Q", title="kWh", format=",.0f"),
                ],
            )
            .properties(height=280),
            use_container_width=True,
        )

    profile = hourly_price_profile(results)
    if not profile.empty:
        st.subheader("Average hourly price shape")
        st.altair_chart(
            alt.Chart(profile)
            .mark_line(point=True)
            .encode(
                x=alt.X("hour_ending:O", title="Hour ending"),
                y=alt.Y("price:Q", title="Average $/kWh"),
                color=alt.Color("scenario:N", title="Scenario"),
                tooltip=[
                    alt.Tooltip("hour_ending:O", title="HE"),
                    alt.Tooltip("scenario:N", title="Scenario"),
                    alt.Tooltip("price:Q", title="$/kWh", format=".4f"),
                ],
            )
            .properties(height=280),
            use_container_width=True,
        )

    combined = combine_hourly_results(results)
    if not combined.empty:
        peak = (
            combined.groupby(["scenario", "period"], as_index=False)
            .agg(cost=("cost", "sum"), kwh=("kwh", "sum"))
        )
        peak["effective_price_per_kwh"] = peak["cost"] / peak["kwh"]
        st.subheader("Peak/off-peak effective price")
        st.altair_chart(
            alt.Chart(peak)
            .mark_bar()
            .encode(
                x=alt.X("scenario:N", title="Scenario"),
                y=alt.Y("effective_price_per_kwh:Q", title="Effective $/kWh"),
                color=alt.Color("period:N", title="Period"),
                xOffset="period:N",
                tooltip=[
                    alt.Tooltip("scenario:N", title="Scenario"),
                    alt.Tooltip("period:N", title="Period"),
                    alt.Tooltip("effective_price_per_kwh:Q", title="$/kWh", format=".4f"),
                    alt.Tooltip("cost:Q", title="Cost", format="$,.2f"),
                    alt.Tooltip("kwh:Q", title="kWh", format=",.0f"),
                ],
            )
            .properties(height=280),
            use_container_width=True,
        )

    daily = daily_cost_frame(results)
    if not daily.empty:
        st.subheader("Daily cost")
        st.altair_chart(
            alt.Chart(daily)
            .mark_line(point=False)
            .encode(
                x=alt.X("date:T", title="Date"),
                y=alt.Y("cost:Q", title="Daily cost ($)"),
                color=alt.Color("scenario:N", title="Scenario"),
                tooltip=[
                    alt.Tooltip("date:T", title="Date"),
                    alt.Tooltip("scenario:N", title="Scenario"),
                    alt.Tooltip("cost:Q", title="Cost", format="$,.2f"),
                ],
            )
            .properties(height=280),
            use_container_width=True,
        )


def _render_detail(results) -> None:
    combined = combine_hourly_results(results)
    if combined.empty:
        st.info("No matched hourly rows available.")
        return

    detail = combined[
        _available_columns(
            combined,
            [
            "scenario",
            "interval_start",
            "date",
            "hour_ending",
            "period",
            "kwh",
            "price",
            "raw_point_count",
            "price_quality",
            "source",
            "cost",
            ],
        )
    ].sort_values(["interval_start", "scenario"])
    st.dataframe(detail, use_container_width=True, hide_index=True)
    st.download_button(
        "Download hourly comparison CSV",
        data=detail.to_csv(index=False).encode("utf-8"),
        file_name="hourly_pricing_comparison.csv",
        mime="text/csv",
    )


def plain_text(text: str) -> str:
    """Escape Markdown, so file names and contents can't format the page or load images."""

    return re.sub(r"([\\`*_{}\[\]()<>#+\-.!|~$:&])", r"\\\1", text)


def _money(value: float) -> str:
    return f"${value:,.2f}"


def _rate(value: float) -> str:
    return f"${value:.4f}/kWh"


def _available_columns(frame: pd.DataFrame, columns: list[str]) -> list[str]:
    return [column for column in columns if column in frame.columns]


if __name__ == "__main__":
    main()
