from config_utils import get_config, ConfigKey
import os
import re
from datetime import datetime, timedelta

import matplotlib.pyplot as plt
import numpy as np

IMGS_DIR_NAME = "imgs"
PREDICT_DIR_NAME = "imgs_predict"

DEFAULT_PREDICT = "3m"
DEFAULT_TREND_WINDOW_DAYS = 183  # "latest trend" = last ~6 months of data

_HORIZON_RE = re.compile(r"^\s*(\d+)\s*(d|days?|w|weeks?|m|months?|y|yrs?|years?)\s*$", re.IGNORECASE)
_UNIT_DAYS = {"d": 1.0, "w": 7.0, "m": 30.44, "y": 365.25}


def parse_horizon(text):
    """
    Parse a projection horizon like "3m", "6 months", "2w", "1y", "90d".
    Returns (days: float, label: str), e.g. (91.32, "3m").
    Raises ValueError on bad input.
    """
    m = _HORIZON_RE.match(str(text))
    if not m:
        raise ValueError(f"invalid horizon {text!r}; use e.g. 3m, 6m, 1y, 2w, 90d")
    n = int(m.group(1))
    unit = m.group(2).lower()
    unit = "y" if unit.startswith("y") else unit[0]
    if n <= 0:
        raise ValueError(f"horizon must be positive, got {text!r}")
    return n * _UNIT_DAYS[unit], f"{n}{unit}"


def _to_date(d):
    return datetime.strptime(d, "%Y%m%d")


def fit_projection(exercise_data, horizon_days, window_days=DEFAULT_TREND_WINDOW_DAYS):
    """
    Linear-regression projection of the per-date AVERAGE weight.

    Only dates within `window_days` of the most recent date are used (latest trend).
    Returns None if fewer than 2 distinct dates are in the window, else a dict:
      dates:            the dates used (sorted "YYYYMMDD" strings)
      means:            the per-date averages used
      fitted:           the regression line's value at each used date
      slope_per_day, intercept (x = days since the first used date)
      last_date:        the most recent date (datetime)
      target_date:      last_date + horizon (datetime)
      projected:        the regression value at target_date
    """
    dates = sorted(d for d, ws in exercise_data.items() if ws)
    if not dates:
        return None

    last = _to_date(dates[-1])
    cutoff = last - timedelta(days=window_days)
    used = [d for d in dates if _to_date(d) >= cutoff]
    if len(used) < 2:
        return None

    t0 = _to_date(used[0])
    x = np.array([(_to_date(d) - t0).days for d in used], dtype=float)
    y = np.array([float(np.mean(exercise_data[d])) for d in used], dtype=float)
    if np.ptp(x) == 0:
        return None

    slope, intercept = np.polyfit(x, y, 1)
    target = last + timedelta(days=horizon_days)
    x_target = (target - t0).days

    return {
        "dates": used,
        "means": y.tolist(),
        "fitted": (slope * x + intercept).tolist(),
        "slope_per_day": float(slope),
        "intercept": float(intercept),
        "last_date": last,
        "target_date": target,
        "projected": float(slope * x_target + intercept),
    }


def plot_filename(exercise_name, predict_label=None):
    """File name for an exercise's chart; projection charts get a __<label> suffix."""
    base = "_".join(str(exercise_name).split(" "))
    if predict_label:
        return f"{base}__predict_{predict_label}.png"
    return base + ".png"

def annotate_years(dates):
    
    prev_year = None
    ymax = plt.ylim()[1]

    for i, d in enumerate(dates, start=1): # boxplot positions are 1-based
        year = d[:4]

        if prev_year is not None and year != prev_year:
            x = i - 0.5 # between years looks nicer

            # vertical line
            plt.axvline(
                x=x,
                linestyle="--",
                linewidth=1,
                alpha=0.5
            )

            # year label at top
            plt.text(
                x,
                ymax,
                year,
                ha="center",
                va="bottom",
                fontsize=9,
                alpha=0.7
            )

        prev_year = year

def get_personal_record(weights):
    if not weights:
        return None, None  # row_idx, max_value

    max_value = None
    max_row_idx = None

    for i, row in enumerate(weights):
        if not row:
            continue
        row_max = max(row)
        if (max_value is None) or (row_max > max_value):
            max_value = row_max
            max_row_idx = i

    return max_row_idx, max_value

