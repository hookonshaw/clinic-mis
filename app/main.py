from fastapi import Depends, FastAPI, HTTPException, Query
from fastapi.responses import JSONResponse
import psycopg2 as psycopg
from psycopg2 import sql
from psycopg2.extras import Json as Jsonb
from app import schemas as S
from app.db import connect

app = FastAPI(title='МИС — амбулаторная клиника', version='1.0.0',
              description='Система сотрудников. Время передаётся с часовым поясом. Документация: /docs.')


def database():
    with connect() as db:
        yield db


def execute(db, action, payload):
    result = db.execute('SELECT clinic.execute(%s,%s) AS result', (action, Jsonb(payload))).fetchone()['result']
    # Commit BEFORE sending HTTP response, including deferred integrity checks.
    db.commit()
    return result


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


# Typed CRUD endpoints for seven real entities; SQL identifiers are drawn from this fixed map.
ENTITIES = {'patients': S.Patient, 'users': S.User, 'doctors': S.Doctor, 'specialties': S.Specialty,
            'offices': S.Office, 'services': S.Service, 'diseases': S.Disease}


def register_entity(entity, model, current_user, allow, hash_password):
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

    def delete(ident: int, u=Depends(current_user), db=Depends(database)):
        return execute(db,'entity.delete',{'entity':entity,'id':ident})
