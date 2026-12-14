from datetime import datetime
from pathlib import Path
import secrets
from typing import get_args
from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse, FileResponse
from fastapi.security import HTTPAuthorizationCredentials, HTTPBearer
from fastapi.staticfiles import StaticFiles
from pydantic import create_model
import psycopg2 as psycopg
from psycopg2 import sql
from psycopg2.extras import Json as Jsonb
from app import schemas as S
from app.db import connect
from app.security import hash_password, verify_password, token_hash

app = FastAPI(title='МИС — амбулаторная клиника', version='1.0.0',
              description='Система сотрудников. Время передаётся с часовым поясом. Документация: /docs.')
bearer = HTTPBearer(auto_error=False)
ROOT = Path(__file__).resolve().parents[1]
# Equal-cost password verification for unknown users.
DUMMY_HASH = hash_password(secrets.token_urlsafe(24))


def database():
    with connect() as db:
        yield db


def current_user(credentials: HTTPAuthorizationCredentials | None = Depends(bearer), db=Depends(database)):
    if not credentials:
        raise HTTPException(401, 'Требуется вход', headers={'WWW-Authenticate': 'Bearer'})
    user = db.execute('SELECT u.id,u.login,u.full_name,u.role,u.is_active FROM users u '
                      'JOIN auth_sessions s ON s.user_id=u.id '
                      'WHERE s.token_hash=%s AND s.expires_at>clock_timestamp() AND u.is_active',
                      (token_hash(credentials.credentials),)).fetchone()
    if not user:
        raise HTTPException(401, 'Сессия истекла или недействительна', headers={'WWW-Authenticate': 'Bearer'})
    db.execute("SELECT set_config('clinic.actor_id',%s,true)", (str(user['id']),))
    return user


def allow(user, *roles):
    if user['role'] not in roles:
        raise HTTPException(403, 'Недостаточно прав')


def execute(db, action, payload):
    result = db.execute('SELECT clinic.execute(%s,%s) AS result', (action, Jsonb(payload))).fetchone()['result']
    # Commit BEFORE sending HTTP response, including deferred integrity checks.
    db.commit()
    return result


def body(model):
    return model.model_dump(mode='json', exclude_unset=True)


@app.exception_handler(psycopg.Error)
def database_error(request, exc):
    code = exc.pgcode or ''
    messages = {'23505': 'Такая запись уже существует или платёж уже зарегистрирован',
                '23P01': 'Выбранное время уже занято', '23503': 'Объект связан с другими данными или ссылка неверна',
                '23502': 'Не заполнены обязательные данные', '42501': 'Недостаточно прав',
                'P0002': 'Объект не найден', '55P03': 'Ресурс занят. Повторите операцию',
                '40001': 'Конфликт транзакций. Повторите операцию', '40P01': 'Конфликт транзакций. Повторите операцию'}
    status = 403 if code == '42501' else 404 if code == 'P0002' else 409 if code in ('23505','23P01','55P03','40001','40P01') else 422 if code.startswith(('22','23')) else 503
    detail = exc.diag.message_primary if code == '23514' and not exc.diag.constraint_name else messages.get(code, 'Ошибка целостности данных' if status == 422 else 'База данных недоступна')
    return JSONResponse(status_code=status, content={'detail': detail, 'code': code})


@app.get('/health', tags=['Система'])
def health(db=Depends(database)):
    db.execute('SELECT 1')
    return {'status': 'ok'}


@app.post('/auth/login', tags=['Доступ'])
def login(data: S.Login, db=Depends(database)):
    u = db.execute('SELECT * FROM users WHERE lower(login)=lower(%s)', (data.login,)).fetchone()
    valid = verify_password(data.password, u['password_hash'] if u else DUMMY_HASH)
    if not valid or not u or not u['is_active']:
        raise HTTPException(401, 'Неверный логин или пароль')
    token = secrets.token_urlsafe(32)
    db.execute('DELETE FROM auth_sessions WHERE expires_at<clock_timestamp()')
    db.execute("INSERT INTO auth_sessions VALUES(%s,%s,clock_timestamp()+interval '8 hours')", (token_hash(token), u['id']))
    db.commit()
    return {'access_token': token, 'token_type': 'bearer', 'expires_in': 28800}