def annotate_personal_record(weights):
    """
    Annotate the global max weight across all dates:
    - horizontal line at max weight
    - asterisk label at top (aligned with boxplot)
    """
    if not weights:
        return None

    max_row_idx, max_value = get_personal_record(weights)
    if max_value is None:
        return None

    # Horizontal PR line
    plt.axhline(
        y=max_value,
        linestyle="-",     # solid line
        linewidth=2,       # bold
        color="green",
    )

    ymax = plt.ylim()[0] # place at bottom of the graph to align with xticks.
    plt.text(
        max_row_idx + 1,  # boxplot positions are 1-based
        ymax,
        "*",
        ha="center",
        va="bottom",
        fontsize=24,          # make it chonky
        fontweight="bold",
        color="green",
        alpha=0.95
    )


def annotate_projection(dates, proj, horizon_label, unit):
    """
    Draw the regression on the categorical boxplot axis and add one extra
    "+<horizon>" slot at the right end for the projected value.
    """
    n = len(dates)
    pos = {d: i for i, d in enumerate(dates, start=1)}  # boxplot positions are 1-based
    xs = [pos[d] for d in proj["dates"]]

    # per-date averages used in the fit + the fitted line
    plt.plot(xs, proj["means"], "o", color="tab:orange", markersize=4, alpha=0.8, label="avg / date (fit window)")
    plt.plot(xs, proj["fitted"], "-", color="tab:red", linewidth=1.5, alpha=0.9, label="trend")

    # dashed projection from the latest date to the extra slot
    x_proj = n + 1
    plt.plot([xs[-1], x_proj], [proj["fitted"][-1], proj["projected"]], "--", color="tab:red", linewidth=1.5)
    plt.plot([x_proj], [proj["projected"]], "D", color="tab:red", markersize=7)
    plt.annotate(
        f"{proj['projected']:.1f} {unit}",
        (x_proj, proj["projected"]),
        textcoords="offset points", xytext=(0, 8), ha="center", fontsize=9, color="tab:red", fontweight="bold",
    )

    labels = list(dates) + [f"+{horizon_label}\n{proj['target_date']:%Y%m%d}"]
    plt.xticks(range(1, n + 2), labels)
    plt.xlim(0.5, n + 1.5)
    plt.legend(loc="upper left", fontsize=7)


def plot_exercise_boxplot(exercise_name, exercise_data, show_plot, predict=None, out_dir=None):
    """
    exercise_data: dict[date] -> list[weights]
    predict: optional horizon string ("3m", "1y", ...). When set, adds a linear-regression
             projection of the per-date average over the last ~6 months, and saves to
             imgs_predict/<name>__predict_<label>.png instead of imgs/<name>.png.
    Returns the saved file path (or None if there was nothing to plot).
    """

    # sort things.
    dates = sorted(exercise_data.keys())
    weights = [exercise_data[d] for d in dates]

    if not weights:
        return None

    horizon_days, horizon_label = parse_horizon(predict) if predict else (None, None)
    is_reps = exercise_name in get_config(ConfigKey.REP_EXERCISES)
    unit = "reps" if is_reps else "lbs"

    # size things.
    plt.figure(figsize=(8, 4))

    # plot things.
    # tick labels set separately: boxplot's labels= kwarg was renamed in newer matplotlib
    plt.boxplot(weights, showfliers=True)
    plt.xticks(range(1, len(dates) + 1), dates)
    annotate_years(dates)
    annotate_personal_record(weights)

    # label things.
    date_index, pr = get_personal_record(weights)
    title = f"{exercise_name}\n{dates[date_index]}:{pr}\nn_datapoints={len(dates)}"

    if predict:
        proj = fit_projection(exercise_data, horizon_days)
        if proj is None:
            title += f"\nprojection +{horizon_label}: not enough data (need 2+ dates in the last 6 months)"
        else:
            per_month = proj["slope_per_day"] * _UNIT_DAYS["m"]
            title += (f"\nprojection +{horizon_label}: {proj['projected']:.1f} {unit} "
                      f"(trend {per_month:+.1f} {unit}/mo, last 6m, n={len(proj['dates'])})")
            annotate_projection(dates, proj, horizon_label, unit)

    plt.title(title, pad=20)
    plt.xlabel("Date")
    plt.ylabel("Repetitions (count)" if is_reps else "Weight (lbs)")

    plt.xticks(rotation=45, ha='right', rotation_mode='anchor')

    plt.tight_layout()

    if out_dir is None:
        out_dir = os.path.join(".", PREDICT_DIR_NAME if predict else IMGS_DIR_NAME)
    os.makedirs(out_dir, exist_ok=True)
    out_path = os.path.join(out_dir, plot_filename(exercise_name, horizon_label))

    # write to a temp file then rename, so a concurrent reader never sees a half-written PNG
    tmp_path = out_path + f".{os.getpid()}.tmp.png"
    plt.savefig(tmp_path)
    os.replace(tmp_path, out_path)

    if show_plot:
        plt.show()

    return out_path
