import json
import pandas as pd
import plotly.express as px


def generate_chart_logic(df, query):
    if df is None or df.empty:
        return None
    try:
        num_cols = df.select_dtypes(include=['number']).columns.tolist()
        cat_cols = df.select_dtypes(exclude=['number']).columns.tolist()

        if len(num_cols) > 0 and len(cat_cols) > 0:
            fig = px.bar(df, x=cat_cols[0], y=num_cols[0], title="Sonuç Grafiği")
            return json.loads(fig.to_json())
        elif len(num_cols) >= 2:
            fig = px.scatter(df, x=num_cols[0], y=num_cols[1], title="Sonuç Grafiği")
            return json.loads(fig.to_json())
        elif len(num_cols) == 1:
            fig = px.line(df, y=num_cols[0], title="Sonuç Grafiği")
            return json.loads(fig.to_json())
    except Exception as e:
        print(f"[Chart Error] {e}")
    return None