@app.post('/auth/logout', tags=['Доступ'])
def logout(credentials=Depends(bearer), u=Depends(current_user), db=Depends(database)):
    db.execute('DELETE FROM auth_sessions WHERE token_hash=%s', (token_hash(credentials.credentials),))
    db.commit()
    return {'ok': True}


@app.get('/auth/me', tags=['Доступ'])
def me(u=Depends(current_user)):
    return u


# Typed CRUD endpoints for seven real entities; SQL identifiers are drawn from this fixed map.
ENTITIES = {'patients': S.Patient, 'users': S.User, 'doctors': S.Doctor, 'specialties': S.Specialty,
            'offices': S.Office, 'services': S.Service, 'diseases': S.Disease}


def register_entity(entity, model):
    patch_model = create_model(model.__name__ + 'Patch', __base__=S.Model,
                               **{name: (field.annotation | None, None) for name, field in model.model_fields.items()})
    columns = 'id,login,full_name,role,is_active,created_at' if entity == 'users' else '*'

    def list_rows(limit: int = Query(50, ge=1, le=200), offset: int = Query(0, ge=0),
                  search: str = Query('', max_length=200), sort: str = 'id', descending: bool = False,
                  u=Depends(current_user), db=Depends(database)):
        if entity == 'users':
            allow(u, 'admin')
        if entity == 'patients':
            allow(u, 'admin', 'registrar')
        sortable = {'id'} | (set(model.model_fields) - {'password', 'description'})
        if sort not in sortable:
            raise HTTPException(422, 'Неизвестное поле сортировки')
        conditions, params = [], []
        search_column = 'full_name' if entity in ('patients','users') else 'name' if entity in ('specialties','services','diseases') else 'number' if entity == 'offices' else None
        if search and search_column:
            conditions.append(sql.SQL('{} ILIKE %s').format(sql.Identifier(search_column)))
            params.append('%' + search + '%')
        where = sql.SQL(' WHERE ') + sql.SQL(' AND ').join(conditions) if conditions else sql.SQL('')
        query = sql.SQL('SELECT {} FROM {}{} ORDER BY {} {} LIMIT %s OFFSET %s').format(
            sql.SQL(columns), sql.Identifier(entity), where, sql.Identifier(sort), sql.SQL('DESC' if descending else 'ASC'))
        return db.execute(query, (*params, limit, offset)).fetchall()

    def get_row(ident: int, u=Depends(current_user), db=Depends(database)):
        if entity == 'users':
            allow(u, 'admin')
        if entity == 'patients' and u['role'] == 'doctor':
            if not db.execute("SELECT 1 FROM v_appointments a JOIN doctors d ON d.id=a.doctor_id "
                              "WHERE a.patient_id=%s AND d.user_id=%s AND a.status<>'cancelled' LIMIT 1", (ident,u['id'])).fetchone():
                raise HTTPException(403, 'Пациент не записан к вам')
        row = db.execute(sql.SQL('SELECT {} FROM {} WHERE id=%s').format(sql.SQL(columns),sql.Identifier(entity)),(ident,)).fetchone()
        if not row:
            raise HTTPException(404, 'Объект не найден')
        return row

    def create(data: model, u=Depends(current_user), db=Depends(database)):
        values = data.model_dump(mode='json')
        if entity == 'users':
            values['password_hash'] = hash_password(values.pop('password'))
        return execute(db,'entity.create',{'entity':entity,'data':values})

    def update(ident: int, data: patch_model, u=Depends(current_user), db=Depends(database)):
        values = body(data)
        # Revalidate through the create model, preserving its field constraints.
        for key, value in values.items():
            field = model.model_fields[key]
            if value is None and type(None) not in get_args(field.annotation):
                raise HTTPException(422, f'{key} не может быть пустым')
        old = db.execute(sql.SQL('SELECT * FROM {} WHERE id=%s').format(sql.Identifier(entity)),(ident,)).fetchone()
        if not old:
            raise HTTPException(404, 'Объект не найден')
        merged = {k: old.get(k) for k in model.model_fields if k != 'password'}
        if entity == 'users':
            merged['password'] = values.get('password', 'validation-placeholder')
        merged.update(values)
        try:
            validated = model.model_validate(merged).model_dump(mode='json')
        except ValueError:
            raise HTTPException(422, 'Некорректные значения полей')
        values = {k: validated[k] for k in values}
        if entity == 'users' and 'password' in values:
            values['password_hash'] = hash_password(values.pop('password'))
        return execute(db,'entity.update',{'entity':entity,'id':ident,'data':values})

    def delete(ident: int, u=Depends(current_user), db=Depends(database)):
        return execute(db,'entity.delete',{'entity':entity,'id':ident})

    for path, endpoint, methods in [('',list_rows,['GET']),('/{ident}',get_row,['GET']),('',create,['POST']),('/{ident}',update,['PATCH']),('/{ident}',delete,['DELETE'])]:
        app.add_api_route('/'+entity+path,endpoint,methods=methods,tags=[entity],name=f'{entity}_{methods[0]}')


