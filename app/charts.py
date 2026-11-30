"""Pick a sensible chart for a result table, and draw it with Plotly.

  one number               -> a big metric tile
  a date column + numbers  -> line chart (trend)
  a category + a number    -> bar chart (comparison)
  two numbers              -> scatter plot (relationship)
  anything else            -> just the table
"""

import datetime as dt
from dataclasses import asdict, dataclass, field

import pandas as pd

# Colours assigned in this fixed order, so a category keeps its colour across charts
SERIES_COLORS = ["#2a78d6", "#eb6834", "#1baf7a", "#eda100", "#e87ba4", "#008300", "#6250d6", "#e34948"]
TIME_WORDS = ("date", "day", "week", "month", "quarter", "year", "period")


@dataclass
class ChartSpec:
    type: str                      # metric | line | bar | scatter | table | none
    x: str | None = None
    y: list[str] = field(default_factory=list)
    color: str | None = None
    horizontal: bool = False
    reason: str = ""

    def to_dict(self) -> dict:
        return asdict(self)


def _is_time(series: pd.Series) -> bool:
    if pd.api.types.is_datetime64_any_dtype(series):
        return True
    sample = series.dropna().head(20)
    return len(sample) > 0 and all(isinstance(v, (dt.date, dt.datetime)) for v in sample)


def _is_numeric(series: pd.Series) -> bool:
    return pd.api.types.is_numeric_dtype(series) and not pd.api.types.is_bool_dtype(series)


def _looks_like_id(name: str) -> bool:
    n = name.lower()
    return n == "id" or n.endswith("_id")


def suggest_chart(df: pd.DataFrame) -> ChartSpec:
    if df is None or df.empty:
        return ChartSpec("none", reason="No rows returned.")

    cols = list(df.columns)
    if len(df) == 1 and len(cols) == 1 and _is_numeric(df[cols[0]]):
        return ChartSpec("metric", y=[cols[0]], reason="A single value.")

    time_cols = [c for c in cols if _is_time(df[c])]
    numeric = [c for c in cols if _is_numeric(df[c]) and not _looks_like_id(c) and c not in time_cols]
    if not time_cols:   # integer columns called year/month/quarter act as time
        named_time = [c for c in numeric if any(w in c.lower() for w in TIME_WORDS)]
        if named_time and len(numeric) > 1:
            time_cols = named_time[:1]
            numeric = [c for c in numeric if c not in time_cols]
    categorical = [c for c in cols if c not in time_cols and c not in numeric and not _looks_like_id(c)]

    if time_cols and numeric and len(df) >= 2:
        small_cat = [c for c in categorical if df[c].nunique() <= len(SERIES_COLORS)]
        if small_cat:
            return ChartSpec("line", x=time_cols[0], y=[numeric[0]], color=small_cat[0], reason="Trend, split by category.")
        y = [numeric[0]]
        first = df[numeric[0]].abs().max() or 1
        for col in numeric[1:3]:
            ratio = (df[col].abs().max() or 1) / first
            if 0.1 <= ratio <= 10:          # only add measures on a similar scale
                y.append(col)
        return ChartSpec("line", x=time_cols[0], y=y, reason="Trend over time.")

    if categorical and numeric and len(df) <= 40:
        x = categorical[0]
        color = None
        if len(categorical) > 1 and df[categorical[1]].nunique() <= len(SERIES_COLORS):
            color = categorical[1]
        long_labels = df[x].astype(str).str.len().max() > 12 or len(df) > 8
        y = [numeric[0]] if color else numeric[:3]
        return ChartSpec("bar", x=x, y=y, color=color, horizontal=bool(long_labels), reason="Comparison.")

    if len(numeric) >= 2 and len(df) >= 3:
        return ChartSpec("scatter", x=numeric[0], y=[numeric[1]],
                         color=categorical[0] if categorical else None, reason="Relationship.")

    return ChartSpec("table", reason="Best shown as a table.")


def _pretty(name: str) -> str:
    return name.replace("_", " ").strip().capitalize()


def build_figure(df: pd.DataFrame, spec):
    """Return a Plotly figure, or None for metric/table/none."""
    import plotly.express as px

    if isinstance(spec, dict):
        spec = ChartSpec(**spec)
    if spec.type not in ("line", "bar", "scatter"):
        return None

    common = dict(labels={c: _pretty(c) for c in df.columns},
                  color_discrete_sequence=SERIES_COLORS, template="plotly_white")

    if spec.type == "line":
        data = df.sort_values(spec.x)
        if spec.color:
            fig = px.line(data, x=spec.x, y=spec.y[0], color=spec.color, markers=True, **common)
        elif len(spec.y) > 1:
            long = data.melt(id_vars=[spec.x], value_vars=spec.y, var_name="measure", value_name="value")
            long["measure"] = long["measure"].map(_pretty)
            fig = px.line(long, x=spec.x, y="value", color="measure", markers=True, **common)
        else:
            fig = px.line(data, x=spec.x, y=spec.y[0], markers=True, **common)
        fig.update_traces(line=dict(width=2), marker=dict(size=8))
        fig.update_layout(hovermode="x unified")

    elif spec.type == "bar":
        data = df.copy()
        data[spec.x] = data[spec.x].astype(str)
        y = spec.y[0] if len(spec.y) == 1 else spec.y
        if spec.horizontal:
            fig = px.bar(data, y=spec.x, x=y, color=spec.color, orientation="h", barmode="group", **common)
            fig.update_yaxes(autorange="reversed")   # keep the query's order, top to bottom
        else:
            fig = px.bar(data, x=spec.x, y=y, color=spec.color, barmode="group", **common)
        fig.update_layout(bargap=0.25)

    else:
        fig = px.scatter(df, x=spec.x, y=spec.y[0], color=spec.color, **common)
        fig.update_traces(marker=dict(size=9))

    fig.update_layout(margin=dict(l=10, r=10, t=30, b=10),
                      legend=dict(orientation="h", yanchor="bottom", y=1.02, x=0, title_text=""),
                      font=dict(size=13))
    fig.update_xaxes(showgrid=False)
    fig.update_yaxes(gridcolor="#ecebe8", zeroline=False)
    if len(spec.y) == 1 and not spec.color:
        fig.update_layout(showlegend=False)
    return fig