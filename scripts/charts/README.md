# Model comparison charts

These scripts draw the charts in the main README's "How the models did, in pictures" section.
They need no plotting library.

1. Export the predictions from Postgres to `preds.csv` with `export_predictions.sql`
   (instructions are inside the file).
2. Draw the SVG charts:

   ```bash
   .venv/Scripts/python scripts/charts/model_charts.py preds.csv out/
   .venv/Scripts/python scripts/charts/line_chart.py preds.csv out/ AAPL 30
   ```

   `model_charts.py` draws one real-vs-predicted chart per stock and three summary charts.
   `line_chart.py` draws the simple line graph for one stock (run it once per symbol; the README shows all 8).
3. Turn the SVGs into PNGs (GitHub and chat apps show these more reliably), for example with
   headless Edge or Chrome:

   ```powershell
   msedge --headless=new --screenshot=line-aapl.png --window-size=1040,600 file:///C:/path/out/line-aapl.svg
   ```

   Use each SVG's `viewBox` width and height for `--window-size`.