for entity, model in ENTITIES.items():
    register_entity(entity,model)


@app.put('/specialties/{specialty_id}/services/{service_id}',tags=['Услуги'])
def link_service(specialty_id: int, service_id: int, u=Depends(current_user), db=Depends(database)):
    return execute(db,'service.link',{'specialty_id':specialty_id,'service_id':service_id})


@app.delete('/specialties/{specialty_id}/services/{service_id}',tags=['Услуги'])
def unlink_service(specialty_id: int, service_id: int, u=Depends(current_user), db=Depends(database)):
    return execute(db,'service.unlink',{'specialty_id':specialty_id,'service_id':service_id})


@app.get('/specialty-services',tags=['Услуги'])
def linked_services(u=Depends(current_user),db=Depends(database)):
    return db.execute('SELECT * FROM specialty_services ORDER BY specialty_id,service_id').fetchall()


@app.post('/schedules',tags=['Расписание'])
def schedule_create(data:S.Schedule,u=Depends(current_user),db=Depends(database)):
    return execute(db,'schedule.create',body(data))


@app.patch('/schedules/{ident}',tags=['Расписание'])
def schedule_update(ident:int,data:S.SchedulePatch,u=Depends(current_user),db=Depends(database)):
    return execute(db,'schedule.update',{'id':ident,**body(data)})


@app.delete('/schedules/{ident}',tags=['Расписание'])
def schedule_delete(ident:int,u=Depends(current_user),db=Depends(database)):
    return execute(db,'schedule.delete',{'id':ident})


def check_period(start, end):
    if start.utcoffset() is None or end.utcoffset() is None or end <= start:
        raise HTTPException(422,'Укажите корректный период с часовым поясом')
    if (end-start).days > 366:
        raise HTTPException(422,'Максимальный период — 366 дней')


@app.get('/schedules',tags=['Расписание'])
def schedules(from_at:datetime,to_at:datetime,doctor_id:int|None=None,
              limit:int=Query(50,ge=1,le=200),offset:int=Query(0,ge=0),u=Depends(current_user),db=Depends(database)):
    check_period(from_at,to_at)
    return db.execute('SELECT s.* FROM doctor_schedules s JOIN doctors d ON d.id=s.doctor_id '
                      "WHERE starts_at<%s AND ends_at>%s AND (%s::integer IS NULL OR s.doctor_id=%s) "
                      "AND (%s<>'doctor' OR d.user_id=%s) ORDER BY starts_at,s.id LIMIT %s OFFSET %s",
                      (to_at,from_at,doctor_id,doctor_id,u['role'],u['id'],limit,offset)).fetchall()


