-- Validation predictions behind the README charts, one CSV row per model, stock and day.
-- 1) The newest run of each model on the shared split (test set starts 2024-01-12).
-- 2) The Qwen3 run, whose data window starts one day earlier; the charts keep only shared days.
-- Run with psql:  \copy (<this query>) to 'preds.csv' with csv header
select i.symbol, r.model_name, r.batch_id, p.target_date, p.y_true, p.y_pred, p.q10, p.q90
from (
  select distinct on (i.symbol, f.model_name) f.id, f.batch_id, f.model_name, f.instrument_id
  from forecast_runs f join instruments i on i.id = f.instrument_id
  where (f.boundaries->>'test_start' like '2024-01-12%' and f.model_name <> 'qwen3_pooled')
     or (f.model_name = 'qwen3_pooled' and f.batch_id = '820473e5-9113-42cc-8e71-6303f71f4391')
  order by i.symbol, f.model_name, f.created_at desc
) r
join instruments i on i.id = r.instrument_id
join forecast_predictions p on p.run_id = r.id
where p.segment = 'validation'
order by 1, 2, 4
