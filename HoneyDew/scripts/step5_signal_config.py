from __future__ import annotations

# Step 5 single source of truth for class/tag thresholds and priors.

QUALITY_THRESHOLDS = {
    "ats_pct_quiet_ok": 0.583,
    "vol_persist_good": 0.75,
    "vol_persist_skip": 0.85,
    "ret_60d_good": 0.174,
    "ret_60d_negative": 0.0,
    "ret_20d_good": 0.086,
    "latent_good": 16.7,
    "latent_sizeup": 25.0,
    "avwap_slope_mom_good": 0.00124,
    "atr_pct_good": 0.0366,
    "watch_score_good": 80.33,
}

CATALYST_WATCH = {
    "ret_60d_min": 0.15,
    "atr_pct_min": 0.060,
    "ats_pct_min": 0.75,
    "regime": "NEUTRAL",
}

EXPECTED_RETURN_BOUNDS = (-0.20, 0.40)

EXPECTED_RETURN_PRIORS = {
    "LONG_ELITE": 0.0634,
    "LONG_ELITE_SIZEUP": 0.0751,
    "SKIP_TIER_A": 0.0400,
    "SKIP_TIER_B": 0.0454,
    "SKIP_TIER_C": 0.0506,
    "COVERAGE_PREMIUM_A": 0.0617,
    "COVERAGE_PREMIUM_B": 0.0673,
    "COVERAGE": 0.0750,
    "SHORT_PREMIUM": -0.0292,
    "SHORT_STD": -0.0007,
    "SKIP": 0.0000,
    "UNCLASSIFIED": 0.0000,
}

TARGET_HOLD_BDAYS = {
    "LONG_ELITE": 5,
    "SKIP_TIER_A": 3,
    "SKIP_TIER_B": 4,
    "SKIP_TIER_C": 4,
    "COVERAGE_PREMIUM_A": 4,
    "COVERAGE_PREMIUM_B": 4,
    "COVERAGE": 4,
    "SHORT_PREMIUM": 4,
    "SHORT_STD": 3,
    "SKIP": 0,
    "UNCLASSIFIED": 0,
}

BOOK_BY_CLASS = {
    "LONG_ELITE": "PRECISION",
    "SKIP_TIER_A": "PRECISION",
    "SKIP_TIER_B": "PRECISION",
    "SKIP_TIER_C": "PRECISION",
    "COVERAGE_PREMIUM_A": "PRECISION",
    "COVERAGE_PREMIUM_B": "PRECISION",
    "COVERAGE": "COVERAGE",
    "SHORT_PREMIUM": "PRECISION",
    # Premium-only short policy: keep non-premium shorts for diagnostics only.
    "SHORT_STD": "WATCH",
    "SKIP": "WATCH",
    "UNCLASSIFIED": "WATCH",
}

SIZE_MULT_BY_CLASS = {
    "LONG_ELITE": 1.00,
    "LONG_ELITE_SIZEUP": 1.25,
    "SKIP_TIER_A": 1.25,
    "SKIP_TIER_B": 1.25,
    "SKIP_TIER_C": 1.00,
    "COVERAGE_PREMIUM_A": 1.00,
    "COVERAGE_PREMIUM_B": 1.00,
    "COVERAGE": 0.75,
    "SHORT_PREMIUM": 1.00,
    "SHORT_STD": 0.50,
    "SKIP": 0.00,
    "UNCLASSIFIED": 0.00,
}

QUALITY_BANDS = [
    ("TRASH", 0, 2),
    ("MARGINAL", 3, 4),
    ("GOOD", 5, 6),
    ("PREMIUM", 7, 8),
    ("ELITE", 9, 10),
]

CLASS_PRIORITY = {
    "LONG_ELITE": 700,
    "SKIP_TIER_A": 690,
    "SKIP_TIER_B": 680,
    "SKIP_TIER_C": 670,
    "COVERAGE_PREMIUM_B": 660,
    "COVERAGE_PREMIUM_A": 650,
    "COVERAGE": 500,
    "SHORT_PREMIUM": 450,
    "SHORT_STD": 100,
    "SKIP": 0,
    "UNCLASSIFIED": 0,
}

KELLY_PRIORS = {
    # avg_win/avg_loss are expressed as absolute return fractions (not percents).
    "LONG_ELITE": {"p": 0.919, "avg_win": 0.0634, "avg_loss": 0.0162},
    "LONG_ELITE_SIZEUP": {"p": 0.919, "avg_win": 0.0751, "avg_loss": 0.0162},
    "SKIP_TIER_A": {"p": 0.950, "avg_win": 0.0360, "avg_loss": 0.0100},
    "SKIP_TIER_B": {"p": 0.950, "avg_win": 0.0440, "avg_loss": 0.0100},
    "SKIP_TIER_C": {"p": 0.900, "avg_win": 0.0470, "avg_loss": 0.0150},
    "COVERAGE_PREMIUM_A": {"p": 0.917, "avg_win": 0.0617, "avg_loss": 0.0158},
    "COVERAGE_PREMIUM_B": {"p": 0.941, "avg_win": 0.0673, "avg_loss": 0.0035},
    "COVERAGE": {"p": 0.587, "avg_win": 0.0950, "avg_loss": 0.0800},
    # Conservative prior: resolved in-sample N is still tiny.
    "SHORT_PREMIUM": {"p": 0.900, "avg_win": 0.0400, "avg_loss": 0.0200},
    "SHORT_STD": {"p": 0.600, "avg_win": 0.0118, "avg_loss": 0.0190},
}

RISK_SETTINGS = {
    "kelly_fraction": 0.25,
    "kelly_clip_max": 0.15,
    "default_p": 0.50,
    "default_avg_win": 0.03,
    "default_avg_loss": 0.03,
}

REPLACEMENT_POLICY = {
    "enabled": True,
    "min_age_bdays": 3,
    "min_rr_edge": 0.50,
    "min_score_edge": 2,
    # Avoid cross-side forced flips by default (e.g., short replacing long).
    "same_side_only": True,
    "incoming_allowed_classes": [
        "LONG_ELITE",
        "SKIP_TIER_A",
        "SKIP_TIER_B",
        "SKIP_TIER_C",
        "COVERAGE_PREMIUM_B",
        "COVERAGE_PREMIUM_A",
        "SHORT_PREMIUM",
    ],
    # Never downgrade LONG_ELITE unless the incoming class is still top precision.
    "long_elite_protect_classes": ["LONG_ELITE", "SKIP_TIER_A", "SKIP_TIER_B"],
    "reason_code": "REP_ELITE_UPGRADE",
}

MODEL_EXPECTED_RETURN_FIELDS = [
    "expected_return",
    "model_expected_return",
    "predicted_return",
    "pred_return_4d",
    "predicted_ret_4d",
]
