# Data Analysis Tool

Open a CSV, TSV, gzip-compressed CSV or TSV, or Parquet file. Explore the dataset with filters, run analyses, and assemble a standalone HTML report.

From the repository root, install the dependencies and launch the desktop app.

```powershell
python -m pip install -r data_analysis_tool/requirements.txt
python data_analysis_tool/data_analysis_tool.py
```

The app uses the shared CSV sniffing, DuckDB type, and preview components from the other tools in this repository. Install `tkinterdnd2` if you want drag and drop.

## Workflow

1. Open a file. CSV and TSV use the first row as the header by default. Adjust the delimiter or header controls if necessary.
2. Add any filters in **Data** and click **Apply filters**. Filters combine with AND. A draft filter takes effect when applied.
3. Run a **Profile**, **Groups** summary, **Distribution**, or **Correlation** on the applied scope. Group summaries support calendar periods, and each result records the rows it analyzed.
4. Click **Add to report** on the results you want. In **Report**, add notes, arrange the sections, and save the HTML file. The report contains its charts and works offline.

Parquet uses its stored column types. CSV analysis checks inferred types against the whole file and keeps values as text when the inferred type would lose leading zeros or fail to parse. Empty text and NULL remain distinct. Analysis leaves the source file untouched. Column profiles use approximate distinct counts and medians to keep wide-file analysis practical. Histogram counts and grouped totals use all rows in the applied scope. Pearson correlation uses all usable pairs while its scatter chart shows up to the first 1,000 pairs.
