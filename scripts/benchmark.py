"""Real EXPLAIN (ANALYZE, BUFFERS) measurements; no preset performance claims."""
import argparse
import csv
import json
from datetime import datetime,timedelta,timezone
from pathlib import Path
from statistics import median
from app.db import connect

ROOT=Path(__file__).resolve().parents[1]
INDEXES=[
 ('bench_appointments_time','CREATE INDEX bench_appointments_time ON clinic.appointments(starts_at,id)'),
 ('bench_completed_time',"CREATE INDEX bench_completed_time ON clinic.appointments(actual_completed_at,id) WHERE status='completed'"),
 ('bench_unpaid_time',"CREATE INDEX bench_unpaid_time ON clinic.invoices(issued_at,appointment_id) INCLUDE(total_amount) WHERE status='unpaid'")]


def run(output):
    output=Path(output); output.mkdir(parents=True,exist_ok=True)
    results=[]
    with connect() as db:
        db.execute("SET statement_timeout='0'")
        if db.execute('SELECT count(*) AS n FROM appointments').fetchone()['n']<100_000:
            raise RuntimeError('Performance database must contain at least 100000 appointments')
        # Fixed cohort relative to the generated history, rather than an empty recent week.
        last=db.execute('SELECT max(starts_at) AS t FROM appointments WHERE starts_at<clock_timestamp()').fetchone()['t']
        params={'from':last-timedelta(days=7),'to':last+timedelta(seconds=1),'limit':200,'offset':0}
        queries=['01_appointments.sql','02_debt.sql','03_services.sql']
        for phase in ('before','after'):
            for name,ddl in INDEXES:
                db.execute(f'DROP INDEX IF EXISTS clinic.{name}')
                if phase=='after': db.execute(ddl)
            db.execute('ANALYZE clinic.appointments'); db.execute('ANALYZE clinic.invoices')
            db.commit()
            for filename in queries:
                query=(ROOT/'sql'/filename).read_text()
                samples=[]
                for trial in range(4):
                    plan=db.execute('EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) '+query,params).fetchone()['QUERY PLAN'][0]
                    if trial: samples.append(plan['Execution Time'])
                (output/f'{filename[:-4]}-{phase}.json').write_text(json.dumps(plan,ensure_ascii=False,indent=2,default=str))
                results.append({'query':filename,'phase':phase,'median_ms':round(median(samples),3),
                                'shared_hit_blocks':plan['Plan'].get('Shared Hit Blocks',0),
                                'shared_read_blocks':plan['Plan'].get('Shared Read Blocks',0)})
        # Isolated bulk-insert comparison demonstrates index maintenance cost without modifying real visits.
        db.execute('CREATE TEMP TABLE benchmark_writes AS SELECT * FROM appointments WITH NO DATA')
        write_times={}
        for phase in ('before','after'):
            db.execute('TRUNCATE benchmark_writes')
            if phase=='after':
                db.execute('CREATE INDEX write_time ON benchmark_writes(starts_at,id)')
                db.execute("CREATE INDEX write_completed ON benchmark_writes(actual_completed_at,id) WHERE status='completed'")
            samples=[]
            for _ in range(4):
                db.execute('TRUNCATE benchmark_writes')
                plan=db.execute('EXPLAIN (ANALYZE, BUFFERS, FORMAT JSON) INSERT INTO benchmark_writes '
                                'SELECT * FROM appointments ORDER BY id LIMIT 10000').fetchone()['QUERY PLAN'][0]
                samples.append(plan['Execution Time'])
            write_times[phase]=round(median(samples[1:]),3)
        size=db.execute("SELECT sum(pg_relation_size(indexrelid)) AS bytes FROM pg_index "
                        "WHERE indexrelid::regclass::text LIKE 'bench_%' OR indexrelid::regclass::text LIKE 'clinic.bench_%'").fetchone()['bytes']
        (output/'metadata.json').write_text(json.dumps({'period':params,'index_bytes':size,'bulk_insert_ms':write_times,
            'note':'Insert benchmark uses a temporary copy without clinical triggers; it isolates index maintenance.'},default=str,indent=2))
    with (output/'comparison.csv').open('w',newline='') as f:
        writer=csv.DictWriter(f,fieldnames=list(results[0])); writer.writeheader(); writer.writerows(results)
    print('Saved actual plans and comparison to',output)


if __name__=='__main__':
    parser=argparse.ArgumentParser(); parser.add_argument('--output',default='output/performance')
    run(parser.parse_args().output)
