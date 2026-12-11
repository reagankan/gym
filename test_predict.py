import os
import subprocess
import sys

import pytest

from plot_utils import fit_projection, parse_horizon, plot_filename


# ---------- parse_horizon ----------

@pytest.mark.parametrize("text,days,label", [
    ("3m", 3 * 30.44, "3m"),
    ("6 months", 6 * 30.44, "6m"),
    ("1y", 365.25, "1y"),
    ("2years", 2 * 365.25, "2y"),
    ("2w", 14.0, "2w"),
    ("90d", 90.0, "90d"),
    ("1M", 30.44, "1m"),
])
def test_parse_horizon_valid(text, days, label):
    d, l = parse_horizon(text)
    assert d == pytest.approx(days)
    assert l == label


@pytest.mark.parametrize("text", ["", "m", "3", "3x", "-1m", "0m", "1.5m", "../etc"])
def test_parse_horizon_invalid(text):
    with pytest.raises(ValueError):
        parse_horizon(text)


# ---------- fit_projection ----------

def test_fit_projection_linear_trend_uses_per_date_average():
    # averages: 100, 110, 120 at 0, 10, 20 days  ->  +1 lb/day
    data = {
        "20260101": [90, 110],
        "20260111": [110],
        "20260121": [115, 125],
    }
    proj = fit_projection(data, horizon_days=10)
    assert proj["means"] == pytest.approx([100, 110, 120])
    assert proj["slope_per_day"] == pytest.approx(1.0)
    assert proj["projected"] == pytest.approx(130.0)
    assert proj["target_date"].strftime("%Y%m%d") == "20260131"


def test_fit_projection_only_uses_last_six_months():
    data = {
        "20250101": [500],          # >6 months before the last date: ignored
        "20260101": [100],
        "20260201": [100],
    }
    proj = fit_projection(data, horizon_days=30)
    assert proj["dates"] == ["20260101", "20260201"]
    assert proj["slope_per_day"] == pytest.approx(0.0, abs=1e-9)
    assert proj["projected"] == pytest.approx(100.0)


def test_fit_projection_needs_two_dates_in_window():
    assert fit_projection({"20260101": [100]}, 30) is None
    assert fit_projection({"20250101": [100], "20260201": [100]}, 30) is None
    assert fit_projection({}, 30) is None


def test_plot_filename():
    assert plot_filename("bench. dumbbells.") == "bench._dumbbells..png"
    assert plot_filename("bench. dumbbells.", "3m") == "bench._dumbbells.__predict_3m.png"


# ---------- server endpoint ----------

@pytest.fixture
def client():
    from server import app
    app.config["TESTING"] = True
    with app.test_client() as c:
        yield c


def _some_exercise_png(client):
    from server import _exercises_by_filename
    by_filename, _ = _exercises_by_filename()
    # pick the exercise with the most dates so a projection exists
    return max(by_filename, key=lambda f: len(by_filename[f][1]))


def test_plot_endpoint_generates_projection_png(client):
    name = _some_exercise_png(client)
    resp = client.get(f"/api/plot/{name}?predict=3m")
    assert resp.status_code == 200
    assert resp.mimetype == "image/png"
    assert resp.data[:8] == b"\x89PNG\r\n\x1a\n"
    from server import PREDICT_DIR
    assert os.path.exists(os.path.join(PREDICT_DIR, name[:-4] + "__predict_3m.png"))


def test_plot_endpoint_bad_horizon_is_400(client):
    name = _some_exercise_png(client)
    resp = client.get(f"/api/plot/{name}?predict=banana")
    assert resp.status_code == 400


def test_plot_endpoint_unknown_exercise_is_404(client):
    resp = client.get("/api/plot/not_a_real_exercise.png?predict=3m")
    assert resp.status_code == 404


def test_index_has_projection_toggle(client):
    resp = client.get("/")
    assert b"btn-predict" in resp.data
    assert b"{{PREDICT}}" not in resp.data


# ---------- CLI ----------

def test_cli_predict_requires_process_cache():
    r = subprocess.run([sys.executable, "main.py", "--predict"], capture_output=True, text=True,
                       cwd=os.path.dirname(os.path.abspath(__file__)))
    assert r.returncode != 0
    assert "--predict requires --process-cache" in r.stderr


def test_cli_predict_rejects_bad_horizon():
    r = subprocess.run([sys.executable, "main.py", "--process-cache", "all", "--predict", "soon"],
                       capture_output=True, text=True, cwd=os.path.dirname(os.path.abspath(__file__)))
    assert r.returncode != 0
    assert "invalid horizon" in r.stderr