@app.get('/schedules/{ident}/slots',tags=['Расписание'])
def slots(ident:int,u=Depends(current_user),db=Depends(database)):
    return db.execute("SELECT t AS starts_at,t+interval '20 minutes' AS ends_at FROM doctor_schedules s "
                      "JOIN doctors d ON d.id=s.doctor_id JOIN users u ON u.id=d.user_id "
                      "CROSS JOIN LATERAL generate_series(s.starts_at,s.ends_at-interval '20 minutes',interval '20 minutes') t "
                      "WHERE s.id=%s AND s.is_open AND u.is_active AND t>clock_timestamp() "
                      "AND NOT EXISTS(SELECT 1 FROM appointments a WHERE a.schedule_id=s.id AND a.status<>'cancelled' "
                      "AND tstzrange(a.starts_at,a.ends_at,'[)') && tstzrange(t,t+interval '20 minutes','[)')) ORDER BY t",(ident,)).fetchall()


@app.post('/appointments',tags=['Записи'])
def book(data:S.Booking,u=Depends(current_user),db=Depends(database)):
    return execute(db,'appointment.book',body(data))


@app.get('/appointments',tags=['Записи'])
def appointments(from_at:datetime,to_at:datetime,status:str|None=None,patient_id:int|None=None,
                 doctor_id:int|None=None,descending:bool=False,limit:int=Query(50,ge=1,le=200),
                 offset:int=Query(0,ge=0),u=Depends(current_user),db=Depends(database)):
    check_period(from_at,to_at)
    query = sql.SQL("SELECT a.* FROM v_appointments a JOIN doctors d ON d.id=a.doctor_id "
                    "WHERE a.starts_at>=%s AND a.starts_at<%s AND (%s::text IS NULL OR a.status=%s) "
                    "AND (%s::integer IS NULL OR a.patient_id=%s) AND (%s::integer IS NULL OR a.doctor_id=%s) "
                    "AND (%s<>'doctor' OR d.user_id=%s) ORDER BY a.starts_at {},a.id LIMIT %s OFFSET %s").format(sql.SQL('DESC' if descending else 'ASC'))
    return db.execute(query,(from_at,to_at,status,status,patient_id,patient_id,doctor_id,doctor_id,u['role'],u['id'],limit,offset)).fetchall()


@app.post('/appointments/{ident}/cancel',tags=['Записи'])
def cancel(ident:int,data:S.Reason,u=Depends(current_user),db=Depends(database)):
    return execute(db,'appointment.cancel',{'appointment_id':ident,**body(data)})


@app.post('/appointments/{ident}/move',tags=['Записи'])
def move(ident:int,data:S.Move,u=Depends(current_user),db=Depends(database)):
    return execute(db,'appointment.move',{'appointment_id':ident,**body(data)})


def simple_action(action):
    def endpoint(ident:int,u=Depends(current_user),db=Depends(database)):
        return execute(db,'appointment.'+action,{'appointment_id':ident})
    return endpoint


for action in ('start','complete','no_show'):
    app.add_api_route('/appointments/{ident}/'+action,simple_action(action),methods=['POST'],tags=['Приём'],name=action)


@app.put('/appointments/{ident}/record',tags=['Приём'])
def save_record(ident:int,data:S.Record,u=Depends(current_user),db=Depends(database)):
    return execute(db,'record.save',{'appointment_id':ident,**body(data)})


@app.post('/appointments/{ident}/diagnoses',tags=['Приём'])
def add_diagnosis(ident:int,data:S.Diagnosis,u=Depends(current_user),db=Depends(database)):
    return execute(db,'diagnosis.add',{'appointment_id':ident,**body(data)})


@app.delete('/appointments/{ident}/diagnoses/{diagnosis_id}',tags=['Приём'])
def remove_diagnosis(ident:int,diagnosis_id:int,u=Depends(current_user),db=Depends(database)):
    return execute(db,'diagnosis.remove',{'appointment_id':ident,'diagnosis_id':diagnosis_id})


