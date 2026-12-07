"""Validated CSV import, UTF-8. Each row has a savepoint; invalid rows are reported."""
import argparse
import csv
import json
from pathlib import Path
from pydantic import ValidationError
from psycopg2 import Error
from psycopg2.extras import Json
from app.db import connect
from app.schemas import Patient


def import_file(path, actor_login):
    result={'inserted':0,'errors':[]}
    with Path(path).open(encoding='utf-8-sig',newline='') as source, connect() as db:
        actor=db.execute("SELECT id FROM users WHERE lower(login)=lower(%s) AND is_active AND role IN ('admin','registrar')",(actor_login,)).fetchone()
        if not actor:
            raise ValueError('Укажите логин активного администратора или регистратора')
        db.execute("SELECT set_config('clinic.actor_id',%s,true)",(str(actor['id']),))
        reader=csv.DictReader(source)
        if not reader.fieldnames or set(reader.fieldnames)-set(Patient.model_fields):
            raise ValueError('Неизвестные столбцы CSV')
        for line,row in enumerate(reader,2):
            db.execute('SAVEPOINT import_row')
            try:
                row={k:(None if v=='' and k in ('passport','email') else v) for k,v in row.items()}
                data=Patient.model_validate(row).model_dump(mode='json')
                db.execute('SELECT clinic.execute(%s,%s)',('entity.create',Json({'entity':'patients','data':data})))
            except (ValidationError,Error) as exc:
                db.execute('ROLLBACK TO SAVEPOINT import_row')
                result['errors'].append({'line':line,'error':'validation' if isinstance(exc,ValidationError) else exc.pgcode})
            else:
                result['inserted']+=1
            finally:
                db.execute('RELEASE SAVEPOINT import_row')
    return result


if __name__=='__main__':
    parser=argparse.ArgumentParser()
    parser.add_argument('csv_file')
    parser.add_argument('--actor',required=True)
    parser.add_argument('--report',default='import-result.json')
    args=parser.parse_args()
    report=import_file(args.csv_file,args.actor)
    Path(args.report).write_text(json.dumps(report,ensure_ascii=False,indent=2),encoding='utf-8')
    print(json.dumps(report,ensure_ascii=False))
