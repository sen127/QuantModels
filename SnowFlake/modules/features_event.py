# features_event.py
# ---------------------------------------------------
# Event-time features for SnowFlake
# Handles fuzzy FDA windows and safe time-to-decision logic
# ---------------------------------------------------

import pandas as pd
import numpy as np
from datetime import datetime

from date_utils import trading_days_between


# ---------------------------------------------------
# Core helpers
# ---------------------------------------------------

def compute_midpoint_date(start_date: pd.Timestamp,
                          end_date: pd.Timestamp) -> pd.Timestamp:
    """
    Midpoint of an event window.
    """
    return start_date + (end_date - start_date) / 2


def compute_window_width(start_date: pd.Timestamp,
                         end_date: pd.Timestamp,
                         trading_calendar) -> int:
    """
    Trading-day width of the event window.
    """
    return trading_days_between(start_date, end_date, trading_calendar)


# ---------------------------------------------------
# Main feature builder
# ---------------------------------------------------

def build_event_features(
    panel_df: pd.DataFrame,
    events_df: pd.DataFrame,
    trading_calendar,
    asof_date: pd.Timestamp
) -> pd.DataFrame:
    """
    Adds event-based features to the price panel.

    Required columns in events_df:
        - ticker
        - window_start_date
        - window_end_date
        - catalyst_type
        - confidence  (high / medium / low)

    Required columns in panel_df:
        - ticker
        - date
    """

    events = events_df.copy()
    panel = panel_df.copy()

    # Ensure datetime
    events["window_start_date"] = pd.to_datetime(events["window_start_date"])
    events["window_end_date"] = pd.to_datetime(events["window_end_date"])

    # Compute midpoint + window width
    events["T0_mid"] = events.apply(
        lambda x: compute_midpoint_date(
            x["window_start_date"], x["window_end_date"]
        ),
        axis=1,
    )

    events["window_width_td"] = events.apply(
        lambda x: compute_window_width(
            x["window_start_date"],
            x["window_end_date"],
            trading_calendar,
        ),
        axis=1,
    )

    # Merge onto panel
    panel = panel.merge(
        events[
            [
                "ticker",
                "catalyst_type",
                "window_start_date",
                "window_end_date",
                "T0_mid",
                "window_width_td",
                "confidence",
            ]
        ],
        on="ticker",
        how="left",
    )

    # Days to T0 midpoint
    panel["days_to_T0"] = panel.apply(
        lambda x: trading_days_between(
            asof_date, x["T0_mid"], trading_calendar
        )
        if pd.notnull(x["T0_mid"])
        else np.nan,
        axis=1,
    )

    # ---------------------------------------------------
    # Confidence & validity flags
    # ---------------------------------------------------

    # Confidence score (numeric)
    confidence_map = {"high": 1.0, "medium": 0.5, "low": 0.0}
    panel["date_confidence_score"] = panel["confidence"].map(confidence_map).fillna(0.0)

    # Too fuzzy window
    panel["window_too_wide"] = panel["window_width_td"] > 45

    # Valid event window
    panel["valid_event_window"] = (
        panel["days_to_T0"].notna()
        & (panel["window_too_wide"] == False)
    )

    # Entry-eligible time window (SnowFlake rule)
    panel["in_entry_window"] = (
        panel["valid_event_window"]
        & (panel["days_to_T0"] >= 10)
        & (panel["days_to_T0"] <= 18)
    )

    # Hard exit flag
    panel["hard_exit_now"] = panel["days_to_T0"] <= 3

    return panel