@app.put('/appointments/{ident}/services',tags=['Приём'])
def add_service(ident:int,data:S.VisitService,u=Depends(current_user),db=Depends(database)):
    return execute(db,'service.add',{'appointment_id':ident,**body(data)})


@app.delete('/appointments/{ident}/services/{service_id}',tags=['Приём'])
def remove_service(ident:int,service_id:int,u=Depends(current_user),db=Depends(database)):
    return execute(db,'service.remove',{'appointment_id':ident,'service_id':service_id})


def record_details(db,appointment_id):
    record = db.execute('SELECT * FROM medical_records WHERE appointment_id=%s',(appointment_id,)).fetchone()
    if not record:
        raise HTTPException(404,'Протокол не найден')
    record['diagnoses'] = db.execute('SELECT d.*,v.code,v.name FROM diagnoses d JOIN diseases v ON v.id=d.disease_id '
                                    'WHERE medical_record_id=%s ORDER BY is_primary DESC,d.id',(record['id'],)).fetchall()
    record['services'] = db.execute('SELECT x.*,s.name FROM appointment_services x JOIN services s ON s.id=x.service_id '
                                    'WHERE appointment_id=%s ORDER BY x.id',(appointment_id,)).fetchall()
    return record


@app.get('/appointments/{ident}/record',tags=['Приём'])
def get_record(ident:int,u=Depends(current_user),db=Depends(database)):
    allow(u,'doctor')
    if not db.execute("SELECT 1 FROM v_appointments a JOIN doctors d ON d.id=a.doctor_id "
                      "WHERE a.id=%s AND d.user_id=%s AND a.status IN ('in_progress','completed')",(ident,u['id'])).fetchone():
        raise HTTPException(403,'Приём недоступен')
    return record_details(db,ident)


@app.get('/patients/{ident}/history',tags=['Приём'])
def history(ident:int,limit:int=Query(50,ge=1,le=200),offset:int=Query(0,ge=0),u=Depends(current_user),db=Depends(database)):
    allow(u,'doctor')
    if not db.execute("SELECT 1 FROM v_appointments a JOIN doctors d ON d.id=a.doctor_id "
                      "WHERE a.patient_id=%s AND d.user_id=%s AND a.status IN ('in_progress','completed') LIMIT 1",(ident,u['id'])).fetchone():
        raise HTTPException(403,'Медицинская история недоступна')
    visits = db.execute("SELECT id,starts_at,doctor_name FROM v_appointments WHERE patient_id=%s AND status='completed' "
                        'ORDER BY starts_at DESC,id DESC LIMIT %s OFFSET %s',(ident,limit,offset)).fetchall()
    return [{**visit,'record':record_details(db,visit['id'])} for visit in visits]


@app.get('/invoices',tags=['Оплата'])
def invoices(status:str|None=None,patient_id:int|None=None,limit:int=Query(50,ge=1,le=200),offset:int=Query(0,ge=0),
             u=Depends(current_user),db=Depends(database)):
    allow(u,'admin','registrar')
    return db.execute('SELECT * FROM v_invoice_balances WHERE (%s::text IS NULL OR status=%s) '
                      'AND (%s::integer IS NULL OR patient_id=%s) ORDER BY issued_at DESC,id DESC LIMIT %s OFFSET %s',
                      (status,status,patient_id,patient_id,limit,offset)).fetchall()


@app.post('/invoices/{ident}/pay',tags=['Оплата'])
def pay(ident:int,data:S.Payment,u=Depends(current_user),db=Depends(database)):
    return execute(db,'invoice.pay',{'invoice_id':ident,**body(data)})


@app.get('/payments',tags=['Оплата'])
def payments(limit:int=Query(50,ge=1,le=200),offset:int=Query(0,ge=0),u=Depends(current_user),db=Depends(database)):
    allow(u,'admin','registrar')
    return db.execute('SELECT * FROM payments ORDER BY paid_at DESC,id DESC LIMIT %s OFFSET %s',(limit,offset)).fetchall()


REPORTS = {p.stem[3:]:p for p in (ROOT/'sql').glob('[0-9][0-9]_*.sql')}


@app.get('/reports',tags=['Отчёты'])
def reports(u=Depends(current_user)):
    allow(u,'admin')
    return sorted(REPORTS)


@app.get('/reports/monthly-services',tags=['Отчёты'])
def monthly_services(limit:int=Query(50,ge=1,le=200),offset:int=Query(0,ge=0),u=Depends(current_user),db=Depends(database)):
    allow(u,'admin')
    return {'refresh':db.execute('SELECT * FROM report_refresh').fetchone(),
            'items':db.execute('SELECT m.*,s.name FROM mv_monthly_services m JOIN services s ON s.id=m.service_id '
                               'ORDER BY month,service_id LIMIT %s OFFSET %s',(limit,offset)).fetchall()}


@app.post('/reports/refresh',tags=['Отчёты'])
def refresh(u=Depends(current_user),db=Depends(database)):
    allow(u,'admin')
    db.execute('SELECT clinic.refresh_reports()')
    db.commit()
    return {'ok':True}


@app.get('/reports/{name}',tags=['Отчёты'])
def report(name:str,from_at:datetime,to_at:datetime,limit:int=Query(50,ge=1,le=200),offset:int=Query(0,ge=0),
           u=Depends(current_user),db=Depends(database)):
    allow(u,'admin')
    check_period(from_at,to_at)
    if name not in REPORTS:
        raise HTTPException(404,'Отчёт не найден')
    return db.execute(REPORTS[name].read_text(),{'from':from_at,'to':to_at,'limit':limit,'offset':offset}).fetchall()


@app.get('/audit',tags=['Аудит'])
def audit(entity_type:str,entity_id:int,limit:int=Query(50,ge=1,le=200),offset:int=Query(0,ge=0),
          u=Depends(current_user),db=Depends(database)):
    allow(u,'admin')
    return db.execute('SELECT * FROM audit_log WHERE entity_type=%s AND entity_id=%s '
                      'ORDER BY changed_at DESC,id DESC LIMIT %s OFFSET %s',(entity_type,entity_id,limit,offset)).fetchall()


# Static workspace shares the API origin; no separate frontend server is required.
app.mount('/assets', StaticFiles(directory=ROOT / 'app' / 'static'), name='assets')


@app.get('/', include_in_schema=False)
def workspace():
    return FileResponse(ROOT / 'app' / 'static' / 'index.html', headers={'Cache-Control': 'no-cache'})


@app.get('/ui/options', tags=['Интерфейс'])
def ui_options(u=Depends(current_user), db=Depends(database)):
    doctors = db.execute(
        "SELECT d.id,d.user_id,d.specialty_id,u.full_name,s.name AS specialty_name,u.is_active "
        "FROM doctors d JOIN users u ON u.id=d.user_id JOIN specialties s ON s.id=d.specialty_id "
        "WHERE u.is_active AND (%s<>'doctor' OR u.id=%s) ORDER BY u.full_name,d.id",
        (u['role'],u['id'])).fetchall()
    services = db.execute(
        "SELECT s.*,coalesce(array_agg(ss.specialty_id) FILTER (WHERE ss.specialty_id IS NOT NULL), "
        "ARRAY[]::integer[]) AS specialty_ids FROM services s "
        "LEFT JOIN specialty_services ss ON ss.service_id=s.id GROUP BY s.id ORDER BY s.name,s.id").fetchall()
    return {'doctors':doctors,
            'offices':db.execute('SELECT id,number,floor FROM offices ORDER BY number,id').fetchall(),
            'services':services,
            'diseases':db.execute('SELECT id,code,name FROM diseases ORDER BY code,id').fetchall()}